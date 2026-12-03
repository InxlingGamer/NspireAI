"""Cached context pack text sent with every question in a bound chat."""
from __future__ import annotations

import json
import logging
import math
import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from . import wordcomplete

log = logging.getLogger(__name__)
CACHE_VERSION = 2
MAX_CONTEXT_FILE_BYTES = 100_000_000
DEFAULT_MAX_CHARS = 240_000
CUT_NOTE = ("\n[The context pack material was cut here: the pack is larger than the "
            "NSPIREAI_PACK_MAX_CHARS limit.]")


@dataclass
class Pack:
    name: str
    path: Path
    files: list[str]
    chars: int
    truncated: bool

    @property
    def tokens(self) -> int:
        return math.ceil(self.chars / 3.3)


def context_instructions(name: str, text: str) -> str:
    """Describe the limits and conventions of the extracted material."""
    return (
        f"Reference material for this chat: {name}. Below is text extracted from files "
        "the user provided (notes, documents, slides, references). Figures and images "
        "are not included; only the text around them remains. Treat it as the main "
        "reference for this chat: use its definitions, notation, formulas, units and "
        "conventions, even where other references differ. When an answer relies on it, "
        "cite the file and page briefly, e.g. (notes p.12). If the material does not cover a "
        "question, answer from general knowledge and say that it is not from the "
        "provided material.\n\n"
        f"<context_material>\n{text}\n</context_material>"
    )


class ContextPacks:
    def __init__(self, home: Path, max_chars: Optional[int] = None):
        self.context_dir = Path(home) / "context"
        self.cache_path = Path(home) / "cache" / "context-text.json"
        if max_chars is None:
            try:
                max_chars = int(os.environ.get("NSPIREAI_PACK_MAX_CHARS", DEFAULT_MAX_CHARS))
            except ValueError:
                log.warning("invalid NSPIREAI_PACK_MAX_CHARS; using %d", DEFAULT_MAX_CHARS)
                max_chars = DEFAULT_MAX_CHARS
        if max_chars < 1:
            raise ValueError("pack max_chars must be positive")
        self.max_chars = max_chars
        self._lock = threading.RLock()
        self._files: Optional[dict] = None
        self._formatted: dict[tuple, tuple[str, bool]] = {}
        self._warned: set[tuple[str, int]] = set()
        self._skipped: set[tuple[str, str]] = set()

    def list(self) -> list[Pack]:
        """The direct context pack folders, with current text sizes."""
        with self._lock:
            return [pack for pack, _ in self._scan()]

    def text(self, name: str) -> Optional[str]:
        """Formatted text only for an exact, currently listed context pack name."""
        with self._lock:
            for pack, text in self._scan():
                if pack.name == name:
                    return text or None
            return None

    def refresh(self) -> None:
        """Warm every pack and pick up changed or removed files."""
        with self._lock:
            self._scan()

    def _read_cache(self) -> tuple[dict, bool]:
        try:
            raw = json.loads(self.cache_path.read_text(encoding="utf-8"))
            if (isinstance(raw, dict) and raw.get("version") == CACHE_VERSION
                    and isinstance(raw.get("files"), dict)):
                return raw["files"], False
        except FileNotFoundError:
            return {}, False
        except (OSError, ValueError):
            pass
        return {}, True

    def _scan(self) -> list[tuple[Pack, str]]:
        changed = False
        if self._files is None:
            self._files, changed = self._read_cache()
        seen: dict[str, dict] = {}
        formatted: dict[tuple, tuple[str, bool]] = {}
        result = []
        folders = sorted((p for p in self.context_dir.iterdir()
                          if p.is_dir() and not p.name.startswith(".")),
                         key=lambda p: (p.name.casefold(), p.name)) \
            if self.context_dir.is_dir() else []
        for folder in folders:
            paths = sorted((p for p in folder.rglob("*")
                            if p.is_file() and p.suffix.lower() in wordcomplete.CONTEXT_SUFFIXES),
                           key=lambda p: (p.relative_to(folder).as_posix().casefold(),
                                          p.relative_to(folder).as_posix()))
            if not paths:
                continue
            files = []
            signature = []
            for path in paths:
                relative = path.relative_to(folder).as_posix()
                key = f"{folder.name}/{relative}"
                try:
                    if not path.resolve().is_relative_to(folder.resolve()):
                        self._warn_skip(key, relative, "outside the pack folder")
                        continue
                    stat = path.stat()
                except OSError as exc:
                    log.warning("cannot read context pack file %s: %s", key, exc)
                    continue
                if stat.st_size > MAX_CONTEXT_FILE_BYTES:
                    self._warn_skip(key, relative, "larger than 100 MB")
                    continue
                entry = self._files.get(key)
                if not (isinstance(entry, dict) and entry.get("m") == stat.st_mtime_ns
                        and entry.get("s") == stat.st_size
                        and isinstance(entry.get("pages"), list)
                        and all(isinstance(p, str) for p in entry["pages"])):
                    try:
                        pages = wordcomplete.extract_pages(path)
                    except Exception as exc:  # one damaged file must not hide the context pack
                        log.warning("cannot read context pack file %s (%s)", relative, type(exc).__name__)
                        pages = []
                    entry = {"m": stat.st_mtime_ns, "s": stat.st_size, "pages": pages}
                    changed = True
                seen[key] = entry
                files.append(relative)
                signature.append((key, entry["m"], entry["s"]))
            if not files:
                continue
            stamp = tuple(signature)
            if stamp in self._formatted:
                text, truncated = self._formatted[stamp]
            else:
                text, truncated = self._format(folder.name, files, seen)
            formatted[stamp] = (text, truncated)
            result.append((Pack(folder.name, folder, files, len(text), truncated), text))
        if changed or set(seen) != set(self._files):
            try:
                wordcomplete._write_json(self.cache_path, {"version": CACHE_VERSION, "files": seen})
            except OSError as exc:
                log.warning("cannot save %s: %s", self.cache_path, exc)
        self._files = seen
        self._formatted = formatted
        return result

    def _warn_skip(self, key: str, relative: str, reason: str) -> None:
        if (key, reason) not in self._skipped:
            log.warning("skipping context pack file %s: %s", relative, reason)
            self._skipped.add((key, reason))

    def _format(self, name: str, files: list[str], entries: dict) -> tuple[str, bool]:
        sections = []
        for relative in files:
            pages = entries[f"{name}/{relative}"]["pages"]
            body = []
            for number, page in enumerate(pages, 1):
                page = wordcomplete.clean_text(page)
                page = "\n".join(line.rstrip() for line in page.splitlines()).strip("\n")
                if page:
                    if Path(relative).suffix.lower() == ".pdf":
                        body.append(f"[p. {number}]")
                    body.append(page)
            if body:
                header = Path(relative).with_suffix("").as_posix()
                sections.append(f"=== {header} ===\n" + "\n".join(body))
        text = re.sub(r"\n{3,}", "\n\n", "\n\n".join(sections))
        truncated = len(text) > self.max_chars
        if truncated:
            size = len(text)
            end = text.rfind("\n", 0, self.max_chars)
            text = text[:max(0, end)].rstrip() + CUT_NOTE
            if (name, size) not in self._warned:
                log.warning("context pack %s has %d characters; cut to limit %d", name, size, self.max_chars)
                self._warned.add((name, size))
        return text, truncated
