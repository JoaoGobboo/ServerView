from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Awaitable, Callable, Dict, List, Optional

from .config import HostConfig, ScriptConfig
from .events import EventStore
from .models import EventRecord, ScriptRunResult
from .ssh import SSHManager
from .utils import utc_now


class ScriptManager:
    def __init__(self, ssh: SSHManager, events: EventStore) -> None:
        self.ssh = ssh
        self.events = events

    async def run_script(
        self,
        script: ScriptConfig,
        hosts: List[HostConfig],
        concurrency: int = 10,
        dry_run: bool = False,
        on_result: Optional[Callable[[ScriptRunResult], Awaitable[None]]] = None,
    ) -> Dict[str, ScriptRunResult]:
        semaphore = asyncio.Semaphore(concurrency)
        results: Dict[str, ScriptRunResult] = {}

        async def worker(host: HostConfig) -> None:
            async with semaphore:
                try:
                    result = await self._run_on_host(script, host, dry_run)
                except Exception as exc:  # defensive
                    result = ScriptRunResult(
                        host=host.name,
                        command=str(script.path),
                        rc=-1,
                        stdout="",
                        stderr=str(exc),
                    )
                    await self._log_event(host.name, script.name, "script_error", result)
                results[host.name] = result
                if on_result:
                    await on_result(result)

        tasks = [worker(host) for host in hosts]
        await asyncio.gather(*tasks, return_exceptions=True)
        return results

    async def _run_on_host(self, script: ScriptConfig, host: HostConfig, dry_run: bool) -> ScriptRunResult:
        local_path = Path(script.path)
        if not local_path.exists():
            result = ScriptRunResult(
                host=host.name,
                command=str(local_path),
                rc=-1,
                stdout="",
                stderr="script not found",
            )
            await self._log_event(host.name, script.name, "script_error", result)
            return result

        remote_path = f"/tmp/vps-tui/{script.name}.sh"
        command = remote_path
        if script.sudo:
            command = f"sudo {command}"

        if dry_run:
            result = ScriptRunResult(
                host=host.name,
                command=command,
                rc=0,
                stdout="dry-run",
                stderr="",
            )
            await self._log_event(host.name, script.name, "script_dry_run", result)
            return result

        mkdir_result = await self.ssh.run(host, "mkdir -p /tmp/vps-tui")
        if not mkdir_result.ok:
            result = ScriptRunResult(
                host=host.name,
                command="mkdir -p /tmp/vps-tui",
                rc=mkdir_result.rc,
                stdout=mkdir_result.stdout,
                stderr=mkdir_result.stderr or mkdir_result.error or "",
            )
            await self._log_event(host.name, script.name, "script_error", result)
            return result

        try:
            await self.ssh.upload(host, str(local_path), remote_path)
        except Exception as exc:
            result = ScriptRunResult(
                host=host.name,
                command=f"upload {local_path}",
                rc=-1,
                stdout="",
                stderr=str(exc),
            )
            await self._log_event(host.name, script.name, "script_error", result)
            return result

        chmod_result = await self.ssh.run(host, f"chmod +x {remote_path}")
        if not chmod_result.ok:
            result = ScriptRunResult(
                host=host.name,
                command=f"chmod +x {remote_path}",
                rc=chmod_result.rc,
                stdout=chmod_result.stdout,
                stderr=chmod_result.stderr or chmod_result.error or "",
            )
            await self._log_event(host.name, script.name, "script_error", result)
            return result

        command_result = await self.ssh.run(host, command, timeout_seconds=script.timeout_seconds)

        result = ScriptRunResult(
            host=host.name,
            command=command,
            rc=command_result.rc,
            stdout=command_result.stdout,
            stderr=command_result.stderr or command_result.error or "",
        )
        await self._log_event(host.name, script.name, "script_run", result)
        return result

    async def _log_event(self, host: str, script_name: str, event_type: str, result: ScriptRunResult) -> None:
        event = EventRecord(
            timestamp=utc_now().isoformat(),
            host=host,
            service=script_name,
            type=event_type,
            evidence=script_name,
            command=result.command,
            rc=result.rc,
            stdout=(result.stdout or "")[:4000],
            stderr=(result.stderr or "")[:4000],
        )
        await self.events.log_event(event)
