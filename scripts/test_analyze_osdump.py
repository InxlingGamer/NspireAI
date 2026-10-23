"""Tests for analyze-osdump.py on synthetic dumps (no handheld needed)."""
import importlib.util
import struct
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "analyze_osdump", Path(__file__).with_name("analyze-osdump.py"))
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

PUSH = 0xE92D4010  # push {r4, lr}
POP_PC = 0xE8BD8010  # pop {r4, pc}
NOP = 0xE1A00000


def bl(at: int, target: int) -> int:
    return 0xEB000000 | (((target - at - 8) >> 2) & 0x00FFFFFF)


def dump(ranges: dict[int, list[int]]) -> bytes:
    out = b""
    for start, words in ranges.items():
        out += struct.pack("<II", start, 4 * len(words)) + struct.pack(f"<{len(words)}I", *words)
    return out


def os_image(osid: int, sleep: int, arg: int = mod.MOV_R1_2) -> bytes:
    sym = mod.SYMBOLS[osid]
    delay = sym["usbd_delay_ms"]
    body = [PUSH, 0, 0, arg, 0, 0, POP_PC]
    suspend = sleep + 4 * len(body)
    body[1] = bl(sleep + 4, sym["TCT_Check_Stack"])
    body[2] = bl(sleep + 8, sym["TCT_Protect"])
    body[4] = bl(sleep + 16, suspend)
    body[5] = bl(sleep + 20, sym["TCT_Unprotect"])
    return dump({
        delay: [PUSH, NOP, bl(delay + 8, sleep), POP_PC],
        sleep: body + [PUSH, POP_PC],
    })


class AnalyzeOsdump(unittest.TestCase):
    def test_finds_6_4_candidate(self):
        found, _ = mod.find_task_sleep(49, mod.Memory(os_image(49, 0x1042A28C)))
        self.assertEqual(found, 0x1042A28C)

    def test_finds_6_2_known_address(self):
        found, _ = mod.find_task_sleep(46, mod.Memory(os_image(46, 0x1042A1C4)))
        self.assertEqual(found, 0x1042A1C4)

    def test_rejects_wrong_suspend_argument(self):
        found, _ = mod.find_task_sleep(49, mod.Memory(os_image(49, 0x1042A28C, arg=0xE3A01001)))
        self.assertIsNone(found)

    def test_rejects_when_next_function_is_past_resume(self):
        found, _ = mod.find_task_sleep(49, mod.Memory(os_image(49, 0x1042A400)))
        self.assertIsNone(found)

    def test_rejects_truncated_dump(self):
        with self.assertRaises(ValueError):
            mod.Memory(os_image(49, 0x1042A28C)[:-2])


if __name__ == "__main__":
    unittest.main()
