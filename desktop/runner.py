"""Console-side modes of the app (nspireai-bridge.exe when frozen).

  --bridge chatgpt        run scripts/win/run_bridge.py exactly as
                          "run-bridge.cmd chatgpt" ran it (same file, run as
                          __main__, same arguments, same exit codes)
  <bundled script.py> ... run a bundled script as __main__; run_bridge.py's
                          USB probe calls "sys.executable probe-nspire-usb.py
                          --json", and sys.executable is this runner when frozen

Cancelling a start: while the bridge waits for USB, the app may write
<home>/.cancel-start-<pid>. run_bridge.py imports bridge.navnet_bridge (the
module that takes the USB lock and opens the TI helper) only after the USB
wait. An import hook on that module and the cancel watcher share one lock:
either the watcher exits first (nothing has been opened, no lock is held),
or the import has passed the hook and the watcher never exits. There is no
moment where both can happen.
"""
from __future__ import annotations

import importlib.abc
import os
from pathlib import Path
import runpy
import sys
import threading

ROOT = Path(__file__).resolve().parents[1]
BRIDGE_SCRIPT = ROOT / "scripts" / "win" / "run_bridge.py"
GATE_MODULE = "bridge.navnet_bridge"
APP_FLAGS = {"NSPIREAI_NO_TAKEOVER": "1", "NSPIREAI_FORCE_TAKEOVER": "0"}


class StartGate(importlib.abc.MetaPathFinder):
    """Marks the end of the USB wait, atomically with respect to cancelling."""

    def __init__(self):
        self.lock = threading.Lock()
        self.passed = False

    def find_spec(self, name, path=None, target=None):
        if name == GATE_MODULE and not self.passed:
            with self.lock:
                self.passed = True
        return None  # the normal importers load it

    def cancel(self) -> bool:
        """Exit the process if the bridge has not got past the USB wait. Never returns True."""
        with self.lock:
            if self.passed or GATE_MODULE in sys.modules:
                return False
            print("start cancelled from the app while waiting for USB (nothing was opened)", flush=True)
            os._exit(0)
        return True  # only reached when os._exit is replaced in tests


def run_script(path: Path, args: list[str]) -> None:
    sys.argv = [str(path), *args]
    runpy.run_path(str(path), run_name="__main__")


def _watch_cancel(home: Path, gate: StartGate, stop: threading.Event | None = None) -> None:
    flag = home / f".cancel-start-{os.getpid()}"
    stop = stop or threading.Event()
    while not stop.wait(0.25):
        if gate.passed:
            return  # past the USB wait: only the control "stop" may end it now
        if flag.exists():
            gate.cancel()
            return


def bridge_mode(args: list[str]) -> None:
    from bridge.bridge import env_file_path, read_env_file
    from bridge.hostconfig import default_home
    # run_bridge.py loads the env file over the environment; the app's takeover
    # flags must win, so an env file that sets them is refused.
    env = read_env_file(env_file_path())
    for key, value in APP_FLAGS.items():
        if key in env and env[key] != value:
            print(f"{key}={env[key]} in {env_file_path()} is not allowed with NspireAI.exe "
                  f"(it must be {value}); remove that line and start again.", file=sys.stderr, flush=True)
            raise SystemExit(2)
    os.environ.update(APP_FLAGS)
    gate = StartGate()
    sys.meta_path.insert(0, gate)
    threading.Thread(target=_watch_cancel, args=(default_home(), gate), daemon=True,
                     name="cancel-watch").start()
    run_script(BRIDGE_SCRIPT, args)


def script_mode(argv: list[str]) -> bool:
    """Run argv[0] if it is a bundled .py script; False if it is not one."""
    if not argv or not argv[0].lower().endswith(".py"):
        return False
    path = Path(argv[0]).resolve()
    if not path.is_file() or not path.is_relative_to(ROOT.resolve()):
        print(f"not a bundled script: {argv[0]}", file=sys.stderr)
        raise SystemExit(2)
    run_script(path, argv[1:])
    return True
