"""Local JSON-line control client, shared by pagectl and Windows takeover."""
import json
import os
import socket
from pathlib import Path
from .hostconfig import default_home


def call(request: dict, timeout: float = 60.0, *, home: Path = None, tcp: bool = None) -> dict:
    home = home or default_home()
    tcp = os.name == "nt" if tcp is None else tcp
    request = dict(request)
    if tcp:
        address = ("127.0.0.1", int((home / "bridge.port").read_text()))
        request["token"] = (home / "bridge.token").read_text().strip()
        family = socket.AF_INET
    else:
        address = str(home / "bridge.sock")
        family = socket.AF_UNIX
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        sock.connect(address)
        sock.sendall((json.dumps(request) + "\n").encode("utf-8"))
        with sock.makefile("rb") as stream:
            return json.loads(stream.readline(1048576))
