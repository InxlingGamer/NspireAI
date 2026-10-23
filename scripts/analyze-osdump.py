#!/usr/bin/env python3
"""Find and verify TCC_Task_Sleep in an osdump.tns taken from the handheld.

The page paces itself with Nucleus TCC_Task_Sleep, which the Ndless symbol
maps do not name.  On 6.2.0.333 it was found by hand at 0x1042A1C4 (see
docs/test-status.md, 2026-09-29).  This script repeats that identification
mechanically on a dump from src/probes/osdump, so a new OS version gets an
address only from evidence, never from a guess:

1. usbd_delay_ms (named in the symbol map) makes a BL to a candidate T.
2. T makes BLs to TCT_Check_Stack, TCT_Protect and TCT_Unprotect (all
   named in the map) and to a function S that starts right after T
   (TCC_Suspend_Task), and loads r1 with NU_SLEEP_SUSPEND (2).
3. S ends before TCC_Resume_Task (named in the map).

    analyze-osdump.py OSID DUMP     OSID is 46 (6.2.0.333) or 49 (6.4.0.74)
"""
from __future__ import annotations

import struct
import sys
from pathlib import Path

# Addresses from ndless/src/tools/MakeSyscalls/idc/OS_cascx2-<version>.idc.
SYMBOLS = {
    46: {  # 6.2.0.333 CAS
        "usbd_delay_ms": 0x1048A464,
        "TCT_Check_Stack": 0x1042BE80,
        "TCT_Protect": 0x1042C0B8,
        "TCT_Unprotect": 0x1042C120,
        "TCC_Resume_Task": 0x1042A254,
    },
    49: {  # 6.4.0.74 CAS
        "usbd_delay_ms": 0x1048A534,
        "TCT_Check_Stack": 0x1042BF50,
        "TCT_Protect": 0x1042C188,
        "TCT_Unprotect": 0x1042C1F0,
        "TCC_Resume_Task": 0x1042A31C,
    },
}
MOV_R1_2 = 0xE3A01002  # mov r1, #2
SCAN_WORDS = 64        # a function is scanned for at most this many words
LITERAL_POOL_WORDS = 8 # words that may sit between a return and the next function


class Memory:
    def __init__(self, data: bytes):
        self.ranges: list[tuple[int, bytes]] = []
        pos = 0
        while pos + 8 <= len(data):
            start, length = struct.unpack_from("<II", data, pos)
            pos += 8
            if length == 0 or pos + length > len(data):
                raise ValueError(f"truncated range at 0x{start:08X}")
            self.ranges.append((start, data[pos:pos + length]))
            pos += length
        if pos != len(data):
            raise ValueError("trailing bytes after the last range")

    def word(self, addr: int) -> int | None:
        for start, blob in self.ranges:
            if start <= addr and addr + 4 <= start + len(blob):
                return struct.unpack_from("<I", blob, addr - start)[0]
        return None


def bl_target(addr: int, insn: int) -> int | None:
    """Target of an unconditional ARM BL at addr, else None."""
    if insn & 0xFF000000 != 0xEB000000:
        return None
    offset = insn & 0x00FFFFFF
    if offset & 0x00800000:
        offset -= 0x01000000
    return (addr + 8 + (offset << 2)) & 0xFFFFFFFF


def function_words(mem: Memory, start: int) -> list[tuple[int, int]]:
    """Words of the function at start, up to its first return or the limit."""
    out = []
    for i in range(SCAN_WORDS):
        addr = start + 4 * i
        insn = mem.word(addr)
        if insn is None:
            break
        out.append((addr, insn))
        # pop {..., pc} / ldmfd sp!, {..., pc} / bx lr end the function.
        if (insn & 0x0FFF8000) == 0x08BD8000 or (insn & 0x0FFFFFFF) == 0x012FFF1E:
            break
    return out


def find_task_sleep(osid: int, mem: Memory) -> tuple[int | None, list[str]]:
    sym = SYMBOLS[osid]
    notes: list[str] = []
    callers = function_words(mem, sym["usbd_delay_ms"])
    if not callers:
        return None, ["usbd_delay_ms is not inside the dump"]
    candidates = [t for a, i in callers if (t := bl_target(a, i)) is not None]
    notes.append("usbd_delay_ms calls " + ", ".join(f"0x{t:08X}" for t in candidates))
    for cand in candidates:
        body = function_words(mem, cand)
        if not body:
            notes.append(f"0x{cand:08X}: not inside the dump")
            continue
        calls = {t for a, i in body if (t := bl_target(a, i)) is not None}
        end = body[-1][0] + 4
        missing = [n for n in ("TCT_Check_Stack", "TCT_Protect", "TCT_Unprotect") if sym[n] not in calls]
        has_sleep_arg = any(i == MOV_R1_2 for _, i in body)
        # The next function may start after a short literal pool.
        following = sorted(t for t in calls if end <= t <= end + 4 * LITERAL_POOL_WORDS)
        calls_next = bool(following)
        next_fits = calls_next and following[0] < sym["TCC_Resume_Task"]
        if not missing and has_sleep_arg and calls_next and next_fits:
            notes.append(f"0x{cand:08X}: Check_Stack/Protect/Unprotect, mov r1,#2, "
                         f"calls next function 0x{following[0]:08X} (< TCC_Resume_Task)")
            return cand, notes
        notes.append(f"0x{cand:08X}: rejected (missing={missing}, mov_r1_2={has_sleep_arg}, "
                     f"calls_next={calls_next}, next_before_resume={next_fits})")
    return None, notes


def main(argv: list[str]) -> int:
    if len(argv) != 2 or not argv[0].isdigit() or int(argv[0]) not in SYMBOLS:
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    osid = int(argv[0])
    mem = Memory(Path(argv[1]).read_bytes())
    found, notes = find_task_sleep(osid, mem)
    for line in notes:
        print(line)
    if found is None:
        print("FAIL: TCC_Task_Sleep not identified")
        return 1
    print(f"VERIFIED osid={osid} TCC_Task_Sleep=0x{found:08X}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
