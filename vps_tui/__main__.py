from __future__ import annotations

import sys
from pathlib import Path

from .app import run_app
from .config import DEFAULT_CONFIG_PATH, load_config
from .events import EventStore


def main() -> int:
    try:
        config = load_config(DEFAULT_CONFIG_PATH)
    except FileNotFoundError:
        print(f"Config not found: {DEFAULT_CONFIG_PATH}", file=sys.stderr)
        print("Copy config.example.yaml to ~/.config/vps-tui/config.yaml", file=sys.stderr)
        return 1

    events_path = Path.home() / ".local" / "state" / "vps-tui" / "events.db"
    events = EventStore(events_path)
    run_app(config, events)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
