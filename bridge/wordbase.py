"""Build a private English suggestions cache using the installed wordfreq library.

Only the user's cache contains the filtered list; releases ship wordfreq's
unmodified English data and use its public API.
"""
from __future__ import annotations

import hashlib
import importlib.metadata as metadata
import json
import logging
import math
import os
from pathlib import Path
import re
import tempfile

from .localfiles import BAD_FILE_ERRORS, MAX_CACHE_BYTES, read_object, warn_bad_file

log = logging.getLogger(__name__)
CACHE_VERSION = 1
TOP = 80000
# Slurs, as sha256 so that the list itself stays clean.
BLOCKED = {
    "120f6e5b4ea32f65bda68452fcfaaef06b0136e1d0e4a6f60bc3771fa0936dd6",
    "5b3ae48be122f7ed19b4cc587649f41f9d2565df51cfa332f8e7806f4ebb9032",
    "08a841e996781e9e77d30a4e4420a8f501a280b00624e6d1224bf54aaff73eba",
    "341d56384afc0f47b34ca18273e793be555507a49444c30d3d0588688de46cb3",
    "8f5083e3e5c7dc8932f2bf58212f963f3a44752618c96297f82623f736c52738",
    "1e02eec4f1095143be282056557034d4e8ab915342c1af508223141d472d2347",
    "17bde8b4064612e266eaa1b5b1dfa054d1e6dd263f66b392159006d2c9a8ae8a",
    "158869a97379229b7681efae9d7f9c9214134e836d649ba53477c0c111414d59",
    "c1cabb6f6e431f9c4dea4c3b3264d6fe3829241d674f3496a2dfff6658f0363e",
    "bd331fb1d24298f52943034a243a341877957b895f4372b11babb87262904ed6",
    "16ea09fc78ca83ca502cbcf2377acdf280bf18f61e259153f0868405eedab5ef",
    "402f7ebd98864afed4817ff4718d357dbfa95458aa4236d6c5959536956fa4e5",
    "044eb98b18769b887d5a0258f675e413058b8e9fc9b9786b418bfc6f03f26c98",
    "c3de533e9b7fe63b79f648687a30d2861edd92fe7c3cd1f2c485e0a605367624",
    "268651b3ece980102f18871fde07189372961e056f858ca147a28d004f876b03",
    "f9d0d9b18ae9033a5ea36df19bf279b059e887a9ae785db81117bceaecc95933",
    "45cd3e1bb472d8e285a160a95f6409ec5ce86102e9caaaf0b63fc11db04ab559",
    "e7b98c6aa5b944e0b315d350d423f895ac9e44fb84f1534b18c2572370a67b9e",
    "daec0c235d3135fc1c60aee787f784c59c4d53b2041ff2bacd0d3bebda7246a8",
    "886d51e97ad7931d0d2af8439ca6d9e4887e3c2b469ed247cbd68ceb3649ccde",
    "92a9bf818e7e00021b6d6959f877f5df11b0f989e486db38f35853ebbd552086",
    "566f532d486c947709d3d0e6b7575af8380248db66dada211d58eb00ad585297",
    "517ae3f73216da641d8d3187ca354fec7ffae8fd5f41feb40b3395fb40cb4bef",
    "9ae315a94e428a7ee3b5e48adae6541965d93b86acf10ffa1c45b93b6fe577b4",
    "937d56e49744d20669ab8471994827776059110e1d4f576bf41a39fcd15e9bcc",
    "c2c3b68b48832afd9a4dbdd474c1b6c81c8baecdb71446f9947dac72dd0fe93d",
    "11cf8376a1575fdcbe1c9f16d01460a2d98623c91c44d82dc72da03379849f0e",
}


def load_base(home: Path) -> dict[str, float] | None:
    """Return Zipf scores, or None when wordfreq is unavailable or broken."""
    try:
        version = metadata.version("wordfreq")
        path = Path(home) / "cache" / "en-base-words.json"
        try:
            cached = read_object(path, MAX_CACHE_BYTES)
            if cached.get("schema") == CACHE_VERSION and cached.get("wordfreq") == version:
                scores = cached.get("scores")
                if (isinstance(scores, dict) and 0 < len(scores) <= TOP
                        and all(isinstance(w, str) and re.fullmatch(r"[a-z]{4,}", w)
                                and type(n) is int and 0 <= n <= 1000
                                for w, n in scores.items())):
                    return {w: n / 100.0 for w, n in scores.items()}
                warn_bad_file(log, path)
        except FileNotFoundError:
            pass
        except BAD_FILE_ERRORS:
            warn_bad_file(log, path)

        import wordfreq
        scores = {}
        for word in wordfreq.top_n_list("en", TOP):
            if len(word) < 4 or not re.fullmatch(r"[a-z]+", word):
                continue
            if hashlib.sha256(word.encode()).hexdigest() in BLOCKED:
                continue
            score = wordfreq.zipf_frequency(word, "en")
            if not math.isfinite(score):
                raise ValueError("non-finite word frequency")
            scores[word] = round(score * 100)
        if not scores:
            raise ValueError("empty English frequency list")
    except Exception as exc:
        log.warning("wordfreq unavailable; suggestions use context and learned words only: %s", exc)
        return None

    # A read-only/full disk must not discard a successfully built list.
    temp = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump({"schema": CACHE_VERSION, "wordfreq": version, "scores": scores},
                      fh, separators=(",", ":"))
        os.replace(temp, path)
    except OSError as exc:
        log.warning("cannot save wordfreq cache %s: %s", path, exc)
    finally:
        if temp and os.path.exists(temp):
            try:
                os.unlink(temp)
            except OSError:
                pass
    return {w: n / 100.0 for w, n in scores.items()}
