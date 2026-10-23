"""Tests for analyze-osdump.py on synthetic dumps (no handheld needed).

The synthetic code mirrors the shape seen on the handheld (6.4.0.74 dump of
2026-10-23): TCC_Task_Sleep tail-branches to TCT_Unprotect, a literal pool
follows, then the public TCC_Suspend_Task, then TCC_Resume_Task.
"""
import importlib.util
import struct
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "analyze_osdump", Path(__file__).with_name("analyze-osdump.py"))
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

PUSH = 0xE92D4010    # push {r4, lr}
POP_LR = 0xE8BD4010  # pop {r4, lr}
POP_PC = 0xE8BD8010  # pop {r4, pc}
NOP = 0xE1A00000
LITERAL = 0x1149A558  # a data word, as in the real literal pools


def bl(at: int, target: int) -> int:
    return 0xEB000000 | (((target - at - 8) >> 2) & 0x00FFFFFF)


def b(at: int, target: int) -> int:
    return 0xEA000000 | (((target - at - 8) >> 2) & 0x00FFFFFF)


def dump(ranges: dict[int, list[int]]) -> bytes:
    out = b""
    for start, words in ranges.items():
        out += struct.pack("<II", start, 4 * len(words)) + struct.pack(f"<{len(words)}I", *words)
    return out


def os_image(osid: int, sleep_arg: int = mod.MOV_R1_2, suspend_arg: int = mod.MOV_R1_1,
             shared_suspend: bool = True, resume_shift: int = 0) -> tuple[bytes, int]:
    """Build Sleep, Suspend and Resume ending exactly at the map's TCC_Resume_Task."""
    sym = mod.SYMBOLS[osid]
    resume = sym["TCC_Resume_Task"] + resume_shift
    internal = resume - 0x400  # the private suspend routine both functions call
    sleep_len, suspend_len = 9, 10  # words, literal pools included
    sleep = resume - 4 * (sleep_len + suspend_len)
    suspend = sleep + 4 * sleep_len
    s = [PUSH, 0, 0, sleep_arg, 0, POP_LR, 0, LITERAL, LITERAL]
    s[1] = bl(sleep + 4, sym["TCT_Check_Stack"])
    s[2] = bl(sleep + 8, sym["TCT_Protect"])
    s[4] = bl(sleep + 16, internal)
    s[6] = b(sleep + 24, sym["TCT_Unprotect"])
    t = [PUSH, 0, 0, suspend_arg, 0, 0, NOP, POP_PC, LITERAL, LITERAL]
    t[1] = bl(suspend + 4, sym["TCT_Check_Stack"])
    t[2] = bl(suspend + 8, sym["TCT_Protect"])
    t[4] = bl(suspend + 16, internal if shared_suspend else internal + 0x40)
    t[5] = bl(suspend + 20, sym["TCT_Unprotect"])
    delay = sym["usbd_delay_ms"]
    return dump({
        delay: [PUSH, NOP, bl(delay + 8, sleep), POP_PC],
        sleep: s + t + [PUSH, POP_PC],
    }), sleep


class AnalyzeOsdump(unittest.TestCase):
    def find(self, image: bytes, osid: int = 49):
        return mod.find_task_sleep(osid, mod.Memory(image))[0]

    def test_finds_6_4_shape(self):
        image, sleep = os_image(49)
        self.assertEqual(self.find(image), sleep)

    def test_finds_6_2_shape(self):
        image, sleep = os_image(46)
        self.assertEqual(self.find(image, 46), sleep)

    def test_rejects_wrong_sleep_argument(self):
        image, _ = os_image(49, sleep_arg=0xE3A01001)
        self.assertIsNone(self.find(image))

    def test_rejects_when_next_is_not_suspend(self):
        image, _ = os_image(49, suspend_arg=0xE3A01002)
        self.assertIsNone(self.find(image))

    def test_rejects_unshared_suspend_routine(self):
        image, _ = os_image(49, shared_suspend=False)
        self.assertIsNone(self.find(image))

    def test_rejects_when_resume_does_not_follow(self):
        image, _ = os_image(49, resume_shift=0x10)
        self.assertIsNone(self.find(image))

    def test_rejects_truncated_dump(self):
        image, _ = os_image(49)
        with self.assertRaises(ValueError):
            mod.Memory(image[:-2])


if __name__ == "__main__":
    unittest.main()
