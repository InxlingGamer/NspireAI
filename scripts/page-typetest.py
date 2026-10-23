"""Type text into the open page one character at a time via the bridge.

usage: page-typetest.py <label> <text> [dump_every]
Stops as soon as the page stops answering (no PONG telemetry for > 4 s).
"""
import sys, time
from pathlib import Path
REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from bridge.control import call

label, text = sys.argv[1], sys.argv[2]
every = int(sys.argv[3]) if len(sys.argv) > 3 else 10
out = REPO / "var" / "typetest"
out.mkdir(parents=True, exist_ok=True)


def alive():
    s = call({"cmd": "status"})
    return s.get("page_state") == "open" and (s.get("telemetry_age") or 99) < 4, s


ok, s = alive()
if not ok:
    sys.exit(f"page not open: {s}")
for n, ch in enumerate(text, 1):
    call({"cmd": "inject", "data": ch})
    time.sleep(0.6)
    ok, s = alive()
    if not ok:
        time.sleep(3)
        ok, s = alive()
        if not ok:
            print(f"{label}: PAGE STOPPED after char {n} ({text[:n]!r}) status={s}", flush=True)
            sys.exit(1)
    if n % every == 0 or n == len(text):
        call({"cmd": "dump", "path": str(out / f"{label}-{n:03d}.png")})
        print(f"{label}: {n} chars ok, telemetry {s.get('telemetry')}", flush=True)
print(f"{label}: DONE {len(text)} chars, page alive", flush=True)
