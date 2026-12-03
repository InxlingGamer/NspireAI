"""Cached context pack text sent with every question in a bound chat."""
from __future__ import annotations

import logging
import math
import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from . import wordcomplete
from .localfiles import BAD_FILE_ERRORS, MAX_CACHE_BYTES, read_object, warn_bad_file
from .wordcomplete import MAX_CONTEXT_FILE_BYTES, json_size

log = logging.getLogger(__name__)
CACHE_VERSION = 5
DEFAULT_MAX_CHARS = 240_000
EXTRACTION_MULTIPLIER = 2
CONTEXT_CACHE_BUDGET_BYTES = MAX_CACHE_BYTES - 1024
CUT_NOTE = ("\n[The context pack material was cut here: the pack is larger than the "
            "NSPIREAI_PACK_MAX_CHARS limit.]")


def _fit_pages(pages: list[str], chars: int, space: int) -> tuple[list[str], bool]:
    """Keep a page prefix within the character and serialized byte limits."""
    kept = []
    for page in pages:
        prefix = page[:chars]
        available = space - bool(kept)  # Comma after the previous page.
        size = json_size(prefix)
        if size > available:
            low, high = 0, min(len(prefix), available)
            while low < high:
                mid = (low + high + 1) // 2
                if json_size(prefix[:mid]) <= available:
                    low = mid
                else:
                    high = mid - 1
            if low:
                kept.append(prefix[:low])
            return kept, True
        if prefix or not page:
            kept.append(prefix)
        if len(prefix) < len(page):
            return kept, True
        space = available - size
        chars -= len(prefix)
    return kept, False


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
        self._warned: set[tuple[str, int]] = set()
        self._skipped: set[tuple[str, str]] = set()

    def list(self) -> list[Pack]:
        """The direct context pack folders, with estimated text sizes."""
        with self._lock:
            return [pack for pack, _ in self._scan()]

    def text(self, name: str) -> Optional[str]:
        """Formatted text only for an exact, currently listed context pack name."""
        with self._lock:
            for pack, cut in self._scan():
                if pack.name == name:
                    return self._format(pack.name, pack.files, self._files, cut) or None
            return None

    def refresh(self) -> None:
        """Warm every pack and pick up changed or removed files."""
        with self._lock:
            self._scan()

    def _read_cache(self) -> tuple[dict, bool]:
        try:
            raw = read_object(self.cache_path, MAX_CACHE_BYTES)
            files = raw.get("files")
            if not isinstance(files, dict):
                raise ValueError("invalid context file cache")
            if raw.get("version") == CACHE_VERSION:
                return files, False
        except FileNotFoundError:
            return {}, False
        except BAD_FILE_ERRORS:
            warn_bad_file(log, self.cache_path)
        return {}, True

    def _scan(self) -> list[tuple[Pack, bool]]:
        changed = False
        if self._files is None:
            self._files, changed = self._read_cache()
        seen: dict[str, dict] = {}
        cache_remaining = min(CONTEXT_CACHE_BUDGET_BYTES, MAX_CACHE_BYTES)
        cache_remaining -= json_size({"version": CACHE_VERSION, "files": {}})
        result = []
        try:
            root = self.context_dir.resolve()
        except (OSError, RuntimeError):
            return result
        folders = sorted((p for p in self.context_dir.iterdir()
                          if p.is_dir() and not p.name.startswith(".")),
                         key=lambda p: (p.name.casefold(), p.name)) \
            if self.context_dir.is_dir() else []
        for folder in folders:
            try:
                if not folder.resolve().is_relative_to(root):
                    self._warn_skip(folder.name, folder.name, "outside the context folder")
                    continue
            except (OSError, RuntimeError):
                continue
            paths = sorted((p for p in folder.rglob("*")
                            if p.is_file() and p.suffix.lower() in wordcomplete.CONTEXT_SUFFIXES),
                           key=lambda p: (p.relative_to(folder).as_posix().casefold(),
                                          p.relative_to(folder).as_posix()))
            if not paths:
                continue
            files = []
            remaining = self.max_chars * EXTRACTION_MULTIPLIER
            cut = False
            for path in paths:
                relative = path.relative_to(folder).as_posix()
                key = f"{folder.name}/{relative}"
                try:
                    resolved = path.resolve()
                    if not resolved.is_relative_to(root) or not resolved.is_relative_to(folder.resolve()):
                        self._warn_skip(key, relative, "outside the pack folder")
                        continue
                    stat = resolved.stat()
                except (OSError, RuntimeError) as exc:
                    log.warning("cannot read context pack file %s: %s", key, exc)
                    continue
                if stat.st_size > MAX_CONTEXT_FILE_BYTES:
                    self._warn_skip(key, relative, "larger than 100 MB")
                    continue
                target = resolved.relative_to(root).as_posix()
                entry = {"m": stat.st_mtime_ns, "s": stat.st_size, "path": target, "pages": [],
                         "cut": False, "budget": min(remaining, cache_remaining), "space": cache_remaining}
                # Replace the outer braces with a comma when this is not the first file.
                metadata_bytes = json_size({key: entry}) - 2 + bool(seen)
                page_space = cache_remaining - metadata_bytes
                budget = min(remaining, page_space - json_size(""))
                if budget <= 0:
                    cut = True
                    break
                cached = self._files.get(key)
                pages = cached.get("pages") if isinstance(cached, dict) else None
                max_pages = wordcomplete.MAX_CONTEXT_PDF_PAGES if resolved.suffix.lower() == ".pdf" else 1
                valid = (isinstance(pages, list) and len(pages) <= max_pages
                         and all(isinstance(page, str) for page in pages)
                         and type(cached.get("budget")) is int
                         and type(cached.get("cut")) is bool)
                try:
                    page_bytes = json_size(pages) - 2 if valid else 0
                except UnicodeEncodeError:
                    valid = False
                if cached is not None and not valid:
                    warn_bad_file(log, self.cache_path)
                if (valid and cached.get("m") == stat.st_mtime_ns and cached.get("s") == stat.st_size
                        and cached.get("path") == target and sum(map(len, pages)) <= budget
                        and (not cached["cut"] or (cached["budget"], cached.get("space")) == (budget, cache_remaining))
                        and page_bytes <= page_space):
                    was_cut = cached["cut"]
                else:
                    try:
                        # Read one extra character to detect a cut.
                        pages = wordcomplete.extract_pages(resolved, max_chars=budget + 1)
                    except Exception as exc:  # one damaged file must not hide the context pack
                        log.warning("cannot read context pack file %s (%s)", relative, type(exc).__name__)
                        pages = []
                    pages, was_cut = _fit_pages(pages, budget, page_space)
                    page_bytes = json_size(pages) - 2
                entry.update(cut=was_cut, budget=budget)
                cache_remaining -= json_size({key: entry}) - 2 + bool(seen) + page_bytes
                entry["pages"] = pages
                changed |= entry != cached
                seen[key] = entry
                files.append(relative)
                chars = sum(map(len, pages))
                remaining -= chars
                cut |= entry["cut"]
            if not files and not cut:
                continue
            chars = self.max_chars * EXTRACTION_MULTIPLIER - remaining
            result.append((Pack(folder.name, folder, files, min(chars, self.max_chars), cut or chars > self.max_chars), cut))
        if cache_remaining >= 0 and (changed or set(seen) != set(self._files)):
            try:
                wordcomplete._write_json(self.cache_path, {"version": CACHE_VERSION, "files": seen})
            except OSError as exc:
                log.warning("cannot save %s: %s", self.cache_path, exc)
        self._files = seen
        return result

    def _warn_skip(self, key: str, relative: str, reason: str) -> None:
        if (key, reason) not in self._skipped:
            log.warning("skipping context pack file %s: %s", relative, reason)
            self._skipped.add((key, reason))

    def _format(self, name: str, files: list[str], entries: dict, cut: bool = False) -> str:
        sections = []
        first_text_start = 0
        for relative in files:
            pages = entries[f"{name}/{relative}"]["pages"]
            body = []
            pdf = Path(relative).suffix.lower() == ".pdf"
            for number, page in enumerate(pages, 1):
                page = wordcomplete.clean_text(page)
                page = "\n".join(line.rstrip() for line in page.splitlines()).strip("\n")
                if page:
                    if pdf:
                        body.append(f"[p. {number}]")
                    body.append(page)
            if body:
                header = Path(relative).with_suffix("").as_posix()
                title = f"=== {header} ===\n"
                if not sections:
                    first_text_start = len(title) + (len(body[0]) + 1 if pdf else 0)
                sections.append(title + "\n".join(body))
        if not sections:
            return ""
        text = re.sub(r"\n{3,}", "\n\n", "\n\n".join(sections))
        truncated = len(text) > self.max_chars
        if truncated:
            size = len(text)
            end = text.rfind("\n", 0, self.max_chars)
            if (name, size) not in self._warned:
                log.warning("context pack %s has %d characters; cut to limit %d", name, size, self.max_chars)
                self._warned.add((name, size))
            if end <= first_text_start:
                if self.max_chars <= first_text_start:
                    text = text[first_text_start:]
                    first_text_start = 0
                end = self.max_chars
                if not text[first_text_start:end].strip():
                    return ""
            text = text[:end].rstrip() + CUT_NOTE
        elif cut:
            text += CUT_NOTE
        return text
