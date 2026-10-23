from __future__ import annotations

import os
import sys
from pathlib import Path


def default_home() -> Path:
    override = os.environ.get("NSPIREAI_HOME")
    if override:
        return Path(override).expanduser()
    if sys.platform == "win32":
        base = Path(os.environ["APPDATA"]) if os.environ.get("APPDATA") else Path.home() / "AppData" / "Roaming"
        return base / "NspireAI"
    return Path.home() / ".config" / "nspireai"
