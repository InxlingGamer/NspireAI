"""English word suggestions for the calculator page.

The page sends the letters of the word being typed (2 or more); this module
answers with whole words that begin with them, best first.  Words come from:

* ``wordfreq``             common English words, cached on this PC in
                            ``<home>/cache/en-base-words.json``
* ``DOMAIN_WORDS``          math, engineering and wireless terms, ranked higher
* ``<home>/context/**``     the user's context files (PDF, .txt, .md): words
                            used there rank higher, and new terms (ofdm,
                            multipath) are added.  Text pulled from each file
                            is cached in ``<home>/cache/context-words.json``.
* ``<home>/words-user.json``  words the user has sent, ranked highest

Only plain letters a-z; suggestions are lower case unless the user started the
word with a capital (``Ray`` -> ``Rayleigh``) or typed it all in capitals.
"""
from __future__ import annotations

import bisect
import heapq
import json
import logging
import math
import os
import re
import tempfile
import threading
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Iterable, Optional

log = logging.getLogger(__name__)

MIN_PREFIX = 2          # the page asks from two letters on
MIN_GAIN = 1            # one letter more still saves a key: the pick adds the space
MAX_WORD = 24
MAX_USER_WORDS = 20000
CONTEXT_SUFFIXES = (".pdf", ".txt", ".md")
CONTEXT_MIN_COUNT = 1   # every word of the context files is offered (user request)
CACHE_VERSION = 2       # 2: ligatures, line-break hyphens, 3-letter words
USER_MIN_COUNT = 2      # a word in no list (maybe a typo) must be sent twice first
# Names often followed by a number (log2, qam16): no suggestions for exactly
# these letters, so the digit after them is typed, not a pick.  (After a
# digit, as in 3db or 2ghz, the page asks for nothing.)
NUMBERED = frozenset("""
log ln lg qam
""".split())

# Scores are on wordfreq's Zipf scale (about 1 = rare, 7 = "the").
NEW_WORD_FLOOR = 3.0
DOMAIN_BOOST = 1.5
CONTEXT_BOOST = 0.8    # per doubling of the count in the context files, up to 4
CONTEXT_TIER = 10.0     # every context word ranks above every word only in the base list
USER_BOOST = 13.0      # words the user sent rank above everything

DOMAIN_WORDS = tuple("""
equation equations solve solving simplify factor factorize expand derivative
derivatives differentiate integral integrals integrate integration limit limits
function functions matrix matrices determinant eigenvalue eigenvalues eigenvector
eigenvectors vector vectors gradient partial series convergence converge diverge
polynomial quadratic logarithm exponential exponent trigonometric sine cosine
tangent radians degrees probability distribution variance deviation expected
expectation gaussian normal binomial poisson uniform random variable variables
theorem proof prove explain example examples formula formulas calculate
compute evaluate approximate approximation numerical analytical derivation
signal signals frequency frequencies bandwidth wavelength amplitude phase
modulation demodulation modulator carrier channel channels noise interference
decibel decibels power gain loss attenuation antenna antennas propagation
transmitter receiver transmit receive transmission reception wireless cellular
multipath fading rayleigh rician doppler shadowing diversity coherence spread
spectrum orthogonal subcarrier subcarriers symbol symbols bits throughput
capacity shannon nyquist sampling quantization error probability constellation
coding encoder decoder redundancy interleaving equalizer equalization
convolution fourier transform impulse response filter filters linear
voltage current resistance impedance capacitor inductor circuit circuits
velocity acceleration momentum energy efficiency
""".split())

_DOMAIN = frozenset(DOMAIN_WORDS)
_WORD = re.compile(r"[A-Za-z]+")


# "syn-\nchronization" at a line break is one word.
_HYPHEN_BREAK = re.compile(r"([A-Za-z])[-­‐][ \t]*\r?\n\s*([a-z])")


def clean_text(text: str) -> str:
    """Ligatures (the "ff" in "diﬀerent") as plain letters, line-break hyphens joined."""
    return _HYPHEN_BREAK.sub(r"\1\2", unicodedata.normalize("NFKC", text))


def _words_in(text: str, shortest: int = 3) -> Iterable[str]:
    for match in _WORD.finditer(clean_text(text)):
        word = match.group(0).lower()
        if shortest <= len(word) <= MAX_WORD:
            yield word


MAX_CONTEXT_PDF_PAGES = 2_000
PDF_CUT_NOTE = "[The context file was cut here: the PDF exceeds the 2,000-page limit.]"


def extract_pages(path: Path) -> list[str]:
    """The text of a context file, one string per page."""
    suffix = path.suffix.lower()
    if suffix in (".txt", ".md"):
        return [path.read_text(encoding="utf-8", errors="replace")]
    if suffix != ".pdf":
        return []
    try:
        import pymupdf
    except ImportError:
        pymupdf = None
    if pymupdf is not None:  # keeps the spaces between words better than pypdf
        with pymupdf.open(str(path)) as document:
            pages = [document[index].get_text() for index in range(min(len(document), MAX_CONTEXT_PDF_PAGES))]
            if len(document) > MAX_CONTEXT_PDF_PAGES:
                pages[-1] += "\n" + PDF_CUT_NOTE
            return pages
    try:
        from pypdf import PdfReader
    except ImportError:
        log.warning("cannot read %s: install pymupdf", path.name)
        return []
    reader = PdfReader(str(path))
    pages = [(reader.pages[index].extract_text() or "")
             for index in range(min(len(reader.pages), MAX_CONTEXT_PDF_PAGES))]
    if len(reader.pages) > MAX_CONTEXT_PDF_PAGES:
        pages[-1] += "\n" + PDF_CUT_NOTE
    return pages


def extract_text(path: Path) -> str:
    """The text of a context file; empty when it cannot be read."""
    return "\n".join(extract_pages(path))


def match_case(word: str, typed: str) -> str:
    """``word`` written the way the user started it."""
    if len(typed) >= 2 and typed.isupper():
        return word.upper()
    if typed[:1].isupper():
        return word[:1].upper() + word[1:]
    return word


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, separators=(",", ":"))
        os.replace(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


class WordCompleter:
    def __init__(self, home: Path, base_words: Optional[dict[str, float]] = None):
        self.home = Path(home)
        self._domain = _DOMAIN
        self.user_path = self.home / "words-user.json"
        self.context_dir = self.home / "context"
        self.cache_path = self.home / "cache" / "context-words.json"
        self.ready = False
        self._lock = threading.RLock()
        self._base: dict[str, float] = dict(base_words) if base_words is not None else {}
        self._have_base = base_words is not None
        self._context: Counter = Counter()
        self._user: Counter = Counter()
        self._score: dict[str, float] = {}
        self._sorted: list[str] = []

    # ----- loading ---------------------------------------------------------

    def load(self) -> bool:
        """Read every source and build the index (a second or so at first)."""
        with self._lock:
            if not self._have_base:
                self._base = self._read_base()
                self._have_base = True
            self._user = self._read_user()
            self._context = self.scan_context()
            self._rebuild()
            self.ready = True
        log.info("word suggestions: %d words (%d from context files, %d learned)",
                 len(self._sorted), len(self._context), len(self._user))
        return True

    def refresh(self) -> None:
        """Pick up context files added or changed since the last scan."""
        context = self.scan_context()
        with self._lock:
            if context != self._context:
                self._context = context
                self._rebuild()

    def _read_base(self) -> dict[str, float]:
        from .wordbase import load_base
        words = load_base(self.home)
        if words is None:
            self._domain = frozenset()
            return {}
        return words

    def _read_user(self) -> Counter:
        try:
            raw = json.loads(self.user_path.read_text(encoding="utf-8"))
            return Counter({w: int(n) for w, n in raw.get("words", {}).items()
                            if isinstance(w, str) and w.isalpha() and int(n) > 0})
        except FileNotFoundError:
            return Counter()
        except (OSError, ValueError, AttributeError, TypeError) as exc:
            log.warning("learned words unreadable (%s): %s", self.user_path, exc)
            return Counter()

    def scan_context(self) -> Counter:
        """Word counts over the context files, reusing the cache for unchanged files."""
        try:
            cache = json.loads(self.cache_path.read_text(encoding="utf-8"))
            if cache.get("version") != CACHE_VERSION:
                cache = {}
        except (OSError, ValueError):
            cache = {}
        files = cache.get("files", {}) if isinstance(cache.get("files"), dict) else {}
        seen: dict[str, dict] = {}
        total: Counter = Counter()
        changed = False
        paths = sorted(p for p in self.context_dir.rglob("*")
                       if p.is_file() and p.suffix.lower() in CONTEXT_SUFFIXES) \
            if self.context_dir.is_dir() else []
        for path in paths:
            key = str(path.relative_to(self.context_dir))
            stat = path.stat()
            entry = files.get(key)
            if not (isinstance(entry, dict) and entry.get("m") == stat.st_mtime_ns
                    and entry.get("s") == stat.st_size and isinstance(entry.get("w"), dict)):
                try:
                    counts = Counter(_words_in(extract_text(path)))
                except Exception as exc:  # a damaged file must not stop the rest
                    log.warning("cannot read context file %s (%s)", path.name, type(exc).__name__)
                    counts = Counter()
                entry = {"m": stat.st_mtime_ns, "s": stat.st_size, "w": dict(counts)}
                changed = True
            seen[key] = entry
            total.update(entry["w"])
        if changed or set(seen) != set(files):
            try:
                _write_json(self.cache_path, {"version": CACHE_VERSION, "files": seen})
            except OSError as exc:
                log.warning("cannot save %s: %s", self.cache_path, exc)
        return total

    def _word_score(self, word: str) -> Optional[float]:
        """How high ``word`` ranks; None when it is not offered at all."""
        base = self._base.get(word)
        context = self._context.get(word, 0)
        user = self._user.get(word, 0)
        domain = word in self._domain
        if base is None and not domain and context < CONTEXT_MIN_COUNT and user < USER_MIN_COUNT:
            return None
        score = base if base is not None else 0.0
        if domain or context or user:
            score = max(score, NEW_WORD_FLOOR)
        if domain:
            score += DOMAIN_BOOST
        if context:
            # The more a context pack uses a word, the higher it ranks: modulation
            # (dozens of times) passes modern (once).
            score += CONTEXT_TIER + CONTEXT_BOOST * min(4.0, math.log2(1 + context))
        if user:
            score += USER_BOOST + math.log2(1 + user)
        return score

    def _rebuild(self) -> None:
        score: dict[str, float] = {}
        for word in set(self._base) | self._domain | set(self._context) | set(self._user):
            value = self._word_score(word)
            if value is not None:
                score[word] = value
        self._score = score
        self._sorted = sorted(score)

    # ----- lookup ----------------------------------------------------------

    def candidates(self, typed: str, limit: int = 9) -> list[str]:
        """Up to ``limit`` words that complete ``typed``, best first."""
        if not self.ready or limit <= 0 or len(typed) < MIN_PREFIX or not typed.isalpha():
            return []
        prefix = typed.lower()
        if prefix in NUMBERED:
            return []
        with self._lock:
            lo = bisect.bisect_left(self._sorted, prefix)
            hi = bisect.bisect_left(self._sorted, prefix + "{")  # "{" sorts after "z"
            span = (w for w in self._sorted[lo:hi] if len(w) >= len(prefix) + MIN_GAIN)
            best = heapq.nlargest(limit, span, key=lambda w: (self._score[w], -len(w)))
        return [match_case(word, typed) for word in best]

    # ----- learning --------------------------------------------------------

    def learn_text(self, text: str) -> None:
        """Count the words of a message the user sent."""
        words = [w for w in _words_in(text) if w.isascii()]
        if not words:
            return
        with self._lock:
            self._user.update(words)
            if len(self._user) > MAX_USER_WORDS:
                self._user = Counter(dict(self._user.most_common(MAX_USER_WORDS)))
            if self.ready:
                for word in set(words):
                    value = self._word_score(word)
                    if value is None:
                        continue
                    if word not in self._score:
                        bisect.insort(self._sorted, word)
                    self._score[word] = value
            data = {"version": 1, "words": dict(self._user)}
        try:
            _write_json(self.user_path, data)
        except OSError as exc:
            log.warning("cannot save %s: %s", self.user_path, exc)
