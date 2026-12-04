#!/usr/bin/env python3
r"""Talk to a running bridge's control socket.

  pagectl.py status
  pagectl.py stop                 stop the host bridge after closing the page
  pagectl.py stop --force         stop even if the page is open or silent
  pagectl.py type 'hello\n'      C escapes: \n Enter, \b Del, \e Esc,
                                 \x0b scroll up, \x0c scroll down, \x0e think,
                                 \x0f keyboard, \x10 menu, \x11 chats
  pagectl.py dump out.png        the page's real framebuffer
  pagectl.py block 240           send a synthetic image block (throughput)
"""
import json
import os
import socket
import sys
from pathlib import Path


# Direct invocation adds scripts/ to sys.path; include the repository too.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bridge.control import call


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2
    command = argv[1]
    if command == "stop" and argv[2:] == ["--force"]:
        reply = call({"cmd": "stop", "force": True})
    elif command in ("status", "stop") and len(argv) == 2:
        reply = call({"cmd": command})
    elif command == "type" and len(argv) == 3:
        text = argv[2].replace("\\e", "\x1b").encode("latin-1").decode("unicode_escape")
        reply = call({"cmd": "inject", "data": text})
    elif command == "dump" and len(argv) == 3:
        reply = call({"cmd": "dump", "path": str(Path(argv[2]).resolve())})
    elif command == "block" and len(argv) == 3:
        reply = call({"cmd": "block", "height": int(argv[2])})
    else:
        print(__doc__)
        return 2
    print(json.dumps(reply))
    if not reply.get("ok") and reply.get("error"):
        print(reply["error"], file=sys.stderr)
    return 0 if reply.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
