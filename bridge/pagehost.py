"""Host side of the thin-terminal page protocol (protocol 2).

The calculator page (src/page/page.c) only shows images and edits one input
line.  This module owns everything else: sessions, quick commands, menus and
rendering answers into image blocks.
"""
from __future__ import annotations

from .hostconfig import default_home

import itertools
import json
import logging
import os
import threading
import time
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import re

from .bridge import SetupNeeded
from .contextpacks import ContextPacks, context_instructions
from .localfiles import read_web_settings
from . import usage
from .deadlines import run_with_timeout
from .model_limits import AnswerBudget
from .protocol import (
    OP_BLOCK,
    OP_CLEAR,
    OP_ERROR,
    OP_IME,
    OP_PREVIEW,
    OP_RESPONSE,
    OP_SCREEN,
    OP_STATE,
    PAGE_DUMP_HEIGHT,
    PAGE_DUMP_WIDTH,
    PAGE_REQUEST_BYTES,
)

log = logging.getLogger("nspireai.pagehost")

KIND_AI, KIND_USER, KIND_INFO = 0, 1, 2
ACT_CLOSE, ACT_GOTO, ACT_INSERT, ACT_COMMAND, ACT_SEND, ACT_SEND_STAY = range(6)

SCREEN_ROOT = 1
SCREEN_HELP = 3             # first help page; the others follow (3-5)
SCREEN_CATEGORY_BASE = 10   # + 10 * category index + page
SCREEN_SESSIONS = 200
SCREEN_PACKS = 201
SCREEN_USAGE = 202
# Menu 6 reads the sign-in under the page host lock; a slow or stalled
# credential folder (a network share) must not freeze the calculator.
USAGE_READ_SECONDS = 2.0
# The page keeps at most this many screens (src/page/page.c MAX_SCREENS) and
# drops new ones when full, so the static menus leave room for these three.
PAGE_MAX_SCREENS = 40
DYNAMIC_SCREENS = (SCREEN_SESSIONS, SCREEN_PACKS, SCREEN_USAGE)

# Image strips keep each message small, so an answer appears progressively
# and the page's receive buffer stays modest.
STRIP_ROWS = 120
MENU_WIDTH = 312
MENU_HEIGHT = 220
SESSIONS_PER_PAGE = 7
PACKS_PER_PAGE = 8
HISTORY_TURNS = 6           # messages replayed when the page (re)opens a session
HELLO_SETTLE_SECONDS = float(os.environ.get("NSPIREAI_HELLO_SETTLE", "1.0"))
PREVIEW_MAX_H = 72          # PREVIEW_MAX_H in src/page/page.c
IME_TEXT_BYTES = 47         # IME_TEXT_CAP - 1 in src/page/page.c
WORDS_FLAG = 0x80           # in OP_IME_REQ's page byte: English word suggestions
WORD_CANDIDATES = 9         # as many as fit one bar are shown
MAX_TOOL_NOTES = 8          # progress notes shown for one question
MAX_USER_LABEL_CHARS = 80   # command label shown before a question

# A short prompt for the tiny screen.  The page renders the Markdown and LaTeX
# the model writes, and the web tools describe themselves.
# NSPIREAI_SYSTEM_PROMPT replaces it ("none" sends no prompt);
# NSPIREAI_EXTRA_PROMPT is appended to it.
DEFAULT_SYSTEM_PROMPT = (
    "You are answering on a TI-Nspire calculator with a tiny 320x240 screen. "
    "Be minimal but absolutely correct: no filler, no repetition. "
    "For math problems, show the work as short steps, then the final answer. "
    "Write math in LaTeX ($...$ inline, \\[...\\] on its own line) and keep each "
    "formula short enough for a narrow screen; no tables or wide layouts. "
    "If you are not sure of something, say so instead of guessing."
)


def effective_system_prompt() -> str:
    configured = os.environ.get("NSPIREAI_SYSTEM_PROMPT")
    if configured is None:
        prompt = DEFAULT_SYSTEM_PROMPT
    elif configured.strip().lower() in ("", "none", "off"):
        return ""
    else:
        prompt = configured.strip()
    extra = os.environ.get("NSPIREAI_EXTRA_PROMPT", "")
    return prompt + "\n\n" + extra if extra.strip() else prompt


# The Windows launcher loads the env file before importing the page host.
SYSTEM_PROMPT = effective_system_prompt()


HELP_PAGES = [
    """\
## Keys
- **enter** send · **del** erase · **esc** close
- **arrows** scroll the chat / move the cursor
- **menu** quick commands · **cat** chats, **c** there: chat with a context pack
- **var** thinking effort: off, low, high, max
- **doc** word suggestions on/off: **1-9** picks
  a word, **esc** hides them for this word
- **menu 6** usage limits · **menu 7** web search

**0** next page
""",
    """\
## Symbols
Tap ctrl/shift, then the key, or hold it.
Ctrl mappings:
- `(` `)` -> `[` `]`; `7` `8` -> `{` `}`
- `=` opens inequality menu: choose **1-6**
- `×` -> `"`; `÷` -> `\\frac{`; `^` -> `\\sqrt[]{}`
  Type index, right twice, radicand, right once.
- `−` -> `_`; `+` -> `|`; `.` -> `;`
- `1` `2` `3` -> `!` `@` `#`
- `4` `5` `6` `9` `0` -> `<` `>` `'` `"` `%`

**0** next page
""",
    """\
## Shift and math keys
Shift mappings:
- `÷` -> `\\`; `−` -> `d/dx` (`\\frac{d}{dx}`)
- `+` -> `\\int `; letters -> upper case
Esc cancels latched ctrl/shift or the menu.

**Math keys**
- `x²` types `^2`; with ctrl `\\sqrt{`
- fraction key types `\\frac{`; with ctrl `}{`
- `e^x` `10^x` `trig` type `e^` `10^` `\\sin(`
- With ctrl: `\\ln(` `\\log(` `\\cos(`

**0** back to the menu
""",
]
HELP_TEXT = "\n".join(HELP_PAGES)  # part of the menu version


TAG_END = "\x1f"  # the page ends its tags with a unit separator


def parse_tags(text: str) -> tuple[dict[str, str], str]:
    """Split the page's "#think:<level> #cmd:<id> " tags from a request.

    The page ends its tags with TAG_END, which cannot be typed, so a question
    that itself begins with "#think:" is not mistaken for a tag.  Requests
    without TAG_END (older pages) are parsed leniently.
    """
    tags: dict[str, str] = {}
    head, separator, body = text.partition(TAG_END)
    if separator:
        for token in head.split():
            key, colon, value = token[1:].partition(":")
            if token.startswith("#") and colon and key in ("think", "cmd"):
                tags.setdefault(key, value)
        return tags, body
    while text.startswith("#"):
        head, sep, rest = text.partition(" ")
        key, colon, value = head[1:].partition(":")
        if not colon or key not in ("think", "cmd") or key in tags:
            break
        tags[key] = value
        text = rest if sep else ""
    return tags, text


_STRONG_MATH = re.compile(r"[\\^_{}]|[A-Za-z0-9)\]][=<>+*/][A-Za-z0-9(\\\[-]|[A-Za-z]\(")
_WEAK_MATH = re.compile(r"[-+]?\d+(\.\d+)?[A-Za-z]{0,2}|[A-Za-z]|[-+=<>*/()\[\]|]+")
_TRAILING = ".,;:?!"
_CJK_RUN = re.compile(r"([\u2e80-\u303f\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef]+)")


def close_groups(latex: str) -> str:
    """Make half-typed LaTeX renderable: close braces, fill empty groups."""
    depth = 0
    for index, char in enumerate(latex):
        if char == "\\":
            continue
        if index and latex[index - 1] == "\\":
            continue
        if char == "{":
            depth += 1
        elif char == "}" and depth:
            depth -= 1
    latex += "}" * depth
    latex = re.sub(r"\{\s*\}", r"{\\cdots}", latex)
    return re.sub(r"[\^_]$", "", latex)  # a dangling ^ or _ has nothing to raise yet


def auto_math(text: str) -> str:
    """Wrap the math-looking parts of plain input in $...$.

    The calculator user types `solve x^2 + \\frac{1}{2} = 0` without dollar
    signs; spans of math-like tokens become inline math so the preview and
    the chat history show them typeset.  Text that already uses $ or \\( is
    left alone.
    """
    if "$" in text or "\\(" in text or "\\[" in text:
        return text
    # Chinese is written without spaces: "求x^2的导数" is three parts.
    parts = [piece for part in re.split(r"(\s+)", text) for piece in _CJK_RUN.split(part)]
    out: list[str] = []
    span: list[str] = []

    def flush() -> None:
        while span and span[-1].isspace():
            out_tail.append(span.pop())
        body = "".join(span)
        strong = any(_STRONG_MATH.search(t) for t in span)
        operators = any(t in ("=", "+", "-", "*", "/", "<", ">") for t in span)
        operands = sum(1 for t in span if not t.isspace() and t not in "=+-*/<>")
        if body and (strong or (operators and operands >= 2)):
            tail = ""
            while body and body[-1] in _TRAILING:
                tail = body[-1] + tail
                body = body[:-1]
            out.append("$" + close_groups(body) + "$" + tail)
        else:
            out.append(body)
        out.extend(reversed(out_tail))
        out_tail.clear()
        span.clear()

    out_tail: list[str] = []
    for part in parts:
        if not part:
            continue
        core = part.rstrip(_TRAILING)
        mathy = bool(core) and (bool(_STRONG_MATH.search(core)) or bool(_WEAK_MATH.fullmatch(core)))
        if part.isspace():
            if span:
                span.append(part)
            else:
                out.append(part)
        elif mathy:
            span.append(part)
        else:
            flush()
            out.append(part)
    flush()
    return "".join(out)


def parse_kv(text: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for part in text.split(";"):
        key, sep, value = part.partition("=")
        if sep:
            fields[key.strip()] = value.strip()
    return fields


def ascii_label(text: str, limit: int, fallback: str = "chat") -> str:
    """Printable ASCII for the page title bar. The page reads each OP_STATE value up to the
    next ";", so only ";" is removed (an "=" inside a value is kept, e.g. "3x+5=20")."""
    kept = "".join(c for c in text if 32 <= ord(c) < 127 and c != ";").strip()
    kept = " ".join(kept.split())
    return (kept[:limit] or fallback) if len(kept) >= 2 else fallback


def png_from_rgb565_runs(payload: bytes) -> tuple[int, int, bytes]:
    """Decode an OP_DUMP payload into PNG bytes (no third-party imports)."""
    import struct

    if len(payload) < 5 or payload[4] != 1 or (len(payload) - 5) % 3:
        raise ValueError("unsupported dump format")
    width, height = struct.unpack_from(">HH", payload)
    if not (1 <= width <= PAGE_DUMP_WIDTH and 1 <= height <= PAGE_DUMP_HEIGHT):
        raise ValueError("invalid dump dimensions")
    expected = width * height * 3
    rows = bytearray()
    pixels = bytearray()
    for i in range(5, len(payload) - 2, 3):
        count = payload[i]
        if len(pixels) + 3 * count > expected:
            raise ValueError("dump runs exceed screen size")
        v = (payload[i + 1] << 8) | payload[i + 2]
        r, g, b = (v >> 11) & 31, (v >> 5) & 63, v & 31
        rgb = bytes(((r * 255 + 15) // 31, (g * 255 + 31) // 63, (b * 255 + 15) // 31))
        pixels += rgb * count
    if len(pixels) != expected:
        raise ValueError(f"dump has {len(pixels) // 3} pixels, expected {width * height}")
    for y in range(height):
        rows.append(0)
        rows += pixels[y * width * 3:(y + 1) * width * 3]

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    png = b"\x89PNG\r\n\x1a\n"
    png += chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(bytes(rows), 6))
    png += chunk(b"IEND", b"")
    return width, height, png


@dataclass
class PageInfo:
    conversation_id: int
    version: int = 0
    blocks: int = 0
    session: int = 0
    menu_version: int = 0
    max_packet: int = 0


class PageHost:
    """Drives one connected page.  `send(opcode, request_id, conversation_id,
    payload)` must fragment and transmit a logical message."""

    def __init__(self, send: Callable[[int, int, int, bytes], None], backend,
                 home: Optional[Path] = None):
        # Imported here so that the echo-only text bridge keeps working when
        # the rendering dependencies are not installed.
        from . import imagecodec, render
        from .commands import CommandSet
        from .sessions import SessionStore

        self.send = send
        self.backend = backend
        self.imagecodec = imagecodec
        self.render = render
        # Info notes are tinted gray by the page; render them in full ink.
        self.cfg = render.RenderConfig.from_env(max_height=3000, info_ink=0)
        self.home = Path(home) if home else Path(os.environ.get(
            "NSPIREAI_HOME", str(default_home())))
        self.store = SessionStore(self.home)
        self.packs = ContextPacks(self.home)
        self._pack_names: list[str] = []
        self.commands = CommandSet.load(
            Path(__file__).with_name("commands.default.json"),
            self.home / "commands.json")
        self.page: Optional[PageInfo] = None
        self.lock = threading.RLock()
        self._usage_reads = threading.BoundedSemaphore(1)
        self._refresh_lock = threading.Lock()
        self._refresh_running = False
        self._refresh_pending = False
        self._ids = itertools.count(1)
        self._screens: Optional[list[bytes]] = None
        self.words = None                   # bridge/wordcomplete.py, loaded by load_words()
        self.web = self._load_web()         # bridge/webtools.py, None = unavailable
        self.settings = self._load_settings()
        self._backend_tools = bool(getattr(backend, "supports_tools", False))
        self.menu_version = self._menu_version()

    # ----- helpers -------------------------------------------------------

    def _menu_version(self) -> int:
        digest = zlib.crc32(repr(self.commands.to_dict()).encode("utf-8"))
        digest = zlib.crc32(HELP_TEXT.encode("utf-8"), digest)
        digest = zlib.crc32(b"web" if self.web_enabled else b"", digest)
        return digest % 9000 + 1

    # ----- settings and internet access ------------------------------------

    def _load_settings(self) -> dict:
        return read_web_settings(self.home / "settings.json", log)

    def _save_settings(self, settings: dict) -> bool:
        try:
            self.home.mkdir(parents=True, exist_ok=True)
            temporary = self.home / ".settings.json.tmp"
            temporary.write_text(json.dumps(settings, indent=1, sort_keys=True),
                                 encoding="utf-8")
            os.replace(temporary, self.home / "settings.json")
        except OSError as exc:
            log.warning("cannot save settings.json: %s", exc)
            return False
        return True

    def _load_web(self):
        """The web tools, or None when they are unavailable or turned off
        for good with NSPIREAI_WEB=0."""
        if os.environ.get("NSPIREAI_WEB", "1").strip().lower() in ("0", "off", "no", "false"):
            return None
        try:
            from .webtools import WebTools

            return WebTools.from_env()
        except Exception as exc:
            log.warning("internet access is unavailable: %s: %s", type(exc).__name__, exc)
            return None

    @property
    def web_enabled(self) -> bool:
        return (self.web is not None and getattr(self.backend, "supports_tools", False)
                and getattr(self, "settings", {}).get("web", True) is True)

    def set_web(self, enabled: bool) -> bool:
        with self.lock:
            settings = {**self.settings, "web": bool(enabled)}
            if not self._save_settings(settings):
                return False
            self.settings = settings
            self._screens = None
            self.menu_version = self._menu_version()
            return True

    def _conversation(self) -> int:
        return self.page.conversation_id if self.page else 0

    def _send(self, opcode: int, payload: bytes, request_id: Optional[int] = None) -> None:
        self.send(opcode, request_id if request_id is not None else next(self._ids),
                  self._conversation(), payload)

    def send_state(self) -> None:
        session = self.store.active()
        title = ascii_label(session.title, 16)
        if session.pack:
            title = f"{ascii_label(session.pack, 8, 'context')}: {title}"[:16]
        self._send(OP_STATE, f"s={session.id};t={title};mv={self.menu_version}".encode("ascii"))

    def send_image(self, kind: int, image, block_id: int,
                   live: Callable[[], bool] = lambda: True) -> None:
        """Send an image as strips; strips after the first join seamlessly."""
        width, height = image.size
        for top in range(0, height, STRIP_ROWS):
            strip = image.crop((0, top, width, min(height, top + STRIP_ROWS)))
            payload = bytearray(self.imagecodec.encode_block(kind, strip, block_id, bpp=4))
            if top > 0:
                payload[7] |= 1  # continuation: no gap above
            if not live():
                return
            self._send(OP_BLOCK, bytes(payload))

    def send_info(self, text: str, live: Callable[[], bool] = lambda: True) -> None:
        self.send_image(KIND_INFO, self.render.render_info(text, self.cfg), 0, live=live)

    def send_history(self) -> None:
        session = self.store.active()
        self._send(OP_CLEAR, b"")
        for message in session.messages[-HISTORY_TURNS:]:
            if message["role"] == "user":
                shown = self._user_display(message["content"], message.get("cmd"))
                image = self.render.render_user_turn(shown, self.cfg)
                self.send_image(KIND_USER, image, 0)
            else:
                self.send_image(KIND_AI, self.render.render_markdown(message["content"], self.cfg), 0)

    def _user_display(self, text: str, cmd: Optional[str]) -> str:
        # Every live turn fits the wire byte limit. Bound saved text to at
        # most that many characters before passing it to math and layout.
        shown = auto_math(text[:PAGE_REQUEST_BYTES])
        label = cmd or ""
        if len(text) > PAGE_REQUEST_BYTES or len(label) > MAX_USER_LABEL_CHARS:
            shown += "\n" + self.render.TRUNCATED_NOTE
        return f"[{label[:MAX_USER_LABEL_CHARS]}] {shown}" if label else shown

    # ----- screens -------------------------------------------------------

    def _screen(self, screen_id: int, title: str, items: list[tuple[str, str, int, bytes]],
                footer: Optional[str], show: bool = False) -> bytes:
        """items: (key, label, action, arg)."""
        cfg = self.render.RenderConfig(**{**self.cfg.__dict__, "width": MENU_WIDTH})
        image = self.render.render_menu(title, [(k, label) for k, label, _, _ in items],
                                        cfg, footer=footer, height_limit=MENU_HEIGHT)
        keys = [self.imagecodec.ScreenKey(key=k, action=action, arg=arg)
                for k, _, action, arg in items]
        return self.imagecodec.encode_screen(screen_id, 1 if show else 0, keys, image, bpp=4)

    def build_screens(self) -> list[bytes]:
        screens: list[bytes] = []
        categories = self.commands.categories[:5]   # 6-9 are fixed entries
        root: list[tuple[str, str, int, bytes]] = []
        for index, category in enumerate(categories):
            root.append((str(index + 1), category.display, ACT_GOTO,
                         bytes([SCREEN_CATEGORY_BASE + 10 * index])))
        # 6 was Chinese input until 2026-12-01; the other numbers stay where
        # the user learned them.
        root.append(("6", "Usage", ACT_SEND_STAY, b"usage.show"))
        if self.web is not None and getattr(self.backend, "supports_tools", False):
            state = "on" if self.web_enabled else "off"
            root.append(("7", f"Web search: {state}", ACT_SEND, b"web.toggle"))
        root.append(("8", "Chats", ACT_SEND_STAY, b"session.list"))
        root.append(("9", "Help", ACT_GOTO, bytes([SCREEN_HELP])))
        screens.append(self._screen(SCREEN_ROOT, "Menu", root, "number = choose · esc = close"))

        # Room for category pages after the root, help and dynamic screens; each
        # category keeps at least one page.
        room = PAGE_MAX_SCREENS - len(DYNAMIC_SCREENS) - 1 - len(HELP_PAGES)
        for index, category in enumerate(categories):
            later = len(categories) - index - 1
            pages = self.commands.pages(category.id, per_page=9)[:9]
            keep = max(1, min(len(pages), room - later))
            if keep < len(pages):
                log.warning("menu %d: %d of %d command pages left out (the calculator page "
                            "holds %d screens)", index + 1, len(pages) - keep, len(pages), PAGE_MAX_SCREENS)
                pages = pages[:keep]
            room -= len(pages)
            for page_number, page in enumerate(pages):
                items: list[tuple[str, str, int, bytes]] = []
                for slot, item in enumerate(page):
                    label = item.display
                    if item.type == "insert":
                        action, arg = ACT_INSERT, item.text.encode("ascii", "replace")
                    else:
                        action, arg = ACT_COMMAND, f"{item.id}|{item.label}".encode("ascii", "replace")
                    items.append((str(slot + 1), label, action, arg))
                base = SCREEN_CATEGORY_BASE + 10 * index
                if len(pages) > 1:
                    nxt = base + (page_number + 1) % len(pages)
                    items.append(("0", "more…", ACT_GOTO, bytes([nxt])))
                    footer = f"page {page_number + 1}/{len(pages)} · esc = close"
                else:
                    items.append(("0", "back", ACT_GOTO, bytes([SCREEN_ROOT])))
                    footer = "esc = close"
                screens.append(self._screen(base + page_number,
                                            category.display, items, footer))

        cfg = self.render.RenderConfig(**{**self.cfg.__dict__, "width": MENU_WIDTH,
                                          "max_height": MENU_HEIGHT, "font_size": 12})
        for index, text in enumerate(HELP_PAGES):
            image = self.render.render_markdown(text, cfg)
            if image.size[1] > MENU_HEIGHT:
                image = image.crop((0, 0, MENU_WIDTH, MENU_HEIGHT))
            nxt = SCREEN_HELP + index + 1 if index + 1 < len(HELP_PAGES) else SCREEN_ROOT
            keys = [self.imagecodec.ScreenKey(key="0", action=ACT_GOTO, arg=bytes([nxt]))]
            screens.append(self.imagecodec.encode_screen(SCREEN_HELP + index, 0, keys, image, bpp=4))
        return screens

    def send_screens(self) -> None:
        if self._screens is None:
            self._screens = self.build_screens()
        for payload in self._screens:
            self._send(OP_SCREEN, payload)

    def send_sessions_screen(self, page_number: int = 0) -> None:
        sessions = self.store.list()
        active = self.store.active()
        pages = max(1, (len(sessions) + SESSIONS_PER_PAGE - 1) // SESSIONS_PER_PAGE)
        page_number %= pages
        shown = sessions[page_number * SESSIONS_PER_PAGE:(page_number + 1) * SESSIONS_PER_PAGE]
        items: list[tuple[str, str, int, bytes]] = []
        for slot, session in enumerate(shown):
            mark = "● " if session.id == active.id else ""
            title = session.title
            if session.pack:
                title = f"[{ascii_label(session.pack, 8, 'context')}] {title}"
            items.append((str(slot + 1), f"{mark}{title}", ACT_SEND,
                          f"session.select {session.id}".encode("ascii")))
        if pages > 1:
            items.append(("8", "more…", ACT_SEND_STAY,
                          f"session.list {page_number + 1}".encode("ascii")))
        items.append(("9", "New chat", ACT_SEND, b"session.new"))
        items.append(("c", "New chat with context", ACT_SEND_STAY, b"pack.list"))
        items.append(("0", "Delete current", ACT_SEND_STAY,
                      f"session.delete {active.id}".encode("ascii")))
        footer = f"page {page_number + 1}/{pages} · esc = close"
        self._send(OP_SCREEN, self._screen(SCREEN_SESSIONS, "Chats", items, footer, show=True))

    def usage_text(self, now: Optional[float] = None) -> str:
        now = time.time() if now is None else now
        state = getattr(self.backend, "usage_state", None)
        if not callable(state):
            lines = ["**Usage**", "", "Usage limits show here when NspireAI uses your ChatGPT plan.",
                     "With an OpenAI API key, see platform.openai.com/usage."]
        else:
            reason = None
            try:
                result = run_with_timeout(state, USAGE_READ_SECONDS, self._usage_reads, "usage-read")
            except usage.UsageUnavailable as exc:
                result, reason = False, str(exc)
            except TimeoutError:
                result, reason = False, "The sign-in on the PC is slow to respond. Try again in a moment."
            except Exception as exc:  # a damaged credential file must not break the menu
                log.warning("usage state failed (%s)", type(exc).__name__)
                result = False
            if result is None:
                lines = ["**ChatGPT plan usage**", "",
                         "Not signed in. Sign in with ChatGPT in the NspireAI app on the PC."]
            elif result is False:
                lines = ["**ChatGPT plan usage**", "", reason or "Could not read the sign-in on the PC.",
                         f"Manage usage: {usage.MANAGE_USAGE_URL}"]
            else:
                lines = usage.usage_lines(*result, now)
        return "\n".join(lines) + "\n\n**0** back · **esc** close"

    def send_usage_screen(self) -> None:
        cfg = self.render.RenderConfig(**{**self.cfg.__dict__, "width": MENU_WIDTH,
                                          "max_height": MENU_HEIGHT, "font_size": 12})
        image = self.render.render_markdown(self.usage_text(), cfg)
        if image.size[1] > MENU_HEIGHT:
            image = image.crop((0, 0, MENU_WIDTH, MENU_HEIGHT))
        keys = [self.imagecodec.ScreenKey(key="0", action=ACT_GOTO, arg=bytes([SCREEN_ROOT]))]
        self._send(OP_SCREEN, self.imagecodec.encode_screen(SCREEN_USAGE, 1, keys, image, bpp=4))

    def send_packs_screen(self, page_number: int = 0) -> None:
        packs = self.packs.list()
        self._pack_names = [pack.name for pack in packs]
        pages = max(1, (len(packs) + PACKS_PER_PAGE - 1) // PACKS_PER_PAGE)
        page_number %= pages
        start = page_number * PACKS_PER_PAGE
        items: list[tuple[str, str, int, bytes]] = []
        for slot, pack in enumerate(packs[start:start + PACKS_PER_PAGE]):
            k = max(1, round(pack.tokens / 1000))
            label = f"{pack.name} · {k}k tokens" + (" · cut" if pack.truncated else "")
            items.append((str(slot + 1), label, ACT_SEND,
                          f"pack.new {start + slot}".encode("ascii")))
        if len(packs) > PACKS_PER_PAGE:
            items.append(("9", "more…", ACT_SEND_STAY,
                          f"pack.list {page_number + 1}".encode("ascii")))
        items.append(("0", "back", ACT_SEND_STAY, b"session.list"))
        title = "New chat with context" if packs else "No context packs on the PC"
        footer = ("pack text goes with each question · esc = close" if packs
                  else "put files in NspireAI\\context\\<pack>")
        self._send(OP_SCREEN, self._screen(SCREEN_PACKS, title, items, footer, show=True))
        if not packs:
            self.send_info(str(self.home / "context" / "<pack name>"))

    # ----- page events ---------------------------------------------------

    def on_hello(self, conversation_id: int, payload: bytes) -> None:
        fields = parse_kv(payload.decode("ascii", "replace"))

        def number(key: str) -> int:
            try:
                return int(fields.get(key, "0"))
            except ValueError:
                return 0

        with self.lock:
            self.page = PageInfo(conversation_id, number("v"), number("n"),
                                 number("sid"), number("mv"), number("max"))
            # Always send everything.  The page notes the menu version and
            # the session as soon as STATE arrives, so after a link that
            # dropped half-way its HELLO would claim data it never received.
            self.send_state()
        # Give a page that has just opened a moment before the bulk of it.
        time.sleep(HELLO_SETTLE_SECONDS)
        with self.lock:
            self.send_screens()
            self.send_history()
        # Context files added since the last open feed the word suggestions.
        self.queue_refresh()

    def queue_refresh(self, *, initial: bool = False) -> None:
        with self._refresh_lock:
            if self._refresh_running:
                self._refresh_pending = True
                return
            self._refresh_running = True
        try:
            threading.Thread(target=lambda: self._run_refresh(initial),
                             name="nspire-words", daemon=True).start()
        except BaseException:
            with self._refresh_lock:
                self._refresh_running = False
                self._refresh_pending = False
            raise

    def _run_refresh(self, initial: bool) -> None:
        while True:
            if initial:
                self.load_words()
                initial = False
            else:
                self._refresh_words()
            with self._refresh_lock:
                if not self._refresh_pending:
                    self._refresh_running = False
                    return
                self._refresh_pending = False

    def _refresh_words(self) -> None:
        words = self.words
        if words is not None and getattr(words, "ready", False):
            try:
                words.refresh()
            except Exception as exc:
                log.warning("context files not rescanned (%s)", type(exc).__name__)
        try:
            self.packs.refresh()
        except Exception as exc:
            log.warning("context packs not rescanned (%s)", type(exc).__name__)

    def on_action(self, payload: bytes) -> None:
        action = payload.decode("ascii", "replace").strip()
        name, _, arg = action.partition(" ")
        with self.lock:
            try:
                if name == "session.list":
                    self.send_sessions_screen(int(arg) if arg.isdigit() else 0)
                elif name == "pack.list":
                    self.send_packs_screen(int(arg) if arg.isdigit() else 0)
                elif name == "pack.new":
                    index = int(arg) if arg.isdigit() else -1
                    pack_name = self._pack_names[index] if 0 <= index < len(self._pack_names) else None
                    pack = next((p for p in self.packs.list() if p.name == pack_name), None)
                    if pack is None:
                        self.send_info("That context pack is no longer on the PC.")
                        self.send_packs_screen()
                    else:
                        self.store.create(pack=pack.name)
                        self.send_state()
                        self.send_history()
                        k = max(1, round(pack.tokens / 1000))
                        self.send_info(f"Context pack: {pack.name}. Each question also sends its text "
                                       f"(about {k}k tokens), so answers take a little longer and use "
                                       "more of your ChatGPT plan.")
                elif name == "session.new":
                    self.store.create()
                    self.send_state()
                    self.send_history()
                elif name == "session.select" and arg.isdigit():
                    self.store.select(int(arg))
                    self.send_state()
                    self.send_history()
                elif name == "session.delete" and arg.isdigit():
                    before = self.store.active()
                    after = self.store.delete(int(arg))
                    if (after.id, after.created) != (before.id, before.created):
                        self.send_state()
                        self.send_history()
                    self.send_sessions_screen(0)
                elif name == "usage.show":
                    self.send_usage_screen()
                elif name == "web.toggle" and self.web is not None \
                        and getattr(self.backend, "supports_tools", False):
                    if self.set_web(not self.web_enabled):
                        self.send_state()
                        self.send_screens()
                        self.send_info("Web search is on." if self.web_enabled
                                       else "Web search is off.")
                    else:
                        self.send_info("Could not save the web setting")
                else:
                    log.warning("unknown page action")
            except Exception as exc:  # never let a menu action kill the reader
                log.warning("page action failed (%s)", type(exc).__name__)
                self.send_info(f"action failed: {type(exc).__name__}")

    def on_preview(self, request_id: int, payload: bytes) -> None:
        """Typeset the input line while the user types."""
        text = payload.decode("utf-8", "replace")
        typeset = auto_math(text)
        if typeset == text and text.isascii():
            self._send(OP_PREVIEW, b"", request_id)  # the raw line says it all
            return
        image = self.render.render_preview(typeset, self.cfg) if hasattr(
            self.render, "render_preview") else self.render.render_markdown(typeset, self.cfg)
        width, height = image.size
        if height > PREVIEW_MAX_H:  # keep the end, where the user is typing
            image = image.crop((0, height - PREVIEW_MAX_H, width, height))
        payload = self.imagecodec.encode_block(KIND_USER, image, request_id & 0xFFFFFFFF, bpp=4)
        self._send(OP_PREVIEW, payload, request_id)

    def bind_request(self):
        with self.lock:
            session = self.store.active()
            return session.id, session.created, self.page

    def on_request(self, request_id: int, payload: bytes, binding=None,
                   live: Callable[[], bool] = lambda: True, *, budget=None) -> None:
        """Answer one question.  Runs on the bridge's worker thread."""
        if budget is None:
            budget = AnswerBudget()
        session_id, created, page = self.bind_request() if binding is None else binding

        def current_page() -> bool:
            return live() and self.page is page

        def visible() -> bool:
            active = self.store.active()
            return active.id == session_id and active.created == created and current_page()

        def chat_exists() -> bool:
            try:
                session = self.store.get(session_id)
            except KeyError:
                return False
            return session.created == created

        def still_wanted() -> bool:
            # Closing the page or deleting the chat stops further requests.
            return current_page() and chat_exists()

        def web_permitted() -> bool:
            with self.lock:
                return self.web_enabled and still_wanted()

        budget.chat_exists = still_wanted

        tags, text = parse_tags(payload.decode("utf-8", "replace"))
        text = text.strip()
        effort = tags.get("think")
        command = tags.get("cmd") or None

        def chat_too_long() -> bool:
            if not self.store.too_large_for_request(session_id):
                return False
            self._send(OP_ERROR, b"This chat is too long; start a new chat (cat)", request_id)
            return True

        with self.lock:
            if not current_page():
                return
            if not chat_exists():
                if current_page():
                    self._send(OP_RESPONSE, b"", request_id)
                return
            if chat_too_long():
                return
            label = self.commands.label(command) if command else None
            if not current_page():
                return
            self.store.append(session_id, "user", text, think=effort, cmd=label)
            if self.words is not None:
                try:
                    self.words.learn_text(text)
                except Exception as exc:
                    log.warning("words not learned: %s: %s", type(exc).__name__, exc)
            if visible():
                shown = self._user_display(text, label)
                self.send_image(KIND_USER, self.render.render_user_turn(shown, self.cfg),
                                request_id, live=current_page)
            if chat_too_long():
                return
            messages = self._context(session_id, command, text, visible)
            tools = self.web.session(text, permitted=web_permitted) if self.web_enabled else None
        notes = itertools.count()

        def progress(note: str) -> None:
            """Show what the model is looking up while the user waits."""
            if next(notes) >= MAX_TOOL_NOTES:
                return
            with self.lock:
                if visible():
                    self.send_info(note, live=current_page)

        try:
            if not current_page():
                return
            budget.check()
            answer = self._complete(messages, effort, tools, progress, budget=budget)
            budget.check()
        except SetupNeeded as exc:
            # Shown in full, but not part of the conversation.
            with self.lock:
                if visible():
                    self.send_image(KIND_INFO, self.render.render_markdown(str(exc), self.cfg),
                                    request_id, live=current_page)
                if current_page():
                    self._send(OP_RESPONSE, b"", request_id)
            return
        except Exception as exc:
            log.error("backend failed (%s)", type(exc).__name__)
            from .chatgpt_auth import ChatGPTError
            reason = str(exc) if isinstance(exc, ChatGPTError) else f"{type(exc).__name__}: {exc}"
            with self.lock:
                if current_page():
                    self._send(OP_ERROR, reason.encode("ascii", "replace")[:200], request_id)
            return
        with self.lock:
            if not current_page():
                return
            if not chat_exists():
                # Deleted while the model was thinking; the same number may
                # already belong to a new chat, which must not get the answer.
                self.send_info("That chat was deleted; its answer was dropped.", live=current_page)
            else:
                saved = False
                try:
                    self.store.append(session_id, "assistant", answer)
                    saved = True
                except Exception as exc:
                    log.warning("could not save answer in chat %s (%s: %s)",
                                session_id, type(exc).__name__, exc)
                if visible():
                    self.send_image(KIND_AI, self.render.render_markdown(answer, self.cfg),
                                    request_id, live=current_page)
                    if not saved:
                        self.send_info("This answer could not be saved.", live=current_page)
                elif saved:
                    # The user switched chats while the model was thinking.
                    self.send_info(f"The answer was saved in chat {session_id}.", live=current_page)
                elif current_page():
                    self.send_info("The answer could not be saved.", live=current_page)
            if not current_page():
                return
            self._send(OP_RESPONSE, b"", request_id)
            tools = bool(getattr(self.backend, "supports_tools", False))
            if tools != self._backend_tools:
                # The backend became ready (an API key appeared): the menu
                # gains its web switch.
                self._backend_tools = tools
                self.menu_version = self._menu_version()
                self._screens = None
                self.send_screens()
            self.send_state()  # the first message sets the session title

    def _context(self, session_id: int, command: Optional[str], text: str,
                 visible: Callable[[], bool] = lambda: True) -> list[dict]:
        from .sessions import context_messages

        session = self.store.get(session_id)
        messages = context_messages(session)
        if command and messages and messages[-1]["role"] == "user":
            # The stored message keeps what the user typed; the model gets
            # the expanded command prompt.
            messages[-1] = {"role": "user", "content": self.commands.expand(command, text)}
        instructions = [{"role": "system", "content": SYSTEM_PROMPT}] if SYSTEM_PROMPT else []
        if session.pack:
            material = self.packs.text(session.pack)
            if material is not None:
                instructions.append({"role": "system", "content": context_instructions(session.pack, material)})
            elif visible() and any(pack.name == session.pack for pack in self.packs.list()):
                # Scanned PDFs have no text layer.
                self.send_info(f"Context pack {session.pack} has no readable text; answering without it.",
                               live=visible)
            elif visible():
                self.send_info(f"Context pack {session.pack} is not on this PC; answering without it.",
                               live=visible)
        return instructions + messages

    def _complete(self, messages: list[dict], effort: Optional[str], tools=None,
                  progress: Optional[Callable[[str], None]] = None, *, budget: AnswerBudget) -> str:
        complete = getattr(self.backend, "complete", None)
        if not callable(complete):
            return self.backend.answer(messages[-1]["content"])
        options = dict(effort=effort)
        if tools is not None:
            options.update(tools=tools, progress=progress)
        if getattr(self.backend, "supports_chat_binding", False) is True:
            options["budget"] = budget
        return complete(messages, **options)

    # ----- word suggestions ----------------------------------------------

    def load_words(self) -> None:
        """Load the word list (a second or two the first time); call from a thread."""
        try:
            from .wordcomplete import WordCompleter

            completer = WordCompleter(self.home)
            completer.load()
            self.words = completer
        except Exception as exc:
            log.warning("word suggestions are unavailable: %s: %s", type(exc).__name__, exc)

    def on_ime(self, request_id: int, payload: bytes) -> None:
        """Suggestions for the word being typed (page byte 0x80, then the letters).

        Anything else is a page from before pinyin input was removed: it gets
        an empty answer, which hides its bar."""
        if not payload:
            return
        letters = payload[1:].decode("ascii", "ignore")
        if payload[0] & WORDS_FLAG:
            self._on_words(request_id, letters)
        else:
            self._send(OP_IME, bytes([0, 0, 0, 0]), request_id)

    def _on_words(self, request_id: int, letters: str) -> None:
        """English suggestions for the word being typed: one bar, no pages.

        Each candidate replaces the typed letters (``consumed``) with the
        word and a space.  No candidates: an empty answer, and the page
        hides the bar.
        """
        engine = self.words
        ready = engine is not None and getattr(engine, "ready", False)
        found = engine.candidates(letters, WORD_CANDIDATES) if ready else []
        found = [word for word in found if len(word) + 1 <= IME_TEXT_BYTES and word.isascii()]
        pages = self.render.layout_candidates(found, self.cfg) if found else []
        if not pages:
            self._send(OP_IME, bytes([0, 0, 0, 0]), request_id)
            return
        first, count = pages[0]
        shown = found[first:first + count]
        image = self.render.render_candidates(shown, self.cfg)
        body = bytes([len(shown), 0, 0, 0])
        for word in shown:
            text = (word + " ").encode("ascii")
            body += bytes([len(letters), len(text)]) + text
        body += self.imagecodec.encode_block(KIND_AI, image, request_id & 0xFFFFFFFF, bpp=2)
        self._send(OP_IME, body, request_id)
