#!/usr/bin/env python3
"""Fail when the page calls an OS function missing from an OS symbol map.

Ndless resolves syscalls by number at run time; one that the OS map does not
define jumps into nowhere and takes the OS down (TI_NN_GetConnMaxPktSize did,
on 2026-09-29).  Source-level check: every TI_NN_*/TCT_*/TCC_*/touchpad_*
call in the given C files must be in the map of every supported OS
(CX II CAS 6.2.0.333 and 6.4.0.74).
Also check the callback's direct Read/Write/interrupt entry addresses against
those maps; the runtime instruction-word checks remain mandatory.

The maps come from the Ndless checkout: $NDLESS_ROOT, else .deps/ndless,
else %LOCALAPPDATA%/NspireAI/ndless (where scripts/win/build-calc.sh puts it).
"""
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OS_VERSIONS = ("6.2.0.333", "6.4.0.74")
IDC_DIR = "ndless/src/tools/MakeSyscalls/idc"
# SDK names that map onto differently named OS functions.
ALIASES = {
    "TI_NN_StartService": "TI_NN_SS_StartService",
    "TI_NN_StopService": "TI_NN_SS_StopService",
}
# libndls wrappers around a mapped OS function.
WRAPPERS = {"touchpad_scan": "touchpad_read"}
# Macros of this project that hold a private address, checked elsewhere.
IGNORED = {"TCC_TASK_SLEEP", "TCC_CREATE_TASK"}
# Both map styles: MakeName(0X1000A9F0, "x") and MakeName\t(0x1000a9f0,  "x").
MAKENAME = re.compile(r'MakeName\s*\(\s*0[xX][0-9A-Fa-f]+\s*,\s*"([^"]+)"\s*\)')
MAP_ADDRESS = re.compile(r'MakeName\s*\(\s*(0[xX][0-9A-Fa-f]+)\s*,\s*"([^"]+)"\s*\)')
CALLBACK_OS_IDS = {"6.2.0.333": "CX2_CAS_6_2_0_333_OSID",
                   "6.4.0.74": "CX2_CAS_6_4_0_74_OSID"}
CALLBACK_TARGETS = {"read_addr": "TI_NN_Read", "write_addr": "TI_NN_Write",
                    "interrupts_addr": "TCT_Local_Control_Interrupts"}


def ndless_root() -> Path:
    candidates = [os.environ.get("NDLESS_ROOT"), ROOT / ".deps/ndless"]
    if os.environ.get("LOCALAPPDATA"):
        candidates.append(Path(os.environ["LOCALAPPDATA"]) / "NspireAI/ndless")
    for c in candidates:
        if c and (Path(c) / IDC_DIR).is_dir():
            return Path(c)
    raise SystemExit("FAIL: Ndless checkout not found (set NDLESS_ROOT)")


def main(paths: list[str]) -> int:
    idc_dir = ndless_root() / IDC_DIR
    maps = {v: set(MAKENAME.findall((idc_dir / f"OS_cascx2-{v}.idc").read_text())) for v in OS_VERSIONS}
    addresses = {
        v: {(name, int(addr, 16)) for addr, name in MAP_ADDRESS.findall(
            (idc_dir / f"OS_cascx2-{v}.idc").read_text())}
        for v in OS_VERSIONS
    }
    failed = False
    for path in paths:
        text = Path(path).read_text()
        text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
        if "resolve_callback_abi" in text:
            resolver = text.split("static void resolve_callback_abi(void)", 1)[1]
            for version, os_id in CALLBACK_OS_IDS.items():
                case = re.search(r"case\s+" + os_id + r"\s*:(.*?)\bbreak;", resolver, re.S)
                for variable, target in CALLBACK_TARGETS.items():
                    value = re.search(r"\b" + variable + r"\s*=\s*(0[xX][0-9A-Fa-f]+)u?\s*;",
                                      case[1] if case else "")
                    if not value or (target, int(value[1], 16)) not in addresses[version]:
                        print(f"FAIL: {path}: direct {target} address disagrees with OS {version} map")
                        failed = True
        for name in sorted(set(re.findall(r"\b((?:TI_NN|TCT|TCC|touchpad)_\w+)\s*\(", text))):
            if name in IGNORED:
                continue
            target = WRAPPERS.get(name, ALIASES.get(name, name))
            for version, known in maps.items():
                if target not in known:
                    print(f"FAIL: {path}: {name} is not in the OS {version} symbol map")
                    failed = True
    if not failed:
        print("PASS: every OS call used by " + ", ".join(paths)
              + " is in the " + " and ".join(OS_VERSIONS) + " maps")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:] or [str(ROOT / "src/page/page.c")]))
