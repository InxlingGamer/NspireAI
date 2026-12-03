"""Persistent chat sessions for the bridge.

Conversation history lives on the host, never on the calculator::

    <home>/sessions/index.json    active session id and ordering
    <home>/sessions/<id>.json     one session; a new session takes the lowest free id

``<home>`` is ``$NSPIREAI_HOME`` and defaults to ``~/.config/nspireai``.  Every
write goes to a temporary file in the same directory and is moved into place
with ``os.replace``, so a crash never leaves a half-written session behind.
Unreadable files are skipped with a warning; loading never raises.
"""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import threading
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

log = logging.getLogger(__name__)

DEFAULT_TITLE = "New chat"
MAX_TITLE_CHARS = 24
MAX_SUMMARY_TITLE_CHARS = 120
MAX_SUMMARY_PACK_CHARS = 60
MAX_SUMMARY_TIMESTAMP_CHARS = 40
MAX_REQUEST_SESSION_BYTES = 32 * 1024 * 1024
OVERSIZE_TITLE = "(too large to open)"
ROLES = ("user", "assistant")
INDEX_VERSION = 1
SESSION_VERSION = 1


try:
    from .hostconfig import default_home
    from .localfiles import BAD_FILE_ERRORS, MAX_SESSION_BYTES, FileTooLarge, read_object, warn_bad_file
except ImportError:  # direct scripts supported by the existing tools
    from hostconfig import default_home
    from localfiles import BAD_FILE_ERRORS, MAX_SESSION_BYTES, FileTooLarge, read_object, warn_bad_file


def make_title(text: str, limit: int = MAX_TITLE_CHARS) -> str:
    """Whitespace-collapsed ``text`` cut to ``limit`` characters (a CJK character counts as one)."""
    collapsed = " ".join(str(text).split())
    return collapsed[:limit].rstrip() or DEFAULT_TITLE


@dataclass
class Session:
    id: int
    title: str = DEFAULT_TITLE
    created: str = ""
    updated: str = ""
    messages: list[dict] = field(default_factory=list)
    # False once the title was chosen by the user (create(title=...) or rename()).
    auto_title: bool = True
    pack: Optional[str] = None
    too_large: bool = False

    def to_json(self) -> dict:
        return {
            "version": SESSION_VERSION,
            "id": self.id,
            "title": self.title,
            "auto_title": self.auto_title,
            "created": self.created,
            "updated": self.updated,
            "messages": self.messages,
            "pack": self.pack,
        }

    @classmethod
    def from_json(cls, data: object, expected_id: Optional[int] = None) -> "Session":
        """Build a session from decoded JSON; raises ValueError when it is malformed."""
        if not isinstance(data, dict):
            raise ValueError("session is not a JSON object")
        session_id = data.get("id")
        if isinstance(session_id, bool) or not isinstance(session_id, int) or session_id < 1:
            raise ValueError("session id is missing or invalid")
        if expected_id is not None and session_id != expected_id:
            raise ValueError(f"session id {session_id} does not match its file name")
        raw_messages = data.get("messages", [])
        if not isinstance(raw_messages, list):
            raise ValueError("session messages are not a list")
        messages = []
        for raw in raw_messages:
            if not isinstance(raw, dict) or raw.get("role") not in ROLES or not isinstance(raw.get("content"), str):
                continue
            think = raw.get("think")
            cmd = raw.get("cmd")
            messages.append({
                "role": raw["role"],
                "content": raw["content"],
                "think": think if isinstance(think, str) else None,
                "cmd": cmd if isinstance(cmd, str) else None,
            })
        title = data.get("title")
        created = data.get("created")
        updated = data.get("updated")
        created = created if isinstance(created, str) else ""
        pack = data.get("pack")
        return cls(
            id=session_id,
            title=title if isinstance(title, str) and title else DEFAULT_TITLE,
            created=created,
            updated=updated if isinstance(updated, str) and updated else created,
            messages=messages,
            auto_title=data.get("auto_title", True) is True,
            pack=pack if isinstance(pack, str) and pack else None,
        )


@dataclass(frozen=True)
class SessionSummary:
    id: int
    title: str
    created: str
    updated: str
    message_count: int
    active: bool = False
    pack: Optional[str] = None


def context_messages(
    session: Session,
    max_chars: int = 24000,
    expand: Optional[Callable[[str, str], str]] = None,
) -> list[dict]:
    """The most recent messages that fit ``max_chars``, for a chat-completions API.

    The result holds ``{"role", "content"}`` entries and always starts with a
    user message.  ``expand(cmd, content)`` (for example ``CommandSet.expand``)
    turns a user message with an attached quick command into the text the
    model should see.  A final user message that alone exceeds ``max_chars``
    is cut to fit rather than dropped.
    """
    selected: list[dict] = []
    total = 0
    for message in reversed(session.messages):
        role = message.get("role")
        content = message.get("content")
        if role not in ROLES or not isinstance(content, str):
            continue
        cmd = message.get("cmd")
        if expand is not None and role == "user" and cmd:
            try:
                content = str(expand(cmd, content))
            except Exception as exc:  # a bad command must not lose the message
                log.warning("cannot expand command %r: %s", cmd, exc)
        if total + len(content) > max_chars:
            if not selected and role == "user" and max_chars > 0:
                selected.append({"role": role, "content": content[:max_chars]})
            break
        total += len(content)
        selected.append({"role": role, "content": content})
    selected.reverse()
    while selected and selected[0]["role"] != "user":
        selected.pop(0)
    return selected


class SessionStore:
    """Multi-session store with disk-backed transcripts and cached summaries."""

    def __init__(self, home: Optional[Path] = None):
        self.home = Path(home).expanduser() if home is not None else default_home()
        self.directory = self.home / "sessions"
        self.index_path = self.directory / "index.json"
        self._lock = threading.RLock()
        self._last_moment: Optional[datetime] = None
        self._summaries: dict[int, tuple[tuple[int, int, int], Optional[SessionSummary]]] = {}

    # -- public API --------------------------------------------------------

    def list(self) -> list[SessionSummary]:
        """Summaries of all sessions, most recently updated first."""
        with self._lock:
            index = self._load_index()
            return [
                replace(summary, active=summary.id == index["active"])
                for summary in self._load_summaries()
            ]

    def get(self, session_id: int) -> Session:
        """The session with this id; KeyError when it does not exist or is unreadable."""
        with self._lock:
            session = self._load_session(session_id)
            if session is None:
                raise KeyError(session_id)
            return session

    def too_large_for_request(self, session_id: int) -> bool:
        try:
            return self._session_path(session_id).stat().st_size > MAX_REQUEST_SESSION_BYTES
        except FileNotFoundError:
            return False

    def active(self) -> Session:
        """The active session; the first session is created when none exists."""
        with self._lock:
            index = self._load_index()
            active_id = index["active"]
            if active_id is not None:
                session = self._load_session(active_id)
                if session is not None:
                    return session
            summaries = self._load_summaries()
            for summary in summaries:
                session = self._load_session(summary.id)
                if session is not None:
                    self._save_index(index, summaries, active=session.id)
                    return session
            return self._create(index, None)

    def create(self, title: Optional[str] = None, pack: Optional[str] = None) -> Session:
        """Create a session and make it the active one."""
        with self._lock:
            return self._create(self._load_index(), title, pack)

    def select(self, session_id: int) -> Session:
        """Make an existing session the active one."""
        with self._lock:
            session = self.get(session_id)
            index = self._load_index()
            self._save_index(index, self._load_summaries(), active=session.id)
            return session

    def delete(self, session_id: int) -> Session:
        """Delete a session and return the session that is active afterwards.

        When the active session is deleted, the most recently updated remaining
        one takes over; when none remains, a fresh session is created.
        """
        with self._lock:
            path = self._session_path(session_id)
            if not path.exists():
                raise KeyError(session_id)
            self._check_read_size(path)
            index = self._load_index()
            path.unlink()
            remaining = self._load_summaries()
            active_id = index["active"]
            if active_id != session_id and any(summary.id == active_id for summary in remaining):
                session = self._load_session(active_id)
                if session is not None:
                    self._save_index(index, remaining, active=active_id)
                    return session
            for summary in remaining:
                if summary.id != active_id:
                    session = self._load_session(summary.id)
                    if session is not None:
                        self._save_index(index, remaining, active=session.id)
                        return session
            return self._create(index, None)

    def rename(self, session_id: int, title: str) -> Session:
        """Set a title chosen by the user; an empty title returns to automatic titles."""
        with self._lock:
            session = self.get(session_id)
            cleaned = " ".join(str(title).split())
            if cleaned:
                session.title = cleaned
                session.auto_title = False
            else:
                session.auto_title = True
                session.title = self._auto_title(session)
            return self._touch(session)

    def append(
        self,
        session_id: int,
        role: str,
        content: str,
        think: Optional[str] = None,
        cmd: Optional[str] = None,
    ) -> Session:
        """Append one message; the first user message names an untitled session."""
        if role not in ROLES:
            raise ValueError(f"role must be one of {ROLES}, not {role!r}")
        if not isinstance(content, str):
            raise ValueError("message content must be a string")
        with self._lock:
            session = self.get(session_id)
            session.messages.append({"role": role, "content": content, "think": think, "cmd": cmd})
            if session.auto_title:
                session.title = self._auto_title(session)
            return self._touch(session, allow_index_failure=True)

    def clear(self, session_id: int) -> Session:
        """Remove all messages of a session (an automatic title starts over)."""
        with self._lock:
            session = self.get(session_id)
            session.messages = []
            if session.auto_title:
                session.title = DEFAULT_TITLE
            return self._touch(session)

    context_messages = staticmethod(context_messages)

    # -- internals ---------------------------------------------------------

    @staticmethod
    def _auto_title(session: Session) -> str:
        for message in session.messages:
            if message.get("role") == "user" and str(message.get("content", "")).strip():
                return make_title(message["content"])
        return DEFAULT_TITLE

    def _now(self) -> str:
        """UTC ISO timestamp, strictly increasing within this store."""
        moment = datetime.now(timezone.utc)
        if self._last_moment is not None and moment <= self._last_moment:
            moment = self._last_moment + timedelta(microseconds=1)
        self._last_moment = moment
        return moment.isoformat(timespec="microseconds")

    def _session_path(self, session_id: int) -> Path:
        if isinstance(session_id, bool) or not isinstance(session_id, int) or session_id < 1:
            raise KeyError(session_id)
        return self.directory / f"{session_id}.json"

    def _free_id(self) -> int:
        """The lowest id with no file: the numbers on the calculator stay small
        after chats are deleted (delete them all and the next one is 1)."""
        used = set(self._session_ids())
        candidate = 1
        while candidate in used:
            candidate += 1
        return candidate

    def _session_ids(self) -> list[int]:
        try:
            names = [entry.name for entry in self.directory.iterdir()]
        except OSError:
            return []
        ids = []
        for name in names:
            match = re.fullmatch(r"([1-9][0-9]*)\.json", name)
            if match:
                ids.append(int(match.group(1)))
        return sorted(ids)

    def _load_session(self, session_id: int) -> Optional[Session]:
        try:
            path = self._session_path(session_id)
            stat = path.stat()
        except (KeyError, FileNotFoundError):
            return None
        except OSError:
            warn_bad_file(log, path)
            return None
        return self._read_session(session_id, path, stat)

    def _read_session(self, session_id: int, path: Path, stat: os.stat_result) -> Optional[Session]:
        if stat.st_size > MAX_SESSION_BYTES:
            return Session(id=session_id, title=OVERSIZE_TITLE, too_large=True)
        session = None
        try:
            data = read_object(path, MAX_SESSION_BYTES)
            session = Session.from_json(data, expected_id=session_id)
            if len(session.messages) != len(data.get("messages", [])):
                warn_bad_file(log, path)
        except FileNotFoundError:
            self._summaries.pop(session_id, None)
            return None
        except FileTooLarge:
            self._summaries.pop(session_id, None)
            return Session(id=session_id, title=OVERSIZE_TITLE, too_large=True)
        except OSError:
            self._summaries.pop(session_id, None)
            warn_bad_file(log, path)
            return None
        except BAD_FILE_ERRORS:
            warn_bad_file(log, path)
        self._remember_summary(session_id, session, stat)
        return session

    @staticmethod
    def _signature(stat: os.stat_result) -> tuple[int, int, int]:
        return stat.st_mtime_ns, stat.st_size, stat.st_ino

    def _remember_summary(self, session_id: int, session: Optional[Session],
                          stat: os.stat_result) -> None:
        summary = None if session is None else SessionSummary(
            id=session.id, title=session.title[:MAX_SUMMARY_TITLE_CHARS],
            created=session.created[:MAX_SUMMARY_TIMESTAMP_CHARS],
            updated=session.updated[:MAX_SUMMARY_TIMESTAMP_CHARS],
            message_count=len(session.messages),
            pack=session.pack[:MAX_SUMMARY_PACK_CHARS] if isinstance(session.pack, str) and session.pack else None)
        self._summaries[session_id] = (self._signature(stat), summary)

    @staticmethod
    def _check_read_size(path: Path) -> None:
        if path.stat().st_size > MAX_SESSION_BYTES:
            raise FileTooLarge("chat is too large to open")

    def _load_summaries(self) -> list[SessionSummary]:
        """Refresh changed files one at a time and retain metadata only."""
        found: list[SessionSummary] = []
        ids = set(self._session_ids())
        for session_id in self._summaries.keys() - ids:
            del self._summaries[session_id]
        for session_id in ids:
            path = self._session_path(session_id)
            try:
                stat = path.stat()
            except FileNotFoundError:
                continue
            except OSError:
                warn_bad_file(log, path)
                continue
            cached = self._summaries.get(session_id)
            if stat.st_size > MAX_SESSION_BYTES:
                summary = SessionSummary(session_id, OVERSIZE_TITLE, "", "", 0)
            elif cached is not None and cached[0] == self._signature(stat):
                summary = cached[1]
            else:
                self._read_session(session_id, path, stat)
                summary = self._summaries.get(session_id, (None, None))[1]
            if summary is not None:
                found.append(summary)
        found.sort(key=lambda summary: (summary.updated, summary.id), reverse=True)
        return found

    def _load_index(self) -> dict:
        index = {"active": None, "next_id": 1, "order": []}
        try:
            data = read_object(self.index_path, MAX_SESSION_BYTES)
            active = data.get("active")
            if isinstance(active, int) and not isinstance(active, bool) and active >= 1:
                index["active"] = active
            next_id = data.get("next_id")
            if isinstance(next_id, int) and not isinstance(next_id, bool) and next_id >= 1:
                index["next_id"] = next_id
        except FileNotFoundError:
            pass
        except BAD_FILE_ERRORS:
            warn_bad_file(log, self.index_path)
        # Never hand out an id that is still on disk, even if the index was lost.
        ids = self._session_ids()
        if ids:
            index["next_id"] = max(index["next_id"], ids[-1] + 1)
        return index

    def _save_index(self, index: dict, summaries: list[SessionSummary], active: Optional[int]) -> None:
        index["active"] = active
        index["order"] = [summary.id for summary in summaries]
        self._write_json(self.index_path, {
            "version": INDEX_VERSION,
            "active": index["active"],
            "next_id": index["next_id"],
            "order": index["order"],
        })

    def _create(self, index: dict, title: Optional[str], pack: Optional[str] = None) -> Session:
        session_id = self._free_id()
        index["next_id"] = max(index["next_id"], session_id + 1)  # kept for older readers
        stamp = self._now()
        cleaned = " ".join(str(title).split()) if title is not None else ""
        session = Session(
            id=session_id,
            title=cleaned or DEFAULT_TITLE,
            created=stamp,
            updated=stamp,
            messages=[],
            auto_title=not cleaned,
            pack=pack,
        )
        self._write_session(session)
        self._save_index(index, self._load_summaries(), active=session_id)
        return session

    def _touch(self, session: Session, *, allow_index_failure: bool = False) -> Session:
        path = self._session_path(session.id)
        self._check_read_size(path)
        if session.too_large:
            raise FileTooLarge("chat is too large to open")
        session.updated = self._now()
        self._write_session(session)
        index = self._load_index()
        try:
            self._save_index(index, self._load_summaries(), active=index["active"])
        except OSError as exc:
            if not allow_index_failure:
                raise
            # The next index write rebuilds the order from disk.
            log.warning("could not update chat index after saving chat %s (%s)", session.id, type(exc).__name__)
        return session

    def _write_session(self, session: Session) -> None:
        stat = self._write_json(self._session_path(session.id), session.to_json())
        self._remember_summary(session.id, session, stat)

    def _write_json(self, path: Path, data: dict) -> os.stat_result:
        """Atomic write: temporary file in the same directory, then os.replace."""
        path.parent.mkdir(parents=True, exist_ok=True)
        handle, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
        try:
            with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
                json.dump(data, stream, ensure_ascii=False, indent=1)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            stat = os.stat(temporary)
            os.replace(temporary, path)
            return stat
        except BaseException:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise
