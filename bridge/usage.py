"""ChatGPT plan usage windows, as the inference service reports them.

OpenAI documents no usage endpoint for Sign in with ChatGPT. The service behind
/v1/responses does report the plan's usage windows on each answer, the same way
it does for Codex: response headers ``x-codex-primary-used-percent``,
``-window-minutes`` and ``-reset-at`` (and ``secondary``), and a
``codex.rate_limits`` stream event. These are undocumented, so everything here
is optional: anything missing or malformed is ignored, and the calculator then
shows only what NspireAI saw itself (when the limit was hit) plus the link to
ChatGPT's usage page.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Mapping, Optional

HEADER_PREFIX = "x-codex-"
SLOTS = ("primary", "secondary")
RATE_LIMITS_EVENT = "codex.rate_limits"
MANAGE_USAGE_URL = "chatgpt.com/settings/usage"
MAX_HEADER_CHARS = 32
MAX_WINDOW_MINUTES = 60 * 24 * 366
# Reset times further from now than this are treated as malformed.
MAX_RESET_DISTANCE_SECONDS = 400 * 24 * 3600
MAX_USAGE_FILE_BYTES = 4096
ACCOUNT_KEY_CHARS = 16
FIVE_HOURS = 300
ONE_WEEK = 7 * 24 * 60


@dataclass(frozen=True)
class UsageWindow:
    used_percent: float
    window_minutes: Optional[int]
    resets_at: Optional[float]
    slot: str = "primary"


@dataclass(frozen=True)
class UsageSnapshot:
    windows: tuple[UsageWindow, ...]
    observed_at: float


class UsageUnavailable(Exception):
    """A short reason the Usage screen can show as is."""


def _number(value, *, integer=False):
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        if len(value) > MAX_HEADER_CHARS:
            return None
        # A repeated header arrives joined as "25, 25": keep it only if all agree.
        parts = {part.strip() for part in value.split(",")}
        if len(parts) != 1:
            return None
        value = parts.pop()
    if not isinstance(value, (str, int, float)):
        return None
    try:
        value = float(value)    # huge JSON integers raise OverflowError here
    except (ValueError, OverflowError):
        return None
    if not math.isfinite(value):
        return None
    if integer:
        return int(value) if value.is_integer() else None
    return value


def _fields(used, minutes, resets, now: float) -> dict:
    """The valid parts of one window's report; anything malformed is left out."""
    fields = {}
    used = _number(used)
    if used is not None and 0 <= used <= 1000:
        fields["used_percent"] = min(used, 100.0)
    minutes = _number(minutes, integer=True)
    if minutes is not None and 0 < minutes <= MAX_WINDOW_MINUTES:
        fields["window_minutes"] = minutes
    resets = _number(resets)
    if resets is not None and resets > 1e11:  # milliseconds
        resets /= 1000
    if resets is not None and abs(resets - now) <= MAX_RESET_DISTANCE_SECONDS:
        fields["resets_at"] = resets
    return fields


def _snapshot(parts: Mapping[str, dict], now: float) -> Optional[UsageSnapshot]:
    """Windows that have a percentage; the other fields are optional."""
    windows = tuple(UsageWindow(parts[slot]["used_percent"], parts[slot].get("window_minutes"),
                                parts[slot].get("resets_at"), slot)
                    for slot in SLOTS if "used_percent" in parts.get(slot, {}))
    return UsageSnapshot(windows, now) if windows else None


def _header_parts(headers, now: float) -> dict:
    try:  # httpx headers and plain dicts alike; names are case-insensitive
        found = {str(name).lower(): value for name, value in headers.items()
                 if str(name).lower().startswith(HEADER_PREFIX)}
    except (AttributeError, TypeError, ValueError):
        return {}
    parts = {}
    for slot in SLOTS:
        base = f"{HEADER_PREFIX}{slot}-"
        fields = _fields(found.get(base + "used-percent"), found.get(base + "window-minutes"),
                         found.get(base + "reset-at"), now)
        if fields:
            parts[slot] = fields
    return parts


def _event_parts(event, now: float) -> dict:
    limits = event.get("rate_limits") if isinstance(event, Mapping) else None
    if not isinstance(limits, Mapping):
        return {}
    parts = {}
    for slot in SLOTS:
        item = limits.get(slot)
        if not isinstance(item, Mapping):
            continue
        fields = _fields(item.get("used_percent"), item.get("window_minutes"),
                         item.get("reset_at", item.get("resets_at")), now)
        if "resets_at" not in fields:   # missing or unusable: try the countdown
            after = _number(item.get("reset_after_seconds"))
            if after is not None and 0 <= after <= MAX_RESET_DISTANCE_SECONDS:
                fields["resets_at"] = now + after
        if fields:
            parts[slot] = fields
    return parts


def from_headers(headers: Mapping[str, str], now: float) -> Optional[UsageSnapshot]:
    """Windows from ``x-codex-{primary,secondary}-*`` response headers."""
    return _snapshot(_header_parts(headers, now), now)


def from_event(event: Mapping, now: float) -> Optional[UsageSnapshot]:
    """Windows from a ``codex.rate_limits`` stream event."""
    return _snapshot(_event_parts(event, now), now)


class UsageTracker:
    """The latest usage report and when NspireAI last hit the limit.

    Kept in ``<home>/cache/usage.json`` so the calculator can show it after
    the bridge restarts. Only percentages and times are stored. The state lock
    is never held during file I/O: the page host reads the state under its own
    lock."""

    SAVE_ATTEMPTS = 3   # os.replace can briefly fail while another process reads the file

    def __init__(self, path: Optional[Path] = None, clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep):
        self.path = path
        self.clock, self.sleep = clock, sleep
        self._lock = threading.Lock()
        self._save_lock = threading.Lock()
        self._snapshot: Optional[UsageSnapshot] = None
        self._limit_at: Optional[float] = None
        self._account: Optional[str] = None
        self._response: object = None
        self._pending: dict = {}
        self._load()

    def _load(self) -> None:
        if self.path is None:
            return
        try:
            with self.path.open("rb") as stream:
                raw = stream.read(MAX_USAGE_FILE_BYTES + 1)
            if len(raw) > MAX_USAGE_FILE_BYTES:
                return
            data = json.loads(raw)
        except (OSError, ValueError, RecursionError):
            return
        if not isinstance(data, dict):
            return
        account = data.get("account")
        if not isinstance(account, str) or len(account) != ACCOUNT_KEY_CHARS:
            return
        self._account = account
        now = self.clock()
        observed = _number(data.get("observed_at"))
        windows = data.get("windows")
        if observed is not None and abs(observed - now) <= MAX_RESET_DISTANCE_SECONDS \
                and isinstance(windows, list):
            parts = {slot: _fields(item.get("used_percent"), item.get("window_minutes"),
                                   item.get("resets_at"), now)
                     for slot, item in zip(SLOTS, windows) if isinstance(item, dict)}
            snapshot = _snapshot(parts, observed)
            if snapshot is not None:
                self._snapshot = snapshot
        limit_at = _number(data.get("limit_at"))
        if limit_at is not None and abs(limit_at - now) <= MAX_RESET_DISTANCE_SECONDS:
            self._limit_at = limit_at

    def _data(self) -> dict:
        data = {"account": self._account, "limit_at": self._limit_at}
        if self._snapshot is not None:
            by_slot = {w.slot: w for w in self._snapshot.windows}
            data.update(observed_at=self._snapshot.observed_at,
                        windows=[None if slot not in by_slot else
                                 {"used_percent": by_slot[slot].used_percent,
                                  "window_minutes": by_slot[slot].window_minutes,
                                  "resets_at": by_slot[slot].resets_at} for slot in SLOTS])
        return data

    def _save(self) -> None:
        """Write the current state. Saves are serialised and each one writes the
        state as it is when it starts, so an older state never lands last."""
        if self.path is None:
            return
        with self._save_lock:
            with self._lock:
                data = self._data()
            temporary = self.path.with_name(f"{self.path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                temporary.write_text(json.dumps(data), encoding="utf-8")
                for attempt in range(self.SAVE_ATTEMPTS):
                    try:
                        os.replace(temporary, self.path)
                        return
                    except PermissionError:
                        if attempt + 1 < self.SAVE_ATTEMPTS:
                            self.sleep(0.05)
            except OSError:
                pass
            try:
                temporary.unlink()
            except OSError:
                pass

    @staticmethod
    def account_key(client_id: str, subject: str) -> str:
        """A short one-way key, so the file never holds the account's IDs."""
        digest = hashlib.sha256(json.dumps([client_id, subject]).encode("utf-8")).hexdigest()
        return digest[:ACCOUNT_KEY_CHARS]

    def _switch(self, key: str) -> bool:
        """Forget another account's reports; caller holds the state lock."""
        if key == self._account:
            return False
        self._account, self._snapshot, self._limit_at = key, None, None
        self._response, self._pending = None, {}
        return True

    def set_account(self, key: str) -> None:
        with self._lock:
            changed = self._switch(key)
        if changed:
            self._save()

    # Each report names the account whose request produced it, so an answer
    # that finishes after a sign-in change never lands on the new account.
    # ``response`` identifies one answer's response: the fields its headers and
    # stream events report are merged per window, so a partial event keeps the rest.
    def note_headers(self, headers, account: str, response: object = None) -> None:
        now = self.clock()
        self._update(_header_parts(headers, now), account, response, now)

    def note_event(self, event, account: str, response: object = None) -> None:
        now = self.clock()
        self._update(_event_parts(event, now), account, response, now)

    def _update(self, parts: dict, account: str, response: object, now: float) -> None:
        if not parts:
            return
        with self._lock:
            if self._account is None or account != self._account:
                return
            if response is None or response is not self._response:
                self._response, self._pending = response, {}
            for slot, fields in parts.items():
                self._pending.setdefault(slot, {}).update(fields)
            snapshot = _snapshot(self._pending, now)
            if snapshot is None:
                return
            self._snapshot = snapshot
        self._save()

    def note_limit(self, account: str) -> None:
        with self._lock:
            if self._account is None or account != self._account:
                return
            self._limit_at = self.clock()
        self._save()

    def state(self) -> tuple[Optional[UsageSnapshot], Optional[float]]:
        with self._lock:
            return self._snapshot, self._limit_at

    def state_for(self, key: str) -> tuple[Optional[UsageSnapshot], Optional[float]]:
        """The state for this account, switching to it first in the same step so a
        concurrent answer can't swap the account in between. Writes nothing: the
        file is rewritten with the next report, and a restart hides another
        account's saved numbers the same way."""
        with self._lock:
            self._switch(key)
            return self._snapshot, self._limit_at


# ----- text for the calculator ---------------------------------------------

def window_name(minutes: Optional[int]) -> str:
    if minutes == FIVE_HOURS:
        return "5-hour limit"
    if minutes == ONE_WEEK:
        return "Weekly limit"
    if minutes is None:
        return "Usage limit"
    if minutes % (24 * 60) == 0:
        return f"{minutes // (24 * 60)}-day limit"
    if minutes % 60 == 0:
        return f"{minutes // 60}-hour limit"
    return f"{minutes}-minute limit"


def clock_time(moment: datetime) -> str:
    return f"{moment.hour % 12 or 12}:{moment.minute:02d} {'am' if moment.hour < 12 else 'pm'}"


def when(timestamp: float, now: float, tz=None) -> str:
    """'10:26 pm', 'tomorrow 9:05 am', 'Thu 12:26 pm' or 'Dec 10, 12:26 pm'."""
    moment = datetime.fromtimestamp(timestamp, tz).astimezone(tz)
    today = datetime.fromtimestamp(now, tz).astimezone(tz).date()
    days = (moment.date() - today).days
    if days == 0:
        return clock_time(moment)
    if days == 1:
        return "tomorrow " + clock_time(moment)
    if days == -1:
        return "yesterday " + clock_time(moment)
    if 1 < days < 7:
        return f"{moment:%a} " + clock_time(moment)
    return f"{moment:%b} {moment.day}, " + clock_time(moment)


def until(timestamp: float, now: float) -> str:
    left = max(0, int(timestamp - now))
    if left < 3600:
        return f"in {max(1, left // 60)} min"
    if left < 24 * 3600:
        hours, minutes = divmod(left // 60, 60)
        return f"in {hours} h {minutes} min" if minutes else f"in {hours} h"
    days, hours = divmod(left // 3600, 24)
    return f"in {days} d {hours} h" if hours else f"in {days} d"


def usage_lines(snapshot: Optional[UsageSnapshot], limit_at: Optional[float], now: float,
                tz=None) -> list[str]:
    """Markdown lines for the calculator's Usage screen."""
    lines = ["**ChatGPT plan usage**", ""]
    if snapshot is None:
        lines.append("No usage report yet. ChatGPT may send one with its next answer.")
    else:
        for window in sorted(snapshot.windows, key=lambda w: w.window_minutes or 0):
            name = window_name(window.window_minutes)
            if window.resets_at is not None and window.resets_at <= now:
                lines.append(f"{name}: reset at {when(window.resets_at, now, tz)}")
                lines.append("(new numbers with ChatGPT's next report)")
                continue
            left = 100 - window.used_percent
            lines.append(f"{name}: **{left:.0f}% left** ({window.used_percent:.0f}% used)")
            if window.resets_at is not None:
                lines.append(f"resets {when(window.resets_at, now, tz)} ({until(window.resets_at, now)})")
        lines.append(f"Updated {when(snapshot.observed_at, now, tz)}")
    if limit_at is not None and (snapshot is None or limit_at >= snapshot.observed_at
                                 or now - limit_at < 24 * 3600):
        lines.append(f"Last limit hit: {when(limit_at, now, tz)}")
    lines.append(f"Manage usage: {MANAGE_USAGE_URL}")
    return lines

