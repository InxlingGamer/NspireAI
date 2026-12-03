#!/usr/bin/env python3
"""Inspect the context packs stored on this PC."""
import argparse
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bridge.contextpacks import ContextPacks
from bridge.hostconfig import default_home


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list")
    commands.add_parser("show").add_argument("name")
    args = parser.parse_args(argv)
    packs = ContextPacks(Path(os.environ.get("NSPIREAI_HOME", str(default_home()))))
    if args.command == "list":
        for pack in packs.list():
            cut = "cut" if pack.truncated else "not cut"
            print(f"{pack.name}: {len(pack.files)} files, {pack.chars} chars, ~{pack.tokens} tokens, {cut}")
    else:
        text = packs.text(args.name)
        if text is None:
            parser.exit(1, f"No context pack text for {args.name!r}.\n")
        print(text)


if __name__ == "__main__":
    main()
