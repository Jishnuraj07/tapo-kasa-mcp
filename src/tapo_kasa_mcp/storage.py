"""Small JSON state files (device cache, scenes) under ~/.tapo-kasa-mcp.

The home folder is used instead of AppData on purpose: on Windows, apps
packaged as MSIX get a private, virtualized AppData, so a folder written there
by the MCP host would not be the one the user's own terminal sees.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any


def state_dir() -> Path:
    path = Path(os.environ.get("TAPO_KASA_MCP_HOME") or Path.home() / ".tapo-kasa-mcp")
    path.mkdir(parents=True, exist_ok=True)
    return path


def load_json(name: str, default: Any) -> Any:
    path = state_dir() / name
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except (OSError, ValueError):
        return default


def save_json(name: str, data: Any) -> None:
    path = state_dir() / name
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, sort_keys=True)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
