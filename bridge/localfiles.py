"""Bounded reads of local runtime configuration and caches."""
from __future__ import annotations

import json
import threading

MAX_ENV_BYTES = 64 * 1024
MAX_SETTINGS_BYTES = 64 * 1024
MAX_SESSION_BYTES = 64 * 1024 * 1024
MAX_CACHE_BYTES = 50 * 1024 * 1024
BAD_FILE_ERRORS = (OSError, ValueError, TypeError, RecursionError)
_warned = set()
_warn_lock = threading.Lock()


class FileTooLarge(ValueError):
    pass


def read_bytes(path, limit):
    with path.open("rb") as handle:
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise FileTooLarge("file exceeds byte limit")
    return data


def read_object(path, limit):
    value = json.loads(read_bytes(path, limit).decode("utf-8"))
    if not isinstance(value, dict):
        raise ValueError("expected a JSON object")
    return value


def warn_bad_file(log, path):
    with _warn_lock:
        if path in _warned:
            return
        _warned.add(path)
    log.warning("ignoring unreadable or malformed local file %s", path)


def read_web_settings(path, log):
    try:
        settings = read_object(path, MAX_SETTINGS_BYTES)
        if "web" in settings and type(settings["web"]) is not bool:
            warn_bad_file(log, path)
        return settings
    except FileNotFoundError:
        return {}
    except BAD_FILE_ERRORS:
        warn_bad_file(log, path)
        return {"web": False}
