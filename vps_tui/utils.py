from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import os


def expand_path(path: str | None) -> str | None:
    if not path:
        return path
    return str(Path(os.path.expandvars(path)).expanduser())


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def format_ts(value: datetime | None) -> str:
    if not value:
        return "-"
    return value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")