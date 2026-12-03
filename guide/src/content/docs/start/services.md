---
title: Choose which services appear
description: Pick the systemd units, Docker containers, pm2 apps, containers and VMs that each node reports.
---

On first install, each node's service list is filled with what is running
there: systemd services (without the ones every machine runs), Docker
containers and pm2 apps. Review it on the node in
`~/.config/labmon-agent/services.json`. **Only the services listed in this
file are reported.**

```json
{
  "services": [
    {"type": "systemd", "unit": "ssh.service", "label": "SSH"},
    {"type": "systemd", "unit": "labmon-agent.service", "scope": "user", "label": "LabMon agent"},
    {"type": "docker", "container": "web", "label": "Website"},
    {"type": "pm2", "app": "api", "label": "API"}
  ]
}
```

| Field | Meaning |
|---|---|
| `type` | `systemd`, `docker` or `pm2` |
| `unit` | The systemd unit name (for `systemd`) |
| `scope` | `user` for a systemd user unit; leave it out for a system unit |
| `container` | The Docker container name (for `docker`) |
| `app` | The pm2 app name (for `pm2`) |
| `label` | The name shown in the dashboard |

Glances runs the reader about every 30 seconds, so a change shows up within a
minute. To print a fresh suggestion of what to list:

```sh
python3 ~/.local/share/labmon-agent/read_services.py --suggest
```

The reader only queries state (`systemctl show`, `docker inspect`,
`pm2 jlist`) and never runs anything through a shell. Set `docker_command` or
`pm2_command` in the file if those tools are not on the default `PATH` (for
example, pm2 installed through nvm).

## Containers and VMs

The same file can list the node's containers and VMs in an `environments`
block (Incus, Podman and Docker), and tools to report as installed (a
`command` entry). See
[Containers and VMs](https://github.com/FakeZhiyuanLi/LabMon/blob/main/agent/README.md#containers-and-vms)
in the agent README for the format.

## Sessions and logins

Every node reports thermal throttling and CPU clocks. Who is logged in is
personal, so it is reported only if you add a `facts` block to the same
`services.json`:

```json
"facts": {"sessions": true, "logins": true, "failed_logins": true}
```

- `sessions`: who is logged in now (`who`): user, from where, since when.
- `logins`: the last 10 logins (`last`).
- `failed_logins`: failed SSH logins in the last 24 hours, counted from the
  journal. The node's user must be able to read it (on many systems, the `adm`
  or `systemd-journal` group).

To be told about them, turn on the `ssh_logins` or `failed_logins` alert
rules. See [Alerts and notifications](/operations/running/#alerts-and-notifications).

## Next

- [Find your way around](/dashboard/tour/) the dashboard.
- [Connect your agent](/agents/providers/).
