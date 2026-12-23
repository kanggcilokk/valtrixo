"""Small JSON files in the data folder. They are not in the database on purpose: the guard has to work while
the database is down, and a backup must not depend on what it backs up."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

GUARD, BACKUP = "guard.json", "backup.json"


def read(data_dir: str | Path, name: str) -> dict[str, Any]:
    try:
        found = json.loads((Path(data_dir) / name).read_text())
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def write(data_dir: str | Path, name: str, data: dict[str, Any]) -> None:
    path = Path(data_dir) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(".part")
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)
    part.replace(path)
