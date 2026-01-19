from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional
import os
import yaml

from .utils import expand_path


@dataclass
class SSHConfig:
    connect_timeout_seconds: int = 8
    command_timeout_seconds: int = 15
    known_hosts: Optional[str] = "~/.ssh/known_hosts"


@dataclass
class HostConfig:
    name: str
    address: str
    port: int = 22
    user: str = "root"
    key_path: Optional[str] = None
    tags: List[str] = field(default_factory=list)


@dataclass
class ServiceCheck:
    kind: str
    port: Optional[int] = None
    url: Optional[str] = None
    expect_status: Optional[int] = None
    latency_warn_seconds: Optional[float] = None
    mode: Optional[str] = None
    active_warn: Optional[int] = None
    syn_recv_warn: Optional[int] = None
    log_path: Optional[str] = None
    log_pattern: Optional[str] = None


@dataclass
class RemediationConfig:
    kind: str
    failure_threshold: int = 3
    cooldown_seconds: int = 120
    max_actions_per_hour: int = 3
    script_path: Optional[str] = None
    script_name: Optional[str] = None


@dataclass
class ServiceConfig:
    name: str
    host: str
    kind: str
    selector: Dict[str, Any] = field(default_factory=dict)
    checks: List[ServiceCheck] = field(default_factory=list)
    remediation: Optional[RemediationConfig] = None


@dataclass
class ScriptConfig:
    name: str
    description: str = ""
    path: str = ""
    scope_tags: List[str] = field(default_factory=list)
    sudo: bool = False
    confirm_required: bool = True
    timeout_seconds: int = 300


@dataclass
class Config:
    poll_interval_seconds: int = 10
    connections_poll_interval_seconds: int = 2
    ssh: SSHConfig = field(default_factory=SSHConfig)
    hosts: List[HostConfig] = field(default_factory=list)
    services: List[ServiceConfig] = field(default_factory=list)
    scripts: List[ScriptConfig] = field(default_factory=list)

    def host_map(self) -> Dict[str, HostConfig]:
        return {host.name: host for host in self.hosts}


DEFAULT_CONFIG_PATH = Path.home() / ".config" / "vps-tui" / "config.yaml"


def _parse_ssh(raw: Dict[str, Any]) -> SSHConfig:
    return SSHConfig(
        connect_timeout_seconds=int(raw.get("connect_timeout_seconds", 8)),
        command_timeout_seconds=int(raw.get("command_timeout_seconds", 15)),
        known_hosts=raw.get("known_hosts", "~/.ssh/known_hosts"),
    )


def _parse_hosts(raw: List[Dict[str, Any]]) -> List[HostConfig]:
    hosts: List[HostConfig] = []
    for item in raw:
        hosts.append(
            HostConfig(
                name=str(item["name"]),
                address=str(item["address"]),
                port=int(item.get("port", 22)),
                user=str(item.get("user", "root")),
                key_path=item.get("key_path"),
                tags=list(item.get("tags", [])),
            )
        )
    return hosts


def _parse_checks(raw: List[Dict[str, Any]]) -> List[ServiceCheck]:
    checks: List[ServiceCheck] = []
    for item in raw:
        checks.append(
            ServiceCheck(
                kind=str(item["kind"]),
                port=item.get("port"),
                url=item.get("url"),
                expect_status=item.get("expect_status"),
                latency_warn_seconds=item.get("latency_warn_seconds"),
                mode=item.get("mode"),
                active_warn=item.get("active_warn"),
                syn_recv_warn=item.get("syn_recv_warn"),
                log_path=item.get("log_path"),
                log_pattern=item.get("log_pattern"),
            )
        )
    return checks


def _parse_remediation(raw: Dict[str, Any] | None) -> Optional[RemediationConfig]:
    if not raw:
        return None
    return RemediationConfig(
        kind=str(raw["kind"]),
        failure_threshold=int(raw.get("failure_threshold", 3)),
        cooldown_seconds=int(raw.get("cooldown_seconds", 120)),
        max_actions_per_hour=int(raw.get("max_actions_per_hour", 3)),
        script_path=raw.get("script_path"),
        script_name=raw.get("script_name"),
    )


def _parse_services(raw: List[Dict[str, Any]]) -> List[ServiceConfig]:
    services: List[ServiceConfig] = []
    for item in raw:
        services.append(
            ServiceConfig(
                name=str(item["name"]),
                host=str(item["host"]),
                kind=str(item["kind"]),
                selector=dict(item.get("selector", {})),
                checks=_parse_checks(list(item.get("checks", []))),
                remediation=_parse_remediation(item.get("remediation")),
            )
        )
    return services


def _parse_scripts(raw: List[Dict[str, Any]]) -> List[ScriptConfig]:
    scripts: List[ScriptConfig] = []
    for item in raw:
        scripts.append(
            ScriptConfig(
                name=str(item["name"]),
                description=str(item.get("description", "")),
                path=str(item.get("path", "")),
                scope_tags=list(item.get("scope_tags", [])),
                sudo=bool(item.get("sudo", False)),
                confirm_required=bool(item.get("confirm_required", True)),
                timeout_seconds=int(item.get("timeout_seconds", 300)),
            )
        )
    return scripts


def _resolve_path(value: str | None, base_dir: Path) -> str | None:
    expanded = expand_path(value)
    if not expanded:
        return expanded
    path = Path(expanded)
    if not path.is_absolute():
        return str((base_dir / path).resolve())
    return str(path)


def load_config(path: str | Path | None = None) -> Config:
    config_path = Path(path) if path else DEFAULT_CONFIG_PATH
    if not config_path.exists():
        raise FileNotFoundError(f"Config not found: {config_path}")

    with config_path.open("r", encoding="utf-8") as handle:
        raw = yaml.safe_load(handle) or {}

    config = Config(
        poll_interval_seconds=int(raw.get("poll_interval_seconds", 10)),
        connections_poll_interval_seconds=int(raw.get("connections_poll_interval_seconds", 2)),
        ssh=_parse_ssh(dict(raw.get("ssh", {}))),
        hosts=_parse_hosts(list(raw.get("hosts", []))),
        services=_parse_services(list(raw.get("services", []))),
        scripts=_parse_scripts(list(raw.get("scripts", []))),
    )

    base_dir = config_path.parent
    config.ssh.known_hosts = _resolve_path(config.ssh.known_hosts, base_dir)
    for host in config.hosts:
        host.key_path = _resolve_path(host.key_path, base_dir)
    for script in config.scripts:
        script.path = _resolve_path(script.path, base_dir) or script.path
    for service in config.services:
        if service.remediation:
            service.remediation.script_path = _resolve_path(service.remediation.script_path, base_dir)

    return config


def ensure_config_dir() -> Path:
    path = DEFAULT_CONFIG_PATH.parent
    os.makedirs(path, exist_ok=True)
    return path
