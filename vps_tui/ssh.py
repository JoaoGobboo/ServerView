from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Optional
import time

import asyncssh

from .config import HostConfig, SSHConfig


@dataclass
class CommandResult:
    ok: bool
    rc: int
    stdout: str
    stderr: str
    duration_ms: float
    error: Optional[str] = None


class SSHManager:
    def __init__(self, ssh_config: SSHConfig) -> None:
        self.ssh_config = ssh_config
        self._connections: dict[str, asyncssh.SSHClientConnection] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def close(self) -> None:
        for conn in self._connections.values():
            conn.close()
        self._connections.clear()

    async def _connect(self, host: HostConfig) -> asyncssh.SSHClientConnection:
        key_path = host.key_path
        known_hosts = self.ssh_config.known_hosts or None
        return await asyncssh.connect(
            host.address,
            port=host.port,
            username=host.user,
            client_keys=[key_path] if key_path else None,
            known_hosts=known_hosts,
            connect_timeout=self.ssh_config.connect_timeout_seconds,
        )

    async def _get_conn(self, host: HostConfig) -> asyncssh.SSHClientConnection:
        if host.name in self._connections:
            conn = self._connections[host.name]
            if conn and not conn.is_closed():
                return conn

        lock = self._locks.setdefault(host.name, asyncio.Lock())
        async with lock:
            conn = self._connections.get(host.name)
            if conn and not conn.is_closed():
                return conn
            conn = await self._connect(host)
            self._connections[host.name] = conn
            return conn

    async def run(self, host: HostConfig, command: str, timeout_seconds: Optional[int] = None) -> CommandResult:
        start = time.monotonic()
        timeout = timeout_seconds or self.ssh_config.command_timeout_seconds
        try:
            conn = await self._get_conn(host)
            result = await conn.run(command, check=False, timeout=timeout)
            duration_ms = (time.monotonic() - start) * 1000
            return CommandResult(
                ok=True,
                rc=result.exit_status,
                stdout=result.stdout or "",
                stderr=result.stderr or "",
                duration_ms=duration_ms,
            )
        except (asyncio.TimeoutError, asyncssh.Error, OSError) as exc:
            self._connections.pop(host.name, None)
            duration_ms = (time.monotonic() - start) * 1000
            return CommandResult(
                ok=False,
                rc=-1,
                stdout="",
                stderr="",
                duration_ms=duration_ms,
                error=str(exc),
            )

    async def upload(self, host: HostConfig, local_path: str, remote_path: str) -> None:
        conn = await self._get_conn(host)
        sftp = await conn.start_sftp_client()
        try:
            await sftp.put(local_path, remote_path)
        finally:
            sftp.exit()