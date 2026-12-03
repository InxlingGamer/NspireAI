"""Local JSON-line control client, shared by pagectl and Windows takeover."""
import json
import os
import re
import socket
from pathlib import Path
from .hostconfig import default_home
from .localfiles import read_bytes

MAX_CONTROL_METADATA_BYTES = 256


def read_port(home: Path) -> int:
    value = read_bytes(home / "bridge.port", MAX_CONTROL_METADATA_BYTES).decode("ascii").strip()
    if not re.fullmatch(r"[0-9]+", value) or not 1 <= (port := int(value)) <= 65535:
        raise ValueError("invalid bridge port")
    return port


def call(request: dict, timeout: float = 60.0, *, home: Path = None, tcp: bool = None) -> dict:
    home = home or default_home()
    tcp = os.name == "nt" if tcp is None else tcp
    request = dict(request)
    if tcp:
        address = ("127.0.0.1", read_port(home))
        token = read_bytes(home / "bridge.token", MAX_CONTROL_METADATA_BYTES).decode("ascii").strip()
        if not re.fullmatch(r"[0-9a-fA-F]{64}", token):
            raise ValueError("invalid bridge token")
        request["token"] = token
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
