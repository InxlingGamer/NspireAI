"""NspireAI desktop app core: no Qt here, so every rule is unit-tested.

Start, Stop and Status preserve the Windows launcher behaviour:
  - the bridge is the same code (scripts/win/run_bridge.py, run as
    "<bridge runner> --bridge chatgpt"), with the same environment
    (PYTHONUNBUFFERED=1, NSPIREAI_NO_TAKEOVER=1, NSPIREAI_FORCE_TAKEOVER=0,
    NSPIREAI_HOME), output appended to <home>/bridge.log, no window;
  - the app talks to it only through the control endpoint (bridge.port +
    bridge.token: "status" and "stop");
  - Stop asks the bridge to stop and waits for it; the bridge refuses while
    the calculator page is open or silent. Nothing is ever killed.
The only new thing: a start that is still waiting for USB (before the
bridge has opened anything) can be cancelled; the runner itself checks that
it has not got past the USB wait (desktop/runner.py).
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime
import fnmatch
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Callable, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bridge.control import call as control_call, read_port  # noqa: E402
from bridge.hostconfig import default_home  # noqa: E402
from bridge.localfiles import (BAD_FILE_ERRORS, MAX_ENV_BYTES, MAX_SETTINGS_BYTES,  # noqa: E402
                               read_bytes, read_object, read_web_settings, warn_bad_file)

log = logging.getLogger(__name__)
APP_BOOLEAN_SETTINGS = ("start_bridge_on_open", "tray_hint_shown")

LOG_ROTATE_BYTES = 20 * 1024 * 1024
START_TIMEOUT = 60.0
STOP_TIMEOUT = 30.0
WAIT_LINE = "waiting for a TI-Nspire CX II on USB"
STUDENT_PATTERN = "ti-nspire*student software.exe"
PROBLEM = re.compile(r"SEVERE|Traceback|ERR |ERROR|DISCONNECTED|Exception|refus|failed", re.I)
ENV_KEYS = ("CHATGPT_MODEL", "CHATGPT_REASONING", "NSPIREAI_KEEP_AWAKE", "NSPIREAI_EXTRA_PROMPT")
CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_CONSOLE = 0x00000010
CREATE_NEW_PROCESS_GROUP = 0x00000200


def license_file(app_folder: Optional[Path] = None, source_root: Optional[Path] = None) -> Path:
    """Release notices live next to the exe (ROOT is _internal in a frozen app)."""
    folder = Path(app_folder) if app_folder is not None else (
        Path(sys.executable).parent if getattr(sys, "frozen", False) else ROOT)
    notice = folder / "THIRD-PARTY-LICENSES.txt"
    return notice if notice.is_file() else (Path(source_root) if source_root is not None else ROOT) / "NOTICE.md"


def hidden_console():
    """Like start.ps1's "Start-Process -WindowStyle Hidden": a new console whose window
    is hidden. Console programs the bridge starts (the USB probe, TI's Java) share it,
    so no window ever appears. (CREATE_NO_WINDOW would leave the bridge without a
    console, and each of those programs would open a visible one.)"""
    info = subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = 0  # SW_HIDE
    return dict(creationflags=CREATE_NEW_CONSOLE | CREATE_NEW_PROCESS_GROUP, startupinfo=info)


class UserError(Exception):
    """A refusal or failure the user can act on; the message says what to do."""


@dataclass
class Status:
    bridge: str = "stopped"          # stopped | starting | waiting | running
    page_state: str = ""             # none | open | closed | silent ("" when not running)
    helper_state: str = ""           # running | restarting
    helper_restarts: int = 0
    reachable: bool = False          # control endpoint answered
    detail: str = ""
    chatgpt_usage_limit_at: Optional[float] = None

    @property
    def page_may_be_open(self) -> bool:
        # HANDOFF §6: "silent" is never "closed".
        return self.bridge == "running" and self.page_state in ("open", "silent")


@dataclass
class ChatStatus:
    signed_in: bool = False
    email: str = ""
    plan_usage: bool = False
    error: str = ""


@dataclass
class StartResult:
    outcome: str                     # already | running | waiting | starting
    message: str
    log_tail: list = field(default_factory=list)


def frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def runner_command(*args: str) -> list[str]:
    """How to run "<runner> args": the console runner exe when frozen, else python."""
    if frozen():
        return [str(Path(sys.executable).with_name("nspireai-bridge.exe")), *args]
    python = Path(sys.executable)
    if python.name.lower() == "pythonw.exe":
        python = python.with_name("python.exe")
    return [str(python), str(ROOT / "desktop" / "main.py"), *args]


def script_command(script: str, *args: str) -> list[str]:
    """Run one of the bundled scripts (e.g. scripts/chatgpt.py) the same way."""
    path = ROOT / script
    if frozen():
        return runner_command(str(path), *args)
    return runner_command()[:1] + [str(path), *args]


class AppCore:
    def __init__(self, home: Optional[Path] = None, *, control=control_call, winapi=None,
                 popen=subprocess.Popen, clock=time.monotonic, sleep=time.sleep):
        self.home = Path(home) if home else default_home()
        self.control = control
        if winapi is None:
            from . import winapi as winapi_module
            winapi = winapi_module
        self.winapi = winapi
        self.popen = popen
        self.clock = clock
        self.sleep = sleep
        self._lock = threading.Lock()

    # ----- paths ---------------------------------------------------------

    @property
    def log_path(self) -> Path:
        return self.home / "bridge.log"

    @property
    def child_path(self) -> Path:
        return self.home / "app-bridge.json"

    @property
    def env_path(self) -> Path:
        # bridge.bridge.env_file_path() as the bridge sees it (NSPIREAI_HOME = self.home).
        override = os.environ.get("NSPIREAI_ENV")
        return Path(override) if override else self.home / "env"

    @property
    def context_dir(self) -> Path:
        return self.home / "context"

    # ----- status ----------------------------------------------------------

    def control_status(self) -> dict:
        """Any control-endpoint failure means "not running"."""
        try:
            reply = self.control({"cmd": "status"}, timeout=5, home=self.home, tcp=True)
            return reply if isinstance(reply, dict) else {"ok": False}
        except (OSError, OverflowError, ValueError):
            return {"ok": False, "unreachable": True}

    def status(self) -> Status:
        reply = self.control_status()
        if reply.get("ok"):
            return Status("running", str(reply.get("page_state") or "none"),
                          str(reply.get("helper_state") or "running"),
                          int(reply.get("helper_restarts") or 0), True,
                          chatgpt_usage_limit_at=reply.get("chatgpt_usage_limit_at"))
        child = self.tracked_child()
        if child:
            waiting = self._waiting_since(child.get("marker", ""))
            return Status("waiting" if waiting else "starting")
        return Status("stopped")

    def student_running(self) -> bool:
        # Both editions, like common.ps1's Test-StudentRunning.
        return any(fnmatch.fnmatch(name.casefold(), STUDENT_PATTERN) for name in self.winapi.process_names())

    # ----- the launcher we started (kept across app restarts) ---------------

    def tracked_child(self) -> Optional[dict]:
        try:
            child = read_object(self.child_path, MAX_SETTINGS_BYTES)
            pid, created = child.get("pid"), child.get("created")
            if type(pid) is not int or pid <= 0 or type(created) is not int or created < 0:
                raise ValueError("invalid bridge process record")
        except FileNotFoundError:
            return None
        except BAD_FILE_ERRORS:
            warn_bad_file(log, self.child_path)
            return None
        if self.winapi.process_alive(pid, created):
            return child
        try:
            self.child_path.unlink()
        except OSError:
            pass
        return None

    def _remember_child(self, pid: int, marker: str) -> None:
        created = 0
        try:
            with self.winapi.ProcessHandle(pid) as handle:
                created = handle.creation_time()
        except OSError:
            pass
        self.child_path.write_text(json.dumps({"pid": pid, "created": created, "marker": marker}), encoding="utf-8")

    # ----- log -------------------------------------------------------------

    def log_lines(self, limit: int = 500, max_bytes: int = 512 * 1024) -> list[str]:
        try:
            with self.log_path.open("rb") as stream:
                stream.seek(0, 2)
                size = stream.tell()
                stream.seek(max(0, size - max_bytes))
                data = stream.read()
        except OSError:
            return []
        lines = data.decode("utf-8", errors="replace").splitlines()
        if size > max_bytes and lines:
            lines = lines[1:]  # the first line is probably cut
        return [line.lstrip("﻿") for line in lines[-limit:]]

    def _waiting_since(self, marker: str) -> bool:
        """The log shows the USB wait line after this launch's marker."""
        if not marker:
            return False
        lines = self.log_lines(limit=100, max_bytes=64 * 1024)
        try:
            index = len(lines) - 1 - lines[::-1].index(marker)
        except ValueError:
            return False
        return any(line.startswith(WAIT_LINE) for line in lines[index + 1:])

    # ----- start (start.ps1) -------------------------------------------------

    def start(self, progress: Callable[[str], None] = lambda text: None) -> StartResult:
        with self._lock:
            if self.control_status().get("ok"):
                return StartResult("already", "Bridge is already running.")
            if self.tracked_child():
                return StartResult("waiting", "The bridge is already starting.")
            if self.student_running():
                raise UserError("Close TI-Nspire Student Software first.")
            self.home.mkdir(parents=True, exist_ok=True)
            try:
                if self.log_path.stat().st_size > LOG_ROTATE_BYTES:
                    os.replace(self.log_path, self.log_path.with_name("bridge.log.old"))
            except FileNotFoundError:
                pass
            marker = f"=== bridge start {datetime.now():%Y-%m-%d %H:%M:%S} (app) ==="
            with self.log_path.open("a", encoding="utf-8", newline="\r\n") as stream:
                stream.write(marker + "\n")
            env = dict(os.environ, PYTHONUNBUFFERED="1", NSPIREAI_NO_TAKEOVER="1",
                       NSPIREAI_FORCE_TAKEOVER="0", NSPIREAI_HOME=str(self.home))
            with self.log_path.open("ab") as output:
                process = self.popen(runner_command("--bridge", "chatgpt"), cwd=str(ROOT), env=env,
                                     stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                                     close_fds=True, **hidden_console())
            self._remember_child(process.pid, marker)
            progress("starting")
            deadline = self.clock() + START_TIMEOUT
            while True:
                if self.control_status().get("ok"):
                    return StartResult("running", "Bridge running. Open nspire_ai on the calculator.")
                if process.poll() is not None:
                    tail = self.log_lines(limit=15)
                    raise UserError("The bridge stopped while starting. The last log lines say why:\n"
                                    + "\n".join(tail))
                if self._waiting_since(marker):
                    progress("waiting")
                    return StartResult("waiting", "Waiting for the calculator: plug it in (USB).")
                if self.clock() >= deadline:
                    return StartResult("starting", "The bridge is still starting. Check the log if this takes long.")
                self.sleep(1)

    # ----- stop (stop.ps1) ---------------------------------------------------

    def stop(self) -> str:
        with self._lock:
            if not self.control_status().get("ok"):
                child = self.tracked_child()
                if child:
                    return self._cancel_start(child)
                return "Bridge is not running."
            try:
                port = read_port(self.home)
            except (OSError, OverflowError, ValueError):
                raise UserError("Cannot identify the bridge process. Try Stop again.")
            pid = self.winapi.listening_pid(port)
            if not pid:
                raise UserError("Cannot identify the bridge process. Try Stop again.")
            # Hold the process before asking it to stop, so the pid cannot be reused.
            with self.winapi.ProcessHandle(pid) as process:
                try:
                    reply = self.control({"cmd": "stop"}, timeout=5, home=self.home, tcp=True)
                except (OSError, OverflowError, ValueError):
                    raise UserError("The bridge did not answer. Try Stop again.")
                if not reply.get("ok"):
                    raise UserError("The calculator page may still be open. Press Esc on the calculator "
                                    "to close NspireAI, then stop again.")
                if not process.wait(STOP_TIMEOUT):
                    raise UserError("The bridge is still shutting down. Check the status and the log; "
                                    "no process was killed.")
            try:
                self.child_path.unlink()
            except OSError:
                pass
            return "Bridge stopped."

    def _cancel_start(self, child: dict) -> str:
        """Ask our own runner, still in the USB wait, to give up (desktop/runner.py)."""
        pid = int(child["pid"])
        flag = self.home / f".cancel-start-{pid}"
        flag.write_text("cancel", encoding="ascii")
        try:
            with self.winapi.ProcessHandle(pid) as process:
                if process.wait(5):
                    return "Start cancelled."
        except OSError:
            # Only "it is gone" counts as cancelled; any other failure is reported.
            if not self.winapi.process_alive(pid, int(child.get("created") or 0) or None):
                return "Start cancelled."
            raise UserError("Could not check the bridge process. Look at the log, then try again.")
        finally:
            try:
                flag.unlink()
            except OSError:
                pass
        raise UserError("The bridge has got past the USB wait and is starting; stop it once it is running.")

    # ----- ChatGPT account -----------------------------------------------------

    def chat_status(self) -> ChatStatus:
        """Same fields as "chatgpt.py status" (read in-process; no tokens leave it)."""
        try:
            from bridge.chatgpt_auth import CredentialStore, DIRECT_SCOPE
            store = CredentialStore(self.home / "chatgpt")
            with store.locked():
                record = store.load()
            return ChatStatus(bool(record.get("refresh_token")), str(record.get("email") or ""),
                              DIRECT_SCOPE in record.get("scopes", []))
        except Exception as exc:  # never let a damaged token file break the window
            return ChatStatus(error=f"{type(exc).__name__}: {exc}")

    def models(self) -> list[tuple[str, str]]:
        from bridge.chatgpt_auth import ChatGPTAuth
        from bridge.chatgpt_backend import ChatGPTPlanBackend
        from bridge.chatgpt_auth import CredentialStore
        backend = ChatGPTPlanBackend(auth=ChatGPTAuth(store=CredentialStore(self.home / "chatgpt")))
        return [(m["display_name"], m["slug"]) for m in backend.list_models()]

    # ----- env file settings (read by the bridge when it starts) -----------------

    def env_values(self) -> dict[str, str]:
        from bridge.bridge import read_env_file
        return read_env_file(self.env_path)

    def set_env_value(self, key: str, value: Optional[str]) -> None:
        """Set or (None) remove KEY in the env file; other lines stay as they are."""
        if key not in ENV_KEYS:
            raise ValueError(key)
        if key == "NSPIREAI_EXTRA_PROMPT" and value is not None:
            if any(ord(char) < 32 and char not in "\n\r\t\v\f\x1c\x1d\x1e" for char in value):
                raise ValueError("extra instructions contain a control character")
            # One physical env line prevents instructions from becoming env keys.
            value = json.dumps(value.replace("\r\n", "\n").replace("\r", "\n"), ensure_ascii=True)
        elif value is not None and not re.fullmatch(r"[A-Za-z0-9._:-]+", value):
            raise ValueError(f"unexpected value for {key}: {value!r}")
        path = self.env_path
        try:
            data = read_bytes(path, MAX_ENV_BYTES).decode("utf-8")
            lines = [line.removesuffix("\r") for line in data.split("\n")]
            if lines and not lines[-1]:
                lines.pop()
        except FileNotFoundError:
            lines = []
        except BAD_FILE_ERRORS:
            warn_bad_file(log, path)
            raise UserError("Couldn't read the env file.") from None
        pattern = re.compile(r"^\s*(?:export\s+)?" + re.escape(key) + r"=")
        kept = [line for line in lines if not pattern.match(line)]
        if value is not None:
            kept.append(f"{key}={value}")
        encoded = "".join(line + "\n" for line in kept).encode("utf-8")
        if len(encoded) > MAX_ENV_BYTES:
            raise UserError("Extra instructions are too long")
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        except BaseException:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise

    # ----- bridge settings.json (menu 7 on the calculator writes the same key) ----

    def web_enabled(self) -> bool:
        return read_web_settings(self.home / "settings.json", log).get("web", True) is True

    def set_web(self, enabled: bool) -> None:
        """Only while the bridge is stopped: a running bridge keeps its own copy."""
        if self.control_status().get("ok") or self.tracked_child():
            raise UserError("Stop the bridge first, or use menu 7 on the calculator.")
        path = self.home / "settings.json"
        settings = read_web_settings(path, log)
        settings["web"] = bool(enabled)
        temporary = self.home / ".settings.json.tmp"
        try:
            self.home.mkdir(parents=True, exist_ok=True)
            temporary.write_text(json.dumps(settings, indent=1, sort_keys=True), encoding="utf-8")
            os.replace(temporary, path)
        except OSError as exc:
            raise UserError("Could not save the web setting") from exc

    # ----- app settings (the app's own file) ----------------------------------

    @property
    def app_settings_path(self) -> Path:
        return self.home / "app.json"

    def app_settings(self) -> dict:
        try:
            settings = read_object(self.app_settings_path, MAX_SETTINGS_BYTES)
            for key in APP_BOOLEAN_SETTINGS:
                if key in settings and type(settings[key]) is not bool:
                    warn_bad_file(log, self.app_settings_path)
                    settings.pop(key)
            return settings
        except FileNotFoundError:
            return {}
        except BAD_FILE_ERRORS:
            warn_bad_file(log, self.app_settings_path)
            return {}

    def set_app_setting(self, key: str, value) -> None:
        settings = self.app_settings()
        settings[key] = value
        self.home.mkdir(parents=True, exist_ok=True)
        temporary = self.app_settings_path.with_name("app.json.tmp")
        temporary.write_text(json.dumps(settings, indent=1, sort_keys=True), encoding="utf-8")
        os.replace(temporary, self.app_settings_path)

    # ----- context packs ---------------------------------------------------------------

    def context_packs(self) -> list[dict]:
        """Every context pack folder, with the bridge's own view of its text (ContextPacks)."""
        from bridge.contextpacks import ContextPacks
        from bridge.wordcomplete import CONTEXT_SUFFIXES
        packs = {pack.name: pack for pack in ContextPacks(self.home).list()}
        result = []
        if self.context_dir.is_dir():
            for folder in sorted((p for p in self.context_dir.iterdir() if p.is_dir() and not p.name.startswith(".")),
                                 key=lambda p: (p.name.casefold(), p.name)):
                pack = packs.get(folder.name)
                files = pack.files if pack else sorted(
                    p.relative_to(folder).as_posix() for p in folder.rglob("*")
                    if p.is_file() and p.suffix.lower() in CONTEXT_SUFFIXES)
                result.append(dict(name=folder.name, path=str(folder), files=list(files),
                                   tokens=pack.tokens if pack else 0, cut=bool(pack and pack.truncated)))
        return result

    @staticmethod
    def check_pack_name(name: str) -> str:
        name = name.strip()
        if not name:
            raise UserError("Type a name for the context pack.")
        if name.startswith(".") or name.endswith(".") or re.search(r'[<>:"/\\|?*\x00-\x1f]', name):
            raise UserError('A context pack name cannot contain < > : " / \\ | ? * or start or end with a dot.')
        if name.upper().split(".")[0] in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
                                          *(f"LPT{i}" for i in range(1, 10))}:
            raise UserError("Windows does not allow that name; choose another.")
        if len(name) > 60:
            raise UserError("Use a shorter name (60 characters at most).")
        return name

    def add_context_pack(self, name: str, files: list[str]) -> Path:
        name = self.check_pack_name(name)
        folder = self.context_dir / name
        if folder.exists():
            raise UserError(f"A context pack named {name} already exists. Add files to it instead.")
        folder.mkdir(parents=True)
        self.add_files(name, files)
        return folder

    def add_files(self, name: str, files: list[str]) -> int:
        from bridge.wordcomplete import CONTEXT_SUFFIXES
        folder = self.context_dir / self.check_pack_name(name)
        if not folder.is_dir():
            raise UserError(f"The context pack {name} no longer exists.")
        copied = 0
        for source in map(Path, files):
            if source.suffix.lower() not in CONTEXT_SUFFIXES or not source.is_file():
                continue
            target = folder / source.name
            number = 2
            while target.exists():
                target = folder / f"{source.stem} ({number}){source.suffix}"
                number += 1
            shutil.copy2(source, target)
            copied += 1
        return copied

    def remove_context_pack(self, name: str) -> None:
        folder = self.context_dir / self.check_pack_name(name)
        if folder.resolve().parent != self.context_dir.resolve() or not folder.is_dir():
            raise UserError(f"The context pack {name} no longer exists.")
        if not self.winapi.recycle(str(folder)):
            raise UserError(f"Could not move {name} to the Recycle Bin. Is a file in it open?")

    # ----- shortcuts (replace Setup's three script shortcuts) --------------------------

    def update_shortcuts(self, exe: Path, run=subprocess.run) -> bool:
        """Start menu + desktop shortcut to <exe>; remove Setup's NspireAI Start/Stop/Status
        desktop shortcuts (only those names, only when they point at an NspireAI .cmd).
        Runs once per exe location (a new version extracted elsewhere updates them)."""
        exe = Path(exe).resolve()
        if self.app_settings().get("shortcuts_for") == str(exe):
            return False
        script = (
            "$ErrorActionPreference='Stop'; $shell=New-Object -ComObject WScript.Shell;"
            "$desktop=[Environment]::GetFolderPath('Desktop'); $programs=[Environment]::GetFolderPath('Programs');"
            "foreach ($n in @('NspireAI Start','NspireAI Stop','NspireAI Status')) {"
            " $p=Join-Path $desktop ($n+'.lnk');"
            " if (Test-Path -LiteralPath $p) { $t=$shell.CreateShortcut($p).TargetPath;"
            "  if ($t -like '*NspireAI*.cmd') { Remove-Item -LiteralPath $p } } };"
            "foreach ($dir in @($programs,$desktop)) {"
            " $link=$shell.CreateShortcut((Join-Path $dir 'NspireAI.lnk'));"
            " $link.TargetPath=$env:NSPIREAI_LNK_TARGET; $link.WorkingDirectory=$env:NSPIREAI_LNK_DIR;"
            " $link.IconLocation=$env:NSPIREAI_LNK_TARGET+',0'; $link.Description='NspireAI: calculator chat bridge'; $link.Save() }"
        )
        run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script], check=True,
            capture_output=True, timeout=30, creationflags=CREATE_NO_WINDOW,
            env=dict(os.environ, NSPIREAI_LNK_TARGET=str(exe), NSPIREAI_LNK_DIR=str(exe.parent)))
        self.set_app_setting("shortcuts_for", str(exe))
        return True

    # ----- diagnostics -------------------------------------------------------------

    def diagnostics(self, version: dict) -> str:
        """For pasting into a chat: status, versions, last log lines. No tokens or env values."""
        status = self.control_status()
        chat = self.chat_status()
        lines = [
            "NspireAI diagnostics " + datetime.now().astimezone().isoformat(timespec="seconds"),
            "version: " + json.dumps(version),
            "bridge status: " + json.dumps(status),
            "chatgpt: " + json.dumps(dict(signed_in=chat.signed_in, plan_usage=chat.plan_usage, error=chat.error)),
            "env keys set: " + (", ".join(sorted(self.env_values())) or "none"),
            "log: " + str(self.log_path),
            "--- last 200 log lines ---",
            *self.log_lines(limit=200),
        ]
        from bridge.chatgpt_auth import redact_text
        text = "\n".join(lines)
        if chat.email:
            text = re.sub(re.escape(chat.email), "[email]", text, flags=re.I)
        home = str(Path.home())
        for path in {home, home.replace("\\", "/"), home.replace("/", "\\")}:
            text = re.sub(re.escape(path), lambda _: "%USERPROFILE%", text, flags=re.I)
            # JSON diagnostics can contain escaped Windows paths too.
            text = re.sub(re.escape(path.replace("\\", "\\\\")), lambda _: "%USERPROFILE%", text, flags=re.I)
        text = re.sub(r"(?i)(https?://[^\s\"'<>?#]+)\?[^\s\"'<>#]*", r"\1?[query]", text)
        return redact_text(text)


def is_problem(line: str) -> bool:
    return bool(PROBLEM.search(line))
