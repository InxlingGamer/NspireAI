#!/usr/bin/env python3
"""Find and verify TCC_Task_Sleep in an osdump.tns taken from the handheld.

The page paces itself with Nucleus TCC_Task_Sleep, which the Ndless symbol
maps do not name.  On 6.2.0.333 it was found by hand at 0x1042A1C4 (see
docs/dev/test-status.md, 2026-09-29).  This script repeats that identification
mechanically on a dump from src/probes/osdump, so a new OS version gets an
address only from evidence, never from a guess:

1. usbd_delay_ms (named in the symbol map) makes a BL to a candidate T.
2. T calls TCT_Check_Stack and TCT_Protect, loads r1 with NU_SLEEP_SUSPEND
   (2), calls an internal suspend routine X, and ends by calling or
   tail-branching to TCT_Unprotect (all named in the map except X).
3. The function N right after T (after its literal pool) is the public
   TCC_Suspend_Task: it loads r1 with NU_PURE_SUSPEND (1) and calls the same X.
4. The function right after N is TCC_Resume_Task (named in the map).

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
MOV_R1_1 = 0xE3A01001  # mov r1, #1
SCAN_WORDS = 64        # a function is scanned for at most this many words
LITERAL_POOL_WORDS = 8 # literal-pool words that may sit between two functions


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


def branch_target(addr: int, insn: int) -> int | None:
    """Target of an unconditional ARM B or BL at addr, else None."""
    if insn & 0xFE000000 != 0xEA000000:
        return None
    offset = insn & 0x00FFFFFF
    if offset & 0x00800000:
        offset -= 0x01000000
    return (addr + 8 + (offset << 2)) & 0xFFFFFFFF


def is_bl(insn: int) -> bool:
    return insn & 0xFF000000 == 0xEB000000


def is_push_lr(insn: int) -> bool:
    return insn & 0xFFFF4000 == 0xE92D4000  # push {..., lr}


def function_words(mem: Memory, start: int) -> list[tuple[int, int]]:
    """Words of the function at start, up to its return or tail branch."""
    out = []
    for i in range(SCAN_WORDS):
        addr = start + 4 * i
        insn = mem.word(addr)
        if insn is None:
            break
        out.append((addr, insn))
        # pop {..., pc}, bx lr, or an unconditional b (tail call) end it.
        if ((insn & 0x0FFF8000) == 0x08BD8000 and insn >> 28 == 0xE) or insn == 0xE12FFF1E                 or insn & 0xFF000000 == 0xEA000000:
            break
    return out


def next_function(mem: Memory, body: list[tuple[int, int]]) -> int | None:
    """Start of the function after body: the first push {.., lr} past its literal pool."""
    end = body[-1][0] + 4
    for i in range(LITERAL_POOL_WORDS + 1):
        insn = mem.word(end + 4 * i)
        if insn is not None and is_push_lr(insn):
            return end + 4 * i
    return None


def calls_of(body: list[tuple[int, int]]) -> set[int]:
    return {t for a, i in body if (t := branch_target(a, i)) is not None}


def find_task_sleep(osid: int, mem: Memory) -> tuple[int | None, list[str]]:
    sym = SYMBOLS[osid]
    named = {sym["TCT_Check_Stack"], sym["TCT_Protect"], sym["TCT_Unprotect"]}
    notes: list[str] = []
    callers = function_words(mem, sym["usbd_delay_ms"])
    if not callers:
        return None, ["usbd_delay_ms is not inside the dump"]
    candidates = [t for a, i in callers if is_bl(i) and (t := branch_target(a, i)) is not None]
    notes.append("usbd_delay_ms calls " + ", ".join(f"0x{t:08X}" for t in candidates))
    for cand in candidates:
        body = function_words(mem, cand)
        if not body:
            notes.append(f"0x{cand:08X}: not inside the dump")
            continue
        calls = calls_of(body)
        why = []
        if not named <= calls:
            why.append("does not call Check_Stack/Protect/Unprotect")
        if not any(i == MOV_R1_2 for _, i in body):
            why.append("no mov r1,#2")
        internal = calls - named
        nxt = next_function(mem, body)
        nxt_body = function_words(mem, nxt) if nxt is not None else []
        if not nxt_body:
            why.append("no following function in the dump")
        else:
            if not any(i == MOV_R1_1 for _, i in nxt_body):
                why.append(f"next function 0x{nxt:08X} has no mov r1,#1")
            if not internal & calls_of(nxt_body):
                why.append(f"next function 0x{nxt:08X} does not share the suspend routine")
            after = next_function(mem, nxt_body)
            if after != sym["TCC_Resume_Task"]:
                why.append(f"function after 0x{nxt:08X} is {after and hex(after)}, not TCC_Resume_Task")
        if not why:
            shared = sorted(internal & calls_of(nxt_body))
            notes.append(f"0x{cand:08X}: Check_Stack, Protect, suspend 0x{shared[0]:08X}(r1=2), Unprotect; "
                         f"next 0x{nxt:08X} = TCC_Suspend_Task (r1=1, same routine); then TCC_Resume_Task")
            return cand, notes
        notes.append(f"0x{cand:08X}: rejected: " + "; ".join(why))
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
