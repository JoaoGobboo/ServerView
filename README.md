# vps-tui

Terminal UI to monitor multiple VPS over SSH. No agents required.

Features (MVP):
- Async SSH collectors (docker, systemd, port/HTTP checks, TCP connections).
- Continuous polling with auto-remediation and anti-loop policy.
- Script manager with upload + execution by host tags.
- SQLite event/audit log.

## Requirements
- Python 3.11+
- SSH access to the hosts (public key, known_hosts configured).

## Install

### venv
```
python -m venv .venv
. .venv/Scripts/activate
pip install -e .
```

### pipx
```
pipx install -e .
```

## Config
The app reads configuration from:
```
~/.config/vps-tui/config.yaml
```

Copy and edit the example:
```
mkdir -p ~/.config/vps-tui
cp config.example.yaml ~/.config/vps-tui/config.yaml
```

Example (see `config.example.yaml` for full details):
```
poll_interval_seconds: 10
connections_poll_interval_seconds: 2
ssh:
  connect_timeout_seconds: 8
  command_timeout_seconds: 15
  known_hosts: ~/.ssh/known_hosts

hosts:
  - name: vps-prod-1
    address: 203.0.113.10
    port: 22
    user: ubuntu
    key_path: ~/.ssh/id_ed25519
    tags: [prod, web]
```

## Run
```
python -m vps_tui
```

## Keyboard
- 1-5: switch tabs
- r: refresh now
- Enter: select/inspect
- a: actions menu
- /: filter
- q: quit

## SQLite events
Events are stored in:
```
~/.local/state/vps-tui/events.db
```
Columns: timestamp, host, service, type, evidence, command, rc, stdout, stderr.

## Troubleshooting
- SSH known_hosts: ensure `known_hosts` path exists and includes host keys.
- Sudo: for systemd restart or scripts with sudo, use a restricted sudoers rule, e.g.:
  - `/etc/sudoers.d/vps-tui`: `ubuntu ALL=(root) NOPASSWD:/bin/systemctl restart *`
- Docker: user must have permission to run docker on the remote host.

## Notes
- Connections tab shows live sockets for the selected host (use Enter in Status).
- Auto-remediation triggers only after consecutive failures and honors cooldown/max actions.
- Requests check supports `tcp_connections` (active + syn-recv thresholds).
- Script paths are local and resolved relative to the config file when not absolute.
