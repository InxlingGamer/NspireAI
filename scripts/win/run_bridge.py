"""Native Windows entrypoint. Never executes the contents of an env file."""
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from bridge.bridge import DEFAULT_OPENAI_MODEL, env_file_path, read_env_file
from bridge.hostconfig import default_home
from bridge.hostlock import InstanceLock, USB_BUSY, UsbMutex
from bridge.control import call

OPENAI_API_URL = "https://api.openai.com/v1"
DESKTOP_TAKEOVER = {"NSPIREAI_NO_TAKEOVER": "1", "NSPIREAI_FORCE_TAKEOVER": "0"}
DESKTOP_OPENAI_KEYS = ("OPENAI_API_KEY", "OPENAI_MODEL", "OPENAI_BASE_URL", "OPENAI_LOG")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    desktop = argv[:1] == ["--desktop"]
    model = DEFAULT_OPENAI_MODEL
    desktop_env = {}
    values = read_env_file(env_file_path())
    if desktop:
        argv = argv[1:]
        if argv == ["openai"]:
            model = os.environ.get("OPENAI_MODEL") or DEFAULT_OPENAI_MODEL
        desktop_env = dict(DESKTOP_TAKEOVER, NSPIREAI_HOME=str(default_home()))
        changed = sorted({key.upper() for key, value in values.items()
                          if key.upper() in desktop_env and value != desktop_env[key.upper()]})
        if changed:
            print("Ignoring env file overrides of desktop settings: " + ", ".join(changed),
                  file=sys.stderr, flush=True)
        # Use only the saved desktop credentials and the OpenAI endpoint.
        values = {key: value for key, value in values.items()
                  if key.upper() not in DESKTOP_OPENAI_KEYS and key.upper() not in desktop_env}
    apply_env(values)
    os.environ.update(desktop_env)
    api_key = os.environ.pop("OPENAI_API_KEY", None)
    if desktop and argv == ["openai"] and not api_key:
        raise RuntimeError("Save an OpenAI API key in Settings first.")
    backend = argv[0] if argv else os.environ.get("NSPIRE_AI_BACKEND", "echo")
    if len(argv) > 1 or backend not in ("echo", "openai", "chatgpt"):
        print("usage: run-bridge.cmd [echo|openai|chatgpt]", file=sys.stderr)
        return 2
    home = default_home()
    try:
        lock = InstanceLock(home / "bridge.lock")
    except BlockingIOError:
        if os.environ.get("NSPIREAI_NO_TAKEOVER") == "1":
            print(USB_BUSY + "; takeover disabled", file=sys.stderr)
            return 75
        try:
            request = {"cmd": "stop"}
            if os.environ.get("NSPIREAI_FORCE_TAKEOVER") == "1":
                request["force"] = True
            reply = call(request, timeout=5, home=home, tcp=True)
            if not reply.get("ok"):
                raise RuntimeError(str(reply.get("error", "stop rejected")) +
                                   "; close the page with Esc, or set NSPIREAI_FORCE_TAKEOVER=1")
            if request.get("force"):
                print("bridge takeover forced while the page may be open", flush=True)
        except Exception as exc:
            print(f"running bridge could not be stopped safely: {exc}", file=sys.stderr)
            return 75
        deadline = time.monotonic() + 30
        while True:
            try:
                lock = InstanceLock(home / "bridge.lock")
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    print("old bridge did not release USB ownership within 30 seconds", file=sys.stderr)
                    return 75
                time.sleep(0.2)
        lock.close()
        # Allow the TI runtime to settle after takeover.
        time.sleep(8)
    else:
        lock.close()
    try:
        usb = UsbMutex()
    except BlockingIOError:
        print(USB_BUSY, file=sys.stderr)
        return 75
    # Keep USB ownership through the gate and the bridge. On Windows the
    # bridge's direct entry point can acquire the mutex again on this thread.
    with usb:
        return run_with_usb(backend, desktop, model, api_key)


def run_with_usb(backend, desktop, model, api_key):
    from bridge.winhost import require_student_closed
    require_student_closed()
    if os.environ.get("NSPIRE_SKIP_USB_GATE") != "1":
        wait = float(os.environ.get("NSPIRE_USB_WAIT_SECONDS", "0"))
        deadline = time.monotonic() + wait if wait > 0 else None
        print("waiting for a TI-Nspire CX II on USB (any port, hub or dock)...", flush=True)
        while True:
            require_student_closed()
            probe = subprocess.run([sys.executable, str(ROOT / "scripts" / "probe-nspire-usb.py"), "--json"], capture_output=True, text=True, check=False)
            import json
            if probe.returncode == 0 and any(d["product"] == 0xE022 for d in json.loads(probe.stdout)["handhelds"]):
                break
            if probe.returncode == 2:
                raise RuntimeError("USB probe failed: " + probe.stdout.strip())
            if deadline is not None and time.monotonic() >= deadline:
                print("TI-Nspire CX II handheld is not enumerated; bridge not started", file=sys.stderr)
                return 69
            time.sleep(float(os.environ.get("NSPIRE_USB_GATE_DELAY", "0.5")))
    os.environ.setdefault("NSPIRE_CLIENT_SERVICE_ID", "0x5001")
    if os.environ["NSPIRE_CLIENT_SERVICE_ID"] != "0":
        os.environ.setdefault("NSPIRE_NAVNET_INITIAL_READ_DELAY_MS", "0")
    from bridge.navnet_bridge import main as run
    if desktop and backend == "openai":
        return run(["--backend", backend, "--model", model, "--base-url", OPENAI_API_URL], api_key=api_key)
    return run(["--backend", backend], api_key=api_key)


def apply_env(values):
    for key, value in values.items():
        try:
            os.environ[key] = value
        except (OSError, ValueError):
            print(f"ignoring invalid environment value for {key}", file=sys.stderr)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(2)
