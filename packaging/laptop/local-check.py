"""Bound the existing pagectl client; never imports or starts the USB bridge."""
import json
from pathlib import Path
import subprocess
import sys

command = sys.argv[1]
assert command in ('status', 'stop')
try:
    result = subprocess.run(
        [sys.executable, str(Path(__file__).resolve().parents[1] / 'scripts' / 'pagectl.py'), command],
        capture_output=True, text=True, timeout=5,
    )
    reply = json.loads(result.stdout)
except (OSError, ValueError, subprocess.TimeoutExpired):
    reply = {'ok': False, 'unreachable': True}
print(json.dumps(reply))
