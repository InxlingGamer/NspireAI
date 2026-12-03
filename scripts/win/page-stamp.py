"""Bind the Windows calculator build to its page sources and output bytes."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[2]
PAGE = ROOT / "src/page/nspire_ai.tns"


def sources_sha256(root: Path = ROOT) -> str:
    paths = subprocess.check_output(["git", "ls-files", "-z", "--cached", "--others",
                                     "--exclude-standard", "--", "src/page"], cwd=root)
    sources = set(paths.rstrip(b"\0").split(b"\0")) - {b""}
    if not sources:
        raise ValueError("No page sources found")
    digest = hashlib.sha256()
    for name in sorted(sources):
        digest.update(name + b"\0")
        digest.update(hashlib.sha256((root / name.decode("utf-8")).read_bytes()).digest())
    return digest.hexdigest()


def stamp_text(page: Path, sources: str) -> str:
    return json.dumps({"sources_sha256": sources,
                       "tns_sha256": hashlib.sha256(page.read_bytes()).hexdigest()}, sort_keys=True) + "\n"


def write_stamp(page: Path, before: str, root: Path = ROOT) -> None:
    after = sources_sha256(root)
    if after != before:
        raise ValueError("Page sources changed during the calculator build")
    page.with_suffix(".tns.stamp").write_text(stamp_text(page, after), encoding="ascii", newline="\n")


def verify_stamp(page: Path, root: Path = ROOT) -> None:
    try:
        expected = stamp_text(page, sources_sha256(root))
        if page.with_suffix(".tns.stamp").read_text(encoding="ascii") == expected:
            return
    except (OSError, ValueError):
        pass
    raise ValueError("Missing or stale nspire_ai.tns stamp. Run scripts\\win\\build-calc.cmd page first.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    modes.add_parser("sources")
    modes.add_parser("verify").add_argument("page", type=Path, nargs="?", default=PAGE)
    modes.add_parser("write").add_argument("before")
    args = parser.parse_args()
    try:
        if args.mode == "sources":
            print(sources_sha256())
        elif args.mode == "write":
            write_stamp(PAGE, args.before)
        else:
            verify_stamp(args.page)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    main()
