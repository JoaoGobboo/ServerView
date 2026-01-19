from __future__ import annotations

from dataclasses import dataclass
from typing import List, Tuple
import re

from .config import HostConfig, ServiceCheck, ServiceConfig
from .models import CheckResult, ConnectionRow, ServiceStatus
from .ssh import SSHManager


@dataclass
class ConnectionsResult:
    rows: List[ConnectionRow]
    error: str | None = None


async def collect_host_load(ssh: SSHManager, host: HostConfig) -> tuple[bool, str | None, str | None, float | None]:
    result = await ssh.run(host, "cat /proc/loadavg")
    if not result.ok:
        return False, None, result.error or "ssh error", None
    load = result.stdout.strip().split()[:3]
    load_str = " ".join(load) if load else None
    return True, load_str, None, result.duration_ms


async def check_docker_container(ssh: SSHManager, host: HostConfig, name: str) -> CheckResult:
    cmd = "docker inspect --format '{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}' " + name
    result = await ssh.run(host, cmd)
    if not result.ok:
        return CheckResult("docker", ServiceStatus.DOWN, f"docker inspect failed: {result.error}")
    output = result.stdout.strip()
    if not output:
        return CheckResult("docker", ServiceStatus.DOWN, "container not found")
    parts = output.split()
    status = parts[0]
    health = parts[1] if len(parts) > 1 else ""
    if status != "running":
        return CheckResult("docker", ServiceStatus.DOWN, f"container {status}")
    if health and health not in {"healthy", ""}:
        return CheckResult("docker", ServiceStatus.DEGRADED, f"health {health}")
    return CheckResult("docker", ServiceStatus.OK, "running")


async def check_systemd_unit(ssh: SSHManager, host: HostConfig, unit: str) -> CheckResult:
    active = await ssh.run(host, f"systemctl is-active {unit}")
    if not active.ok:
        return CheckResult("systemd", ServiceStatus.DOWN, f"systemctl failed: {active.error}")
    state = active.stdout.strip()
    details = await ssh.run(host, f"systemctl show {unit} -p ActiveState -p SubState -p ExecMainStatus")
    detail_text = details.stdout.strip() if details.ok else ""
    if state != "active":
        return CheckResult("systemd", ServiceStatus.DOWN, f"{state} {detail_text}")
    return CheckResult("systemd", ServiceStatus.OK, detail_text or "active")


async def check_port(ssh: SSHManager, host: HostConfig, port: int) -> CheckResult:
    cmd = f"ss -H -lntp 'sport = :{port}'"
    result = await ssh.run(host, cmd)
    if not result.ok:
        return CheckResult("port", ServiceStatus.DOWN, f"ss failed: {result.error}")
    if not result.stdout.strip():
        return CheckResult("port", ServiceStatus.DOWN, f"port {port} not listening")
    return CheckResult("port", ServiceStatus.OK, f"port {port} listening")


async def check_http(ssh: SSHManager, host: HostConfig, check: ServiceCheck) -> CheckResult:
    url = check.url or ""
    expect = check.expect_status or 200
    cmd = f"curl -fsS -o /dev/null -w 'code=%{{http_code}} time=%{{time_total}}\\n' {url}"
    result = await ssh.run(host, cmd)
    if not result.ok:
        return CheckResult("http", ServiceStatus.DOWN, f"curl failed: {result.error}")
    if result.rc != 0:
        return CheckResult("http", ServiceStatus.DOWN, f"curl rc={result.rc}")
    match = re.search(r"code=(\d+)\s+time=([0-9.]+)", result.stdout)
    if not match:
        return CheckResult("http", ServiceStatus.DOWN, "invalid curl output")
    code = int(match.group(1))
    latency = float(match.group(2))
    if code != expect:
        return CheckResult("http", ServiceStatus.DOWN, f"status {code} (expected {expect})")
    if check.latency_warn_seconds and latency > check.latency_warn_seconds:
        return CheckResult("http", ServiceStatus.DEGRADED, f"latency {latency:.2f}s")
    return CheckResult("http", ServiceStatus.OK, f"{code} {latency:.2f}s")


async def check_requests(ssh: SSHManager, host: HostConfig, check: ServiceCheck) -> CheckResult:
    mode = check.mode or "tcp_connections"
    if mode == "tcp_connections":
        port = check.port
        if port is None:
            return CheckResult("requests", ServiceStatus.DOWN, "missing port")
        active_cmd = f"ss -Htan sport = :{port} | wc -l"
        syn_cmd = f"ss -Htan state syn-recv sport = :{port} | wc -l"
        active = await ssh.run(host, active_cmd)
        syn = await ssh.run(host, syn_cmd)
        if not active.ok or not syn.ok:
            err = active.error or syn.error or "ssh error"
            return CheckResult("requests", ServiceStatus.DOWN, f"ss failed: {err}")
        try:
            active_count = int(active.stdout.strip() or 0)
            syn_count = int(syn.stdout.strip() or 0)
        except ValueError:
            return CheckResult("requests", ServiceStatus.DOWN, "invalid ss output")
        warn_active = check.active_warn or 0
        warn_syn = check.syn_recv_warn or 0
        if (warn_active and active_count > warn_active) or (warn_syn and syn_count > warn_syn):
            return CheckResult(
                "requests",
                ServiceStatus.DEGRADED,
                f"active={active_count} syn={syn_count}",
            )
        return CheckResult("requests", ServiceStatus.OK, f"active={active_count} syn={syn_count}")

    if mode == "log_count":
        if not check.log_path or not check.log_pattern:
            return CheckResult("requests", ServiceStatus.DOWN, "missing log_path/log_pattern")
        cmd = f"grep -c '{check.log_pattern}' {check.log_path}"
        result = await ssh.run(host, cmd)
        if not result.ok:
            return CheckResult("requests", ServiceStatus.DOWN, f"grep failed: {result.error}")
        try:
            count = int(result.stdout.strip() or 0)
        except ValueError:
            return CheckResult("requests", ServiceStatus.DOWN, "invalid grep output")
        warn = check.active_warn or 0
        if warn and count > warn:
            return CheckResult("requests", ServiceStatus.DEGRADED, f"count={count}")
        return CheckResult("requests", ServiceStatus.OK, f"count={count}")

    return CheckResult("requests", ServiceStatus.DOWN, f"unsupported mode {mode}")


async def collect_service_checks(
    ssh: SSHManager,
    host: HostConfig,
    service: ServiceConfig,
) -> List[CheckResult]:
    results: List[CheckResult] = []

    if service.kind == "docker_container":
        name = str(service.selector.get("name", ""))
        results.append(await check_docker_container(ssh, host, name))
    elif service.kind == "systemd_unit":
        unit = str(service.selector.get("name", ""))
        results.append(await check_systemd_unit(ssh, host, unit))
    else:
        results.append(CheckResult("service", ServiceStatus.DOWN, f"unsupported kind {service.kind}"))

    for check in service.checks:
        if check.kind == "port":
            if check.port is None:
                results.append(CheckResult("port", ServiceStatus.DOWN, "missing port"))
            else:
                results.append(await check_port(ssh, host, check.port))
        elif check.kind == "http":
            results.append(await check_http(ssh, host, check))
        elif check.kind == "requests":
            results.append(await check_requests(ssh, host, check))
        else:
            results.append(CheckResult(check.kind, ServiceStatus.DOWN, "unsupported check"))

    return results


async def collect_connections(ssh: SSHManager, host: HostConfig) -> ConnectionsResult:
    result = await ssh.run(host, "ss -Htanp")
    if not result.ok:
        return ConnectionsResult(rows=[], error=result.error or "ssh error")
    rows: List[ConnectionRow] = []
    for line in result.stdout.splitlines():
        parts = line.split()
        if len(parts) < 5:
            continue
        state = parts[0]
        local = parts[3]
        peer = parts[4]
        process = " ".join(parts[5:]) if len(parts) > 5 else ""
        rows.append(
            ConnectionRow(
                source=local,
                destination=peer,
                proto="tcp",
                state=state,
                process=process,
            )
        )
    return ConnectionsResult(rows=rows)