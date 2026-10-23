#!/usr/bin/env python3
"""Refuse a .tns whose embedded Zehn header is malformed.

Layout from ndless-sdk/include/zehn.h: a 32-byte header, then reloc_count
4-byte relocations (type in the low byte, 24-bit offset), flag_count 4-byte
flags (type in the low byte, 24-bit data), extra data, then the executable.

A genzehn built with the Microsoft bitfield layout (MinGW's default) wrote
8-byte entries; the handheld's loader read garbage and refused with
"requires at least ndless 734003.2.0".  With slightly different garbage it
would have applied random relocations instead.  So every build is checked:

- the header is found and its sizes add up to the end of the file;
- every relocation type is known (0-4) and every offset lies inside the
  executable;
- every flag type is known (0-13), the boolean flags are 0 or 1, and the
  name/author/notice flags point inside the extra data;
- at least the executable-name flag is present (genzehn always writes it).

    check-zehn.py FILE.tns...
"""
from __future__ import annotations

import struct
import sys
from pathlib import Path

SIGNATURE = 0x6E68655A
RELOC_TYPES = range(0, 5)
FLAG_TYPES = range(0, 14)
BOOLEAN_FLAGS = {4, 5, 6, 7, 12, 13}  # RUNS_ON_* and USES_LCD_BLIT
STRING_FLAGS = {8, 9, 11}             # name, author, notice: offsets into extra data
EXECUTABLE_NAME = 8


def find_header(data: bytes) -> int:
    for off in range(0, min(len(data), 20 * 1024) - 32, 4):
        if struct.unpack_from("<II", data, off) == (SIGNATURE, 1):
            return off
    raise ValueError("no Zehn header")


def check(data: bytes) -> list[str]:
    off = find_header(data)
    _, _, file_size, nrel, nflag, extra, alloc, entry = struct.unpack_from("<8I", data, off)
    errors = []
    if off + file_size != len(data):
        errors.append(f"file_size {file_size} does not reach the end of the file")
    meta = 32 + 4 * nrel + 4 * nflag + extra
    exe_size = file_size - meta
    if exe_size <= 0 or meta % 4:
        errors.append(f"tables ({meta} bytes) do not fit the file ({file_size} bytes)")
        return errors
    if alloc < file_size:
        errors.append(f"alloc_size {alloc} < file_size {file_size}")
    if entry >= exe_size:
        errors.append(f"entry offset {entry} outside the executable")
    for i in range(nrel):
        word, = struct.unpack_from("<I", data, off + 32 + 4 * i)
        kind, where = word & 0xFF, word >> 8
        if kind not in RELOC_TYPES:
            errors.append(f"relocation {i}: unknown type {kind}")
        elif kind in (0, 1, 2) and where + 4 > exe_size:
            errors.append(f"relocation {i}: offset {where} outside the executable")
    seen = set()
    for i in range(nflag):
        word, = struct.unpack_from("<I", data, off + 32 + 4 * nrel + 4 * i)
        kind, value = word & 0xFF, word >> 8
        seen.add(kind)
        if kind not in FLAG_TYPES:
            errors.append(f"flag {i}: unknown type {kind}")
        elif kind in BOOLEAN_FLAGS and value not in (0, 1):
            errors.append(f"flag {i}: type {kind} must be 0 or 1, is {value}")
        elif kind in STRING_FLAGS and value >= extra:
            errors.append(f"flag {i}: type {kind} points outside the extra data")
    if EXECUTABLE_NAME not in seen:
        errors.append("no executable-name flag")
    return errors


def main(paths: list[str]) -> int:
    if not paths:
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    failed = False
    for path in paths:
        try:
            errors = check(Path(path).read_bytes())
        except ValueError as exc:
            errors = [str(exc)]
        for e in errors[:10]:
            print(f"FAIL: {path}: {e}")
        failed |= bool(errors)
        if not errors:
            print(f"PASS: {path}: Zehn header well formed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
