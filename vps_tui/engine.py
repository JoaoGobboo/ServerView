from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .collectors import collect_connections, collect_host_load, collect_service_checks
from .config import Config, HostConfig, ServiceConfig
from .events import EventStore
from .models import (
    CheckResult,
    ConnectionRow,
    EventRecord,
    HostState,
    ServiceState,
    ServiceStatus,
)
from .ssh import CommandResult, SSHManager
from .utils import utc_now


@dataclass
class RemediationState:
    consecutive_failures: int = 0
    last_action_ts: Optional[datetime] = None
    last_action_type: Optional[str] = None
    actions: List[datetime] = field(default_factory=list)
    auto_disabled: bool = False


class Engine:
    def __init__(self, config: Config, ssh: SSHManager, events: EventStore) -> None:
        self.config = config
        self.ssh = ssh
        self.events = events
        self._remediation: Dict[str, RemediationState] = {}
        self._semaphore = asyncio.Semaphore(10)

    def _service_key(self, service: ServiceConfig) -> str:
        return f"{service.host}:{service.name}"

    def _get_host(self, name: str) -> HostConfig:
        host_map = self.config.host_map()
        return host_map[name]

    def _get_remediation(self, service: ServiceConfig) -> RemediationState:
        key = self._service_key(service)
        if key not in self._remediation:
            self._remediation[key] = RemediationState()
        return self._remediation[key]

    async def poll_host_statuses(self) -> Dict[str, HostState]:
        results: Dict[str, HostState] = {}

        async def worker(host: HostConfig) -> None:
            async with self._semaphore:
                ok, load, err, rtt = await collect_host_load(self.ssh, host)
                results[host.name] = HostState(
                    name=host.name,
                    online=ok,
                    load=load,
                    error=err,
                    rtt_ms=rtt,
                    last_check=utc_now(),
                )

        tasks = [worker(host) for host in self.config.hosts]
        await asyncio.gather(*tasks, return_exceptions=True)
        return results

    async def poll_services(self) -> Dict[str, ServiceState]:
        results: Dict[str, ServiceState] = {}

        async def worker(service: ServiceConfig) -> None:
            async with self._semaphore:
                try:
                    state = await self._collect_service_state(service)
                except Exception as exc:  # defensive
                    state = ServiceState(
                        name=service.name,
                        host=service.host,
                        kind=service.kind,
                        status=ServiceStatus.NEEDS_ATTENTION,
                        evidence=[f"collector error: {exc}"],
                        last_check=utc_now(),
                    )
                results[self._service_key(service)] = state

        tasks = [worker(service) for service in self.config.services]
        await asyncio.gather(*tasks, return_exceptions=True)
        return results

    async def poll_connections(self, host_name: str) -> Tuple[List[ConnectionRow], str | None]:
        host = self._get_host(host_name)
        async with self._semaphore:
            result = await collect_connections(self.ssh, host)
        return result.rows, result.error

    async def _collect_service_state(self, service: ServiceConfig) -> ServiceState:
        host = self._get_host(service.host)
        checks = await collect_service_checks(self.ssh, host, service)
        status, evidence = self._evaluate_checks(checks)
        remediation_state = self._get_remediation(service)

        if status == ServiceStatus.DOWN:
            remediation_state.consecutive_failures += 1
        else:
            remediation_state.consecutive_failures = 0

        last_action = remediation_state.last_action_ts
        last_action_type = remediation_state.last_action_type

        if service.remediation and status == ServiceStatus.DOWN:
            action_result = await self._maybe_auto_remediate(service, remediation_state, evidence)
            if action_result:
                last_action, last_action_type = action_result

        if remediation_state.auto_disabled and status != ServiceStatus.OK:
            status = ServiceStatus.NEEDS_ATTENTION
            evidence.append("circuit breaker")

        return ServiceState(
            name=service.name,
            host=service.host,
            kind=service.kind,
            status=status,
            evidence=evidence,
            checks=checks,
            last_check=utc_now(),
            last_action=last_action,
            last_action_type=last_action_type,
            consecutive_failures=remediation_state.consecutive_failures,
        )

    def _evaluate_checks(self, checks: List[CheckResult]) -> Tuple[ServiceStatus, List[str]]:
        status = ServiceStatus.OK
        evidence: List[str] = []
        for check in checks:
            if check.status == ServiceStatus.DOWN:
                status = ServiceStatus.DOWN
                evidence.append(f"{check.kind}: {check.message}")
            elif check.status == ServiceStatus.DEGRADED and status != ServiceStatus.DOWN:
                status = ServiceStatus.DEGRADED
                evidence.append(f"{check.kind}: {check.message}")
        if not evidence:
            evidence.append("ok")
        return status, evidence

    async def _maybe_auto_remediate(
        self,
        service: ServiceConfig,
        state: RemediationState,
        evidence: List[str],
    ) -> Optional[Tuple[datetime, str]]:
        remediation = service.remediation
        if not remediation:
            return None
        if state.auto_disabled:
            return None

        now = utc_now()
        if state.consecutive_failures < remediation.failure_threshold:
            return None

        if state.last_action_ts and (now - state.last_action_ts).total_seconds() < remediation.cooldown_seconds:
            return None

        self._prune_actions(state, now)
        if len(state.actions) >= remediation.max_actions_per_hour:
            state.auto_disabled = True
            evidence.append("max actions per hour exceeded")
            return None

        command, result = await self._execute_remediation(service, evidence, "auto_remediation")
        state.last_action_ts = now
        state.last_action_type = remediation.kind
        state.actions.append(now)
        if not result.ok:
            evidence.append(f"remediation failed: {result.error}")
        return now, remediation.kind

    def _prune_actions(self, state: RemediationState, now: datetime) -> None:
        cutoff = now - timedelta(hours=1)
        state.actions = [ts for ts in state.actions if ts >= cutoff]

    async def manual_remediate(self, service: ServiceConfig) -> Tuple[bool, str]:
        command, result = await self._execute_remediation(service, ["manual"], "manual_remediation")
        state = self._get_remediation(service)
        state.last_action_ts = utc_now()
        state.last_action_type = "manual"
        state.consecutive_failures = 0
        state.auto_disabled = False
        return result.ok, result.error or ""

    async def reset_circuit_breaker(self, service: ServiceConfig) -> None:
        state = self._get_remediation(service)
        state.auto_disabled = False
        state.consecutive_failures = 0
        state.actions.clear()

    async def _execute_remediation(
        self,
        service: ServiceConfig,
        evidence: List[str],
        action_type: str,
    ) -> Tuple[str, CommandResult]:
        remediation = service.remediation
        if remediation:
            if remediation.kind == "docker_restart":
                command = f"docker restart {service.selector.get('name', '')}"
                return command, await self._execute_action(service, command, action_type, evidence)
            if remediation.kind == "systemd_restart":
                command = f"sudo systemctl restart {service.selector.get('name', '')}"
                return command, await self._execute_action(service, command, action_type, evidence)
            if remediation.kind == "script":
                return await self._execute_script_remediation(service, remediation, evidence, action_type)

        command = self._default_remediation_command(service)
        if not command:
            result = CommandResult(
                ok=False,
                rc=-1,
                stdout="",
                stderr="",
                duration_ms=0,
                error="no remediation command",
            )
            await self._log_event(service, command, action_type, evidence, result)
            return command, result
        return command, await self._execute_action(service, command, action_type, evidence)

    def _default_remediation_command(self, service: ServiceConfig) -> str:
        selector = str(service.selector.get("name", ""))
        if service.kind == "docker_container":
            return f"docker restart {selector}"
        if service.kind == "systemd_unit":
            return f"sudo systemctl restart {selector}"
        return ""

    async def _execute_script_remediation(
        self,
        service: ServiceConfig,
        remediation,
        evidence: List[str],
        action_type: str,
    ) -> Tuple[str, CommandResult]:
        host = self._get_host(service.host)
        script_path = remediation.script_path
        use_sudo = False

        if remediation.script_name:
            for script in self.config.scripts:
                if script.name == remediation.script_name:
                    script_path = script.path
                    use_sudo = script.sudo
                    break

        if not script_path:
            result = CommandResult(
                ok=False,
                rc=-1,
                stdout="",
                stderr="",
                duration_ms=0,
                error="missing script path",
            )
            await self._log_event(service, "script", action_type, evidence, result)
            return "", result

        local_path = Path(script_path)
        if local_path.exists():
            remote_path = f"/tmp/vps-tui/remediate-{service.name}.sh"
            await self.ssh.run(host, "mkdir -p /tmp/vps-tui")
            await self.ssh.upload(host, str(local_path), remote_path)
            await self.ssh.run(host, f"chmod +x {remote_path}")
            command = remote_path
        else:
            command = script_path

        if use_sudo:
            command = f"sudo {command}"
        result = await self._execute_action(service, command, action_type, evidence)
        return command, result

    async def _execute_action(
        self,
        service: ServiceConfig,
        command: str,
        action_type: str,
        evidence: List[str],
    ) -> CommandResult:
        if not command:
            result = CommandResult(
                ok=False,
                rc=-1,
                stdout="",
                stderr="",
                duration_ms=0,
                error="empty command",
            )
            await self._log_event(service, command, action_type, evidence, result)
            return result
        host = self._get_host(service.host)
        result = await self.ssh.run(host, command)
        await self._log_event(service, command, action_type, evidence, result)
        return result

    async def _log_event(
        self,
        service: ServiceConfig,
        command: str,
        action_type: str,
        evidence: List[str],
        result: CommandResult,
    ) -> None:
        event = EventRecord(
            timestamp=utc_now().isoformat(),
            host=service.host,
            service=service.name,
            type=action_type,
            evidence="; ".join(evidence)[:500],
            command=command,
            rc=result.rc,
            stdout=(result.stdout or "")[:4000],
            stderr=(result.stderr or result.error or "")[:4000],
        )
        await self.events.log_event(event)
