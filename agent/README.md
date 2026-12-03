# LabMon node agent

This bundle prepares one machine to be monitored by a LabMon hub. It was built
for this node only and expires (see `enrollment.json`, `expires_at`).

## What it installs

All of it goes in your own home directory. It needs no root access.

| Piece | Where | Why |
|---|---|---|
| The hub operator's **public** SSH key, restricted to `cat` of the manifest (`restrict,command=...`) | `~/.ssh/authorized_keys` | so the hub can read the evidence manifest, and nothing else; remove the line after enrollment if you like |
| Glances (pinned version) in a venv | `~/.local/share/labmon-agent/venv` | CPU, memory, disk and network readings |
| `read_services.py` | `~/.local/share/labmon-agent/` | reports the services you list |
| Service list | `~/.config/labmon-agent/services.json` | which services the hub may see; kept if it already exists |
| Background service | systemd user unit `labmon-agent.service` (Linux) or LaunchAgent `local.labmon.agent` (macOS) | keeps Glances running |

Glances listens **only on this machine's Tailscale IPv4 address**. Its web UI,
process list and history are turned off.

## Steps

Before you start, check these two things:

1. Tailscale runs and is logged in to the hub's tailnet.
2. The machine's Tailscale name is the node id that the hub expects.

Then do the steps below:

```sh
python3 prepare_node.py check      # read-only preflight
python3 prepare_node.py all        # install, then write the evidence manifest
```

On a headless Linux node, run this so that the collector survives logout:

```sh
loginctl enable-linger "$(id -un)"
```

Tell the hub operator when the steps are done. The operator then runs
`node_enroll.py enroll <id>`, which compares your manifest against what the
hub observes and asks the operator to approve.

## Choosing which services appear

Edit `~/.config/labmon-agent/services.json`. Only the entries in this file are
reported:

```json
{
  "services": [
    {"type": "systemd", "unit": "ssh.service", "label": "SSH"},
    {"type": "systemd", "unit": "labmon-agent.service", "scope": "user", "label": "LabMon agent"},
    {"type": "docker", "container": "web", "label": "Website"},
    {"type": "pm2", "app": "api", "label": "API"}
  ],
  "pm2_command": "pm2",
  "docker_command": "docker"
}
```

The reader is read-only. It runs `systemctl show`, `docker inspect` and
`pm2 jlist`, and never starts or stops anything.

## Containers and VMs

To show this node's containers and VMs on the hub, add an `environments`
block to the same `services.json`:

```json
"environments": {
  "sources": ["incus", "podman", "docker"],
  "prefix": "proj-",
  "links": {"proj-web": "http://this-node:6080/vnc.html"},
  "capacity": 2
}
```

- `sources` says which tools to ask.
- `prefix` (optional) limits the list to names that start with it.
- `links` (optional) adds a button per environment.
- `capacity` (optional) is how many may run at once.
- `strip_prefix` (optional) shows `web` for `proj-web`.
- `legacy_lines` (optional) writes the older 7-field lines, without the kind
  field, for other dashboards that read the same Glances feed. LabMon then
  names the kind from the node's runtime.

The reader (`read_environments.py`, which Glances runs as `[amp_projects]`) is
read-only. It runs `incus list`, `podman ps` and `docker ps`, and never starts
or stops anything.

**Rootless Podman.** The collector service is sandboxed
(`ProtectHome=read-only`), and rootless `podman` cannot run inside that
sandbox. On such nodes, run the reader from a user timer instead, and let
Glances read its file:

```ini
# ~/.config/systemd/user/labmon-environments.service
[Service]
Type=oneshot
ExecStart=/usr/bin/python3 %h/.local/share/labmon-agent/read_environments.py --config %h/.config/labmon-agent/services.json --output %h/.cache/labmon-agent/environments.txt

# ~/.config/systemd/user/labmon-environments.timer
[Timer]
OnBootSec=20s
OnUnitActiveSec=15s
AccuracySec=1s
[Install]
WantedBy=timers.target
```

Then run `systemctl --user enable --now labmon-environments.timer`, and in
`glances.conf` set the `[amp_projects]` command to
`/usr/bin/cat /home/<you>/.cache/labmon-agent/environments.txt`. If the timer
stops, the file's timestamp ages and the hub marks the list stale.

To show whether a tool is installed, add a `command` entry to the services
list. It appears as Installed or Not installed:

```json
{"type": "command", "command": "claude", "label": "Claude Code"}
``` Changes appear on the hub
within about 15 seconds. You do not need to restart anything.
