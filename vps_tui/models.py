from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional


class ServiceStatus(str, Enum):
    OK = "OK"
    DEGRADED = "DEGRADED"
    DOWN = "DOWN"
    NEEDS_ATTENTION = "NEEDS_ATTENTION"


@dataclass
class CheckResult:
    kind: str
    status: ServiceStatus
    message: str
    details: Dict[str, Any] = field(default_factory=dict)


@dataclass
class HostState:
    name: str
    online: bool
    rtt_ms: Optional[float] = None
    load: Optional[str] = None
    last_check: Optional[datetime] = None
    error: Optional[str] = None
    alerts: int = 0


@dataclass
class ServiceState:
    name: str
    host: str
    kind: str
    status: ServiceStatus
    evidence: List[str] = field(default_factory=list)
    checks: List[CheckResult] = field(default_factory=list)
    last_check: Optional[datetime] = None
    last_action: Optional[datetime] = None
    last_action_type: Optional[str] = None
    consecutive_failures: int = 0


@dataclass
class ConnectionRow:
    source: str
    destination: str
    proto: str
    state: str
    process: str


@dataclass
class EventRecord:
    timestamp: str
    host: str
    service: str
    type: str
    evidence: str
    command: str
    rc: int
    stdout: str
    stderr: str


@dataclass
class ScriptRunResult:
    host: str
    command: str
    rc: int
    stdout: str
    stderr: str