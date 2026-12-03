"""NspireAI.exe entry point.

  NspireAI.exe                       the window (and tray icon)
  nspireai-bridge.exe --bridge chatgpt   the bridge (started hidden by the window)
  nspireai-bridge.exe <script.py> ...    a bundled script (USB probe, sign-in)
"""
from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main(argv: list[str]) -> int:
    if argv == ["--ddgs-worker"]:
        from bridge.webtools import ddgs_worker
        return ddgs_worker()
    if argv[:1] == ["--bridge"]:
        from desktop.runner import bridge_mode
        bridge_mode(argv[1:])
        return 0
    from desktop.runner import script_mode
    if script_mode(argv):
        return 0
    from desktop.ui import run
    return run(argv)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
