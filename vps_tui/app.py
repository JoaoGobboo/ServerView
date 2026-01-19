from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from textual.app import App, ComposeResult
from textual.containers import Container, Horizontal, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import (
    Button,
    Checkbox,
    DataTable,
    Footer,
    Header,
    Input,
    OptionList,
    Static,
    TabbedContent,
    TabPane,
)
from textual.widgets.option_list import Option

from .config import Config, HostConfig, ScriptConfig, ServiceConfig
from .engine import Engine
from .events import EventStore
from .models import ConnectionRow, EventRecord, HostState, ServiceState, ServiceStatus
from .scripts import ScriptManager
from .ssh import SSHManager
from .utils import format_ts


@dataclass
class ActionOption:
    key: str
    label: str


def _truncate(text: str, limit: int = 80) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."


class ActionMenuScreen(ModalScreen[str | None]):
    def __init__(self, title: str, options: List[ActionOption]) -> None:
        super().__init__()
        self.title = title
        self.options = options

    def compose(self) -> ComposeResult:
        yield Static(self.title, id="modal-title")
        yield OptionList(*[Option(option.label, id=option.key) for option in self.options])
        yield Static("Esc to cancel", id="modal-hint")

    def on_option_list_option_selected(self, event) -> None:
        self.dismiss(event.option.id)

    def on_key(self, event) -> None:
        if event.key == "escape":
            self.dismiss(None)


class ConfirmScreen(ModalScreen[bool]):
    def __init__(self, message: str) -> None:
        super().__init__()
        self.message = message

    def compose(self) -> ComposeResult:
        yield Static(self.message, id="modal-title")
        with Horizontal(id="modal-buttons"):
            yield Button("Confirm", id="confirm")
            yield Button("Cancel", id="cancel")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "confirm")


class InputScreen(ModalScreen[str | None]):
    def __init__(self, title: str, placeholder: str, value: str = "") -> None:
        super().__init__()
        self.title = title
        self.placeholder = placeholder
        self.value = value

    def compose(self) -> ComposeResult:
        yield Static(self.title, id="modal-title")
        yield Input(value=self.value, placeholder=self.placeholder, id="modal-input")
        with Horizontal(id="modal-buttons"):
            yield Button("OK", id="ok")
            yield Button("Cancel", id="cancel")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "ok":
            value = self.query_one("#modal-input", Input).value
            self.dismiss(value)
        else:
            self.dismiss(None)


class TextScreen(ModalScreen[None]):
    def __init__(self, title: str, body: str) -> None:
        super().__init__()
        self.title = title
        self.body = body

    def compose(self) -> ComposeResult:
        yield Static(self.title, id="modal-title")
        with VerticalScroll(id="modal-scroll"):
            yield Static(self.body, id="modal-body")
        yield Static("Press q or Esc to close", id="modal-hint")

    def on_key(self, event) -> None:
        if event.key in {"q", "escape"}:
            self.dismiss(None)


class RunScriptScreen(ModalScreen[Dict[str, object] | None]):
    def __init__(self, script: ScriptConfig) -> None:
        super().__init__()
        self.script = script

    def compose(self) -> ComposeResult:
        yield Static(f"Run script: {self.script.name}", id="modal-title")
        yield Static("Targets: tags:prod,web or hosts:vps-1,vps-2 (empty uses scope_tags)")
        yield Input(placeholder="tags:prod or hosts:vps-1", id="targets")
        yield Checkbox("Dry-run", id="dry-run")
        with Horizontal(id="modal-buttons"):
            yield Button("Run", id="run")
            yield Button("Cancel", id="cancel")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "run":
            targets = self.query_one("#targets", Input).value
            dry_run = self.query_one("#dry-run", Checkbox).value
            self.dismiss({"targets": targets, "dry_run": dry_run})
        else:
            self.dismiss(None)


class ScriptRunScreen(ModalScreen[None]):
    def __init__(self, title: str, hosts: List[str]) -> None:
        super().__init__()
        self.title = title
        self.hosts = hosts
        self.results: Dict[str, Tuple[int, str, str]] = {}

    def compose(self) -> ComposeResult:
        yield Static(self.title, id="modal-title")
        yield Static("Running...", id="script-status")
        yield DataTable(id="script-results")
        yield Static("Press q to close", id="modal-hint")

    def on_mount(self) -> None:
        table = self.query_one("#script-results", DataTable)
        table.add_columns("Host", "RC", "Stdout", "Stderr")
        table.cursor_type = "row"
        self.refresh_table()

    def refresh_table(self) -> None:
        table = self.query_one("#script-results", DataTable)
        table.clear()
        for host in self.hosts:
            rc, out, err = self.results.get(host, (0, "", ""))
            table.add_row(host, str(rc) if host in self.results else "-", _truncate(out), _truncate(err))

    async def add_result(self, host: str, rc: int, stdout: str, stderr: str) -> None:
        self.results[host] = (rc, stdout, stderr)
        self.refresh_table()

    def set_status(self, text: str) -> None:
        self.query_one("#script-status", Static).update(text)

    def on_key(self, event) -> None:
        if event.key in {"q", "escape"}:
            self.dismiss(None)


class VpsTuiApp(App):
    CSS = """
    Screen {
        background: #0f1115;
    }
    #tabs-header {
        padding: 1 2;
        background: #1c2128;
        color: #e6e6e6;
    }
    .panel {
        border: round #2b3240;
        padding: 1;
        height: 1fr;
    }
    DataTable {
        height: 1fr;
    }
    #message-bar {
        background: #1c2128;
        color: #c8d1e8;
        padding: 0 2;
    }
    #modal-title {
        padding: 1 2;
        background: #1c2128;
        color: #e6e6e6;
    }
    #modal-body {
        padding: 1 2;
    }
    #modal-hint {
        padding: 0 2;
        color: #9aa4bf;
    }
    #modal-buttons {
        padding: 1 2;
        align: center middle;
        height: auto;
    }
    """

    BINDINGS = [
        ("1", "switch_tab('status')", "Status"),
        ("2", "switch_tab('connections')", "Connections"),
        ("3", "switch_tab('services')", "Services"),
        ("4", "switch_tab('scripts')", "Scripts"),
        ("5", "switch_tab('events')", "Events"),
        ("r", "refresh", "Refresh"),
        ("a", "actions", "Actions"),
        ("/", "filter", "Filter"),
        ("enter", "select", "Select"),
        ("q", "quit", "Quit"),
    ]

    def __init__(self, config: Config, events: EventStore) -> None:
        super().__init__()
        self.config = config
        self.ssh = SSHManager(config.ssh)
        self.engine = Engine(config, self.ssh, events)
        self.script_manager = ScriptManager(self.ssh, events)
        self.host_states: Dict[str, HostState] = {}
        self.service_states: Dict[str, ServiceState] = {}
        self.connections: List[ConnectionRow] = []
        self.connections_error: str | None = None
        self.events: List[EventRecord] = []
        self.filter_text = ""
        self.selected_host: Optional[str] = None
        self.refresh_event = asyncio.Event()
        self.connections_event = asyncio.Event()
        self.events_event = asyncio.Event()
        self._tasks: List[asyncio.Task] = []
        self._status_rows: List[str] = []
        self._service_rows: List[str] = []
        self._script_rows: List[str] = []
        self._event_rows: List[int] = []

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield Static(
            "[1] Status | [2] Connections | [3] Services | [4] Scripts | [5] Events/Stats",
            id="tabs-header",
        )
        with TabbedContent(id="tabs"):
            with TabPane("Status", id="status"):
                with Container(classes="panel"):
                    yield Static("Hosts summary", id="status-summary")
                    yield DataTable(id="status-table")
            with TabPane("Connections", id="connections"):
                with Container(classes="panel"):
                    yield Static("Connections", id="connections-summary")
                    yield DataTable(id="connections-table")
            with TabPane("Services", id="services"):
                with Container(classes="panel"):
                    yield Static("Services", id="services-summary")
                    yield DataTable(id="services-table")
            with TabPane("Scripts", id="scripts"):
                with Container(classes="panel"):
                    yield Static("Scripts", id="scripts-summary")
                    yield DataTable(id="scripts-table")
            with TabPane("Events/Stats", id="events"):
                with Container(classes="panel"):
                    yield Static("Recent events", id="events-summary")
                    yield DataTable(id="events-table")
        yield Static("Ready", id="message-bar")
        yield Footer()

    async def on_mount(self) -> None:
        self.selected_host = self.config.hosts[0].name if self.config.hosts else None
        self.query_one("#tabs", TabbedContent).active = "status"
        self._setup_tables()
        await self.refresh_all()
        self._tasks.append(asyncio.create_task(self._services_loop()))
        self._tasks.append(asyncio.create_task(self._connections_loop()))
        self._tasks.append(asyncio.create_task(self._events_loop()))

    async def on_shutdown(self) -> None:
        for task in self._tasks:
            task.cancel()
        await self.ssh.close()

    def _setup_tables(self) -> None:
        status = self.query_one("#status-table", DataTable)
        status.add_columns("Host", "Status", "RTT ms", "Load", "Alerts", "Last Check")
        status.cursor_type = "row"

        connections = self.query_one("#connections-table", DataTable)
        connections.add_columns("Source", "Destination", "Proto", "State", "Process")
        connections.cursor_type = "row"

        services = self.query_one("#services-table", DataTable)
        services.add_columns("Host", "Service", "Type", "Status", "Evidence", "Last Check", "Last Action")
        services.cursor_type = "row"

        scripts = self.query_one("#scripts-table", DataTable)
        scripts.add_columns("Name", "Description", "Tags", "Sudo", "Confirm", "Timeout")
        scripts.cursor_type = "row"

        events = self.query_one("#events-table", DataTable)
        events.add_columns("Time", "Host", "Service", "Type", "Evidence", "Command", "RC")
        events.cursor_type = "row"

    async def _services_loop(self) -> None:
        while True:
            await self.refresh_all()
            await self._wait_or_event(self.refresh_event, self.config.poll_interval_seconds)

    async def _connections_loop(self) -> None:
        while True:
            await self.refresh_connections()
            await self._wait_or_event(self.connections_event, self.config.connections_poll_interval_seconds)

    async def _events_loop(self) -> None:
        while True:
            await self.refresh_events()
            await self._wait_or_event(self.events_event, 5)

    async def _wait_or_event(self, event: asyncio.Event, timeout: int) -> None:
        try:
            await asyncio.wait_for(event.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            pass
        event.clear()

    async def refresh_all(self) -> None:
        host_states, service_states = await asyncio.gather(
            self.engine.poll_host_statuses(),
            self.engine.poll_services(),
        )
        self.host_states = host_states
        self.service_states = service_states
        self._update_host_alerts()
        self.update_status_table()
        self.update_services_table()
        self.update_scripts_table()

    async def refresh_connections(self) -> None:
        if not self.selected_host:
            return
        rows, error = await self.engine.poll_connections(self.selected_host)
        self.connections = rows
        self.connections_error = error
        self.update_connections_table()

    async def refresh_events(self) -> None:
        events = await self.engine.events.list_recent(200)
        self.events = events
        self.update_events_table()

    def _update_host_alerts(self) -> None:
        for host in self.host_states.values():
            host.alerts = 0
        for state in self.service_states.values():
            if state.status in {ServiceStatus.DOWN, ServiceStatus.DEGRADED, ServiceStatus.NEEDS_ATTENTION}:
                if state.host in self.host_states:
                    self.host_states[state.host].alerts += 1

    def update_status_table(self) -> None:
        table = self.query_one("#status-table", DataTable)
        table.clear()
        self._status_rows.clear()
        online = 0
        for name in sorted(self.host_states.keys()):
            state = self.host_states[name]
            status = "ONLINE" if state.online else "OFFLINE"
            if state.online:
                online += 1
            rtt = f"{state.rtt_ms:.1f}" if state.rtt_ms else "-"
            table.add_row(
                state.name,
                status,
                rtt,
                state.load or "-",
                str(state.alerts),
                format_ts(state.last_check),
            )
            self._status_rows.append(state.name)

        summary = f"Hosts: {online}/{len(self.host_states)} online"
        self.query_one("#status-summary", Static).update(summary)

    def update_services_table(self) -> None:
        table = self.query_one("#services-table", DataTable)
        table.clear()
        self._service_rows.clear()
        states = list(self.service_states.items())
        states.sort(key=lambda item: item[0])
        for key, state in states:
            row_text = f"{state.host} {state.name} {state.status.value} {' '.join(state.evidence)}"
            if self.filter_text and self.filter_text.lower() not in row_text.lower():
                continue
            last_action = format_ts(state.last_action)
            if state.last_action_type:
                last_action = f"{last_action} {state.last_action_type}"
            table.add_row(
                state.host,
                state.name,
                state.kind,
                state.status.value,
                _truncate("; ".join(state.evidence), 120),
                format_ts(state.last_check),
                last_action,
            )
            self._service_rows.append(key)

        summary = f"Services: {len(self.service_states)} (filter: {self.filter_text or 'none'})"
        self.query_one("#services-summary", Static).update(summary)

    def update_connections_table(self) -> None:
        table = self.query_one("#connections-table", DataTable)
        table.clear()
        for row in self.connections:
            table.add_row(row.source, row.destination, row.proto, row.state, _truncate(row.process))
        host_label = self.selected_host or "-"
        error_text = f" (error: {self.connections_error})" if self.connections_error else ""
        self.query_one("#connections-summary", Static).update(f"Connections for {host_label}{error_text}")

    def update_scripts_table(self) -> None:
        table = self.query_one("#scripts-table", DataTable)
        table.clear()
        self._script_rows.clear()
        for script in self.config.scripts:
            table.add_row(
                script.name,
                script.description,
                ",".join(script.scope_tags),
                "yes" if script.sudo else "no",
                "yes" if script.confirm_required else "no",
                str(script.timeout_seconds),
            )
            self._script_rows.append(script.name)
        self.query_one("#scripts-summary", Static).update(f"Scripts: {len(self.config.scripts)}")

    def update_events_table(self) -> None:
        table = self.query_one("#events-table", DataTable)
        table.clear()
        self._event_rows.clear()
        for index, event in enumerate(self.events):
            table.add_row(
                event.timestamp,
                event.host,
                event.service,
                event.type,
                _truncate(event.evidence),
                _truncate(event.command),
                str(event.rc),
            )
            self._event_rows.append(index)
        self.query_one("#events-summary", Static).update(f"Events: {len(self.events)}")

    def _set_message(self, text: str) -> None:
        self.query_one("#message-bar", Static).update(text)

    async def action_switch_tab(self, tab_id: str) -> None:
        tabs = self.query_one("#tabs", TabbedContent)
        tabs.active = tab_id

    async def action_refresh(self) -> None:
        self.refresh_event.set()
        self.connections_event.set()
        self.events_event.set()
        self._set_message("Refreshing...")

    async def action_filter(self) -> None:
        value = await self.push_screen(InputScreen("Filter services", "host/service/status", self.filter_text))
        if value is not None:
            self.filter_text = value.strip()
            self.update_services_table()

    async def action_select(self) -> None:
        active = self.query_one("#tabs", TabbedContent).active
        if active == "status":
            self._select_host()
        elif active == "services":
            await self._show_service_details()
        elif active == "scripts":
            await self._show_script_details()
        elif active == "events":
            await self._show_event_details()

    async def action_actions(self) -> None:
        active = self.query_one("#tabs", TabbedContent).active
        if active == "services":
            await self._service_actions()
        elif active == "scripts":
            await self._script_actions()
        elif active == "status":
            self._select_host()

    def _select_host(self) -> None:
        table = self.query_one("#status-table", DataTable)
        if not self._status_rows:
            return
        idx = table.cursor_row
        if idx is None or idx >= len(self._status_rows):
            return
        self.selected_host = self._status_rows[idx]
        self.connections_event.set()
        self._set_message(f"Selected host: {self.selected_host}")

    async def _show_service_details(self) -> None:
        service_cfg, state = self._get_selected_service()
        if not service_cfg or not state:
            return
        lines = [
            f"Service: {state.name}",
            f"Host: {state.host}",
            f"Type: {state.kind}",
            f"Status: {state.status.value}",
            f"Consecutive failures: {state.consecutive_failures}",
            "",
            "Checks:",
        ]
        for check in state.checks:
            lines.append(f"- {check.kind}: {check.status.value} ({check.message})")
        await self.push_screen(TextScreen("Service details", "\n".join(lines)))

    async def _show_script_details(self) -> None:
        script = self._get_selected_script()
        if not script:
            return
        lines = [
            f"Script: {script.name}",
            f"Description: {script.description}",
            f"Path: {script.path}",
            f"Scope tags: {', '.join(script.scope_tags)}",
            f"Sudo: {'yes' if script.sudo else 'no'}",
            f"Confirm required: {'yes' if script.confirm_required else 'no'}",
            f"Timeout: {script.timeout_seconds}s",
        ]
        await self.push_screen(TextScreen("Script details", "\n".join(lines)))

    async def _show_event_details(self) -> None:
        event = self._get_selected_event()
        if not event:
            return
        lines = [
            f"Time: {event.timestamp}",
            f"Host: {event.host}",
            f"Service: {event.service}",
            f"Type: {event.type}",
            f"Evidence: {event.evidence}",
            f"Command: {event.command}",
            f"RC: {event.rc}",
            "",
            "Stdout:",
            event.stdout or "-",
            "",
            "Stderr:",
            event.stderr or "-",
        ]
        await self.push_screen(TextScreen("Event details", "\n".join(lines)))

    async def _service_actions(self) -> None:
        service_cfg, state = self._get_selected_service()
        if not service_cfg or not state:
            return
        options = [
            ActionOption("restart", "Restart now"),
            ActionOption("reset", "Reset circuit breaker"),
            ActionOption("logs", "View recent events"),
        ]
        choice = await self.push_screen(ActionMenuScreen("Service actions", options))
        if choice == "restart":
            confirm = await self.push_screen(ConfirmScreen("Confirm restart?"))
            if confirm:
                ok, error = await self.engine.manual_remediate(service_cfg)
                self._set_message("Restart executed" if ok else f"Restart failed: {error}")
                await self.refresh_all()
                self.events_event.set()
        elif choice == "reset":
            await self.engine.reset_circuit_breaker(service_cfg)
            self._set_message("Circuit breaker reset")
            await self.refresh_all()
        elif choice == "logs":
            events = [e for e in self.events if e.host == service_cfg.host and e.service == service_cfg.name]
            lines = [f"{e.timestamp} {e.type} rc={e.rc} {e.evidence}" for e in events[:50]] or ["No events"]
            await self.push_screen(TextScreen("Service events", "\n".join(lines)))

    async def _script_actions(self) -> None:
        script = self._get_selected_script()
        if not script:
            return
        params = await self.push_screen(RunScriptScreen(script))
        if not params:
            return
        targets = str(params.get("targets", "")).strip()
        dry_run = bool(params.get("dry_run", False))
        hosts = self._resolve_hosts(script, targets)
        if not hosts:
            await self.push_screen(TextScreen("Run script", "No hosts matched the selection."))
            return
        if script.confirm_required:
            confirm = await self.push_screen(ConfirmScreen(f"Run {script.name} on {len(hosts)} hosts?"))
            if not confirm:
                return
        await self._run_script(script, hosts, dry_run)

    async def _run_script(self, script: ScriptConfig, hosts: List[HostConfig], dry_run: bool) -> None:
        screen = ScriptRunScreen(f"Script {script.name}", [h.name for h in hosts])
        await self.push_screen(screen)

        async def on_result(result) -> None:
            await screen.add_result(result.host, result.rc, result.stdout, result.stderr)

        async def runner() -> None:
            screen.set_status("Running...")
            await self.script_manager.run_script(
                script,
                hosts,
                concurrency=10,
                dry_run=dry_run,
                on_result=on_result,
            )
            screen.set_status("Done")
            self.events_event.set()

        asyncio.create_task(runner())

    def _resolve_hosts(self, script: ScriptConfig, targets: str) -> List[HostConfig]:
        if targets.strip().lower() == "all":
            return list(self.config.hosts)
        names: List[str] = []
        tags: List[str] = []
        if targets.startswith("tags:"):
            tags = [t.strip() for t in targets[5:].split(",") if t.strip()]
        elif targets.startswith("hosts:"):
            names = [n.strip() for n in targets[6:].split(",") if n.strip()]
        elif targets:
            tags = [t.strip() for t in targets.split(",") if t.strip()]
        else:
            tags = list(script.scope_tags)

        if names:
            return [host for host in self.config.hosts if host.name in names]
        if tags:
            return [host for host in self.config.hosts if set(tags) & set(host.tags)]
        return []

    def _get_selected_service(self) -> Tuple[Optional[ServiceConfig], Optional[ServiceState]]:
        table = self.query_one("#services-table", DataTable)
        if not self._service_rows:
            return None, None
        idx = table.cursor_row
        if idx is None or idx >= len(self._service_rows):
            return None, None
        key = self._service_rows[idx]
        state = self.service_states.get(key)
        service_cfg = next((svc for svc in self.config.services if f"{svc.host}:{svc.name}" == key), None)
        return service_cfg, state

    def _get_selected_script(self) -> Optional[ScriptConfig]:
        table = self.query_one("#scripts-table", DataTable)
        if not self._script_rows:
            return None
        idx = table.cursor_row
        if idx is None or idx >= len(self._script_rows):
            return None
        name = self._script_rows[idx]
        return next((script for script in self.config.scripts if script.name == name), None)

    def _get_selected_event(self) -> Optional[EventRecord]:
        table = self.query_one("#events-table", DataTable)
        if not self._event_rows:
            return None
        idx = table.cursor_row
        if idx is None or idx >= len(self._event_rows):
            return None
        event_index = self._event_rows[idx]
        if event_index >= len(self.events):
            return None
        return self.events[event_index]


def run_app(config: Config, events: EventStore) -> None:
    app = VpsTuiApp(config, events)
    app.run()
