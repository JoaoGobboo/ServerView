from __future__ import annotations

import asyncio
from dataclasses import asdict
from pathlib import Path
import sqlite3
from typing import List

from .models import EventRecord


class EventStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock = asyncio.Lock()
        self._initialized = False

    async def init(self) -> None:
        if self._initialized:
            return
        await asyncio.to_thread(self._init_sync)
        self._initialized = True

    def _init_sync(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    host TEXT NOT NULL,
                    service TEXT NOT NULL,
                    type TEXT NOT NULL,
                    evidence TEXT NOT NULL,
                    command TEXT NOT NULL,
                    rc INTEGER NOT NULL,
                    stdout TEXT NOT NULL,
                    stderr TEXT NOT NULL
                )
                """
            )
            conn.commit()

    async def log_event(self, event: EventRecord) -> None:
        await self.init()
        async with self._lock:
            await asyncio.to_thread(self._insert_sync, event)

    def _insert_sync(self, event: EventRecord) -> None:
        with sqlite3.connect(self.path) as conn:
            conn.execute(
                """
                INSERT INTO events (timestamp, host, service, type, evidence, command, rc, stdout, stderr)
                VALUES (:timestamp, :host, :service, :type, :evidence, :command, :rc, :stdout, :stderr)
                """,
                asdict(event),
            )
            conn.commit()

    async def list_recent(self, limit: int = 200) -> List[EventRecord]:
        await self.init()
        async with self._lock:
            return await asyncio.to_thread(self._list_sync, limit)

    def _list_sync(self, limit: int) -> List[EventRecord]:
        with sqlite3.connect(self.path) as conn:
            rows = conn.execute(
                """
                SELECT timestamp, host, service, type, evidence, command, rc, stdout, stderr
                FROM events
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [EventRecord(*row) for row in rows]