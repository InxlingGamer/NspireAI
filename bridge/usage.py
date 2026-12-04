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


def _window(used, minutes, resets, now: float, slot: str) -> Optional[UsageWindow]:
    used = _number(used)
    if used is None or not 0 <= used <= 1000:
        return None
    minutes = _number(minutes, integer=True)
    if minutes is not None and not 0 < minutes <= MAX_WINDOW_MINUTES:
        minutes = None
    resets = _number(resets)
    if resets is not None and resets > 1e11:  # milliseconds
        resets /= 1000
    if resets is not None and abs(resets - now) > MAX_RESET_DISTANCE_SECONDS:
        resets = None
    return UsageWindow(min(used, 100.0), minutes, resets, slot)


def from_headers(headers: Mapping[str, str], now: float) -> Optional[UsageSnapshot]:
    """Windows from ``x-codex-{primary,secondary}-*`` response headers."""
    try:  # httpx headers and plain dicts alike; names are case-insensitive
        found = {str(name).lower(): value for name, value in headers.items()
                 if str(name).lower().startswith(HEADER_PREFIX)}
    except (AttributeError, TypeError, ValueError):
        return None
    get = found.get
    windows = []
    for slot in SLOTS:
        base = f"{HEADER_PREFIX}{slot}-"
        window = _window(get(base + "used-percent"), get(base + "window-minutes"),
                         get(base + "reset-at"), now, slot)
        if window is not None:
            windows.append(window)
    return UsageSnapshot(tuple(windows), now) if windows else None


def from_event(event: Mapping, now: float) -> Optional[UsageSnapshot]:
    """Windows from a ``codex.rate_limits`` stream event."""
    limits = event.get("rate_limits") if isinstance(event, Mapping) else None
    if not isinstance(limits, Mapping):
        return None
    windows = []
    for slot in SLOTS:
        item = limits.get(slot)
        if isinstance(item, Mapping):
            resets = item.get("reset_at", item.get("resets_at"))
            if resets is None and item.get("reset_after_seconds") is not None:
                after = _number(item.get("reset_after_seconds"))
                resets = None if after is None else now + after
            window = _window(item.get("used_percent"), item.get("window_minutes"), resets, now, slot)
            if window is not None:
                windows.append(window)
    return UsageSnapshot(tuple(windows), now) if windows else None


class UsageTracker:
    """The latest usage report and when NspireAI last hit the limit.

    Kept in ``<home>/cache/usage.json`` so the calculator can show it after
    the bridge restarts. Only percentages and times are stored."""

    def __init__(self, path: Optional[Path] = None, clock: Callable[[], float] = time.time):
        self.path = path
        self.clock = clock
        self._lock = threading.Lock()
        self._snapshot: Optional[UsageSnapshot] = None
        self._limit_at: Optional[float] = None
        self._account: Optional[str] = None
        self._response: object = None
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
            parsed = [w for w in (_window(item.get("used_percent"), item.get("window_minutes"),
                                          item.get("resets_at"), now, slot)
                                  for slot, item in zip(SLOTS, windows) if isinstance(item, dict)) if w]
            if parsed:
                self._snapshot = UsageSnapshot(tuple(parsed), observed)
        limit_at = _number(data.get("limit_at"))
        if limit_at is not None and abs(limit_at - now) <= MAX_RESET_DISTANCE_SECONDS:
            self._limit_at = limit_at

    def _save(self) -> None:
        if self.path is None:
            return
        data = {"account": self._account, "limit_at": self._limit_at}
        if self._snapshot is not None:
            by_slot = {w.slot: w for w in self._snapshot.windows}
            data.update(observed_at=self._snapshot.observed_at,
                        windows=[None if slot not in by_slot else
                                 {"used_percent": by_slot[slot].used_percent,
                                  "window_minutes": by_slot[slot].window_minutes,
                                  "resets_at": by_slot[slot].resets_at} for slot in SLOTS])
        temporary = self.path.with_name(f"{self.path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_text(json.dumps(data), encoding="utf-8")
            os.replace(temporary, self.path)
        except OSError:
            try:
                temporary.unlink()
            except OSError:
                pass

    @staticmethod
    def account_key(client_id: str, subject: str) -> str:
        """A short one-way key, so the file never holds the account's IDs."""
        digest = hashlib.sha256(json.dumps([client_id, subject]).encode("utf-8")).hexdigest()
        return digest[:ACCOUNT_KEY_CHARS]

    def set_account(self, key: str) -> None:
        """Forget reports from another ChatGPT account."""
        with self._lock:
            if key != self._account:
                self._account, self._snapshot, self._limit_at, self._response = key, None, None, None
                self._save()

    # Each report names the account whose request produced it, so an answer
    # that finishes after a sign-in change never lands on the new account.
    # ``response`` identifies one answer's response: its headers and stream
    # events are merged field by field, so a partial event keeps the rest.
    def note_headers(self, headers, account: str, response: object = None) -> None:
        self._update(from_headers(headers, self.clock()), account, response)

    def note_event(self, event, account: str, response: object = None) -> None:
        self._update(from_event(event, self.clock()), account, response)

    def _update(self, snapshot: Optional[UsageSnapshot], account: str, response: object) -> None:
        if snapshot is None:
            return
        with self._lock:
            if self._account is None or account != self._account:
                return
            if response is not None and response is self._response and self._snapshot is not None:
                merged = {w.slot: w for w in self._snapshot.windows}
                for new in snapshot.windows:
                    old = merged.get(new.slot)
                    merged[new.slot] = new if old is None else UsageWindow(
                        new.used_percent,
                        old.window_minutes if new.window_minutes is None else new.window_minutes,
                        old.resets_at if new.resets_at is None else new.resets_at, new.slot)
                snapshot = UsageSnapshot(tuple(merged[s] for s in SLOTS if s in merged), snapshot.observed_at)
            self._snapshot, self._response = snapshot, response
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
        """The state for this account, switching to it first (one step, so a
        concurrent answer can't swap the account in between)."""
        with self._lock:
            if key != self._account:
                self._account, self._snapshot, self._limit_at, self._response = key, None, None, None
                self._save()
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
        lines.append("No usage report yet. ChatGPT sends one with its answers.")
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
        lines.append(f"Limit reached at {when(limit_at, now, tz)}")
    lines.append(f"Manage usage: {MANAGE_USAGE_URL}")
    return lines

