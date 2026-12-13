---
title: Choose which services appear
description: Pick the systemd units, Docker containers, pm2 apps, backups, containers and VMs that each node reports.
---

On first install, each node's service list is filled with what runs there,
without the services every machine runs: systemd services, launchd jobs and
Homebrew services (macOS), OpenRC and runit services, pm2 apps, and one
entry for all Docker containers. Review it on the node in
`~/.config/labmon-agent/services.json`. **Only the services listed in this
file are reported.**

```json
{
  "services": [
    {"type": "systemd", "unit": "ssh.service", "label": "SSH"},
    {"type": "docker", "container": "web", "label": "Website"},
    {"type": "docker", "container": "*", "label": "Docker"},
    {"type": "timer", "unit": "restic-backup.timer", "max_hours": 26, "label": "Backup"},
    {"type": "pm2", "app": "api", "label": "API"}
  ]
}
```

Each entry has a `type`, the field that names the service, and a `label`
shown in the dashboard:

| `type` | Field | For |
|---|---|---|
| `systemd` | `unit` | A systemd unit. Add `"scope": "user"` for a user unit. |
| `launchd` | `job` | A launchd job on a Mac. Add `"scope": "user"` for your own jobs. |
| `brew` | `formula` | A Homebrew service on a Mac |
| `openrc` | `service` | An OpenRC service (Alpine and others) |
| `runit` | `service` | A runit service (Void and others) |
| `sysv` | `service` | A SysV init script |
| `docker` | `container` | A Docker container. `"*"` means every container, so new ones are watched too. |
| `docker` | `compose_project` | Every container of one Docker Compose project |
| `pm2` | `app` | A pm2 app |
| `timer` | `unit` | A job a systemd timer runs, such as a backup. Add `"max_hours"` to fail when its last run is older. |
| `file` | `path` | A file a backup touches when it finishes. `"max_hours"` (required) is how old it may get. |
| `command` | `command` | A tool to report as installed |

The
[agent README](https://github.com/FakeZhiyuanLi/LabMon/blob/main/agent/README.md#choosing-which-services-appear)
has an example of each.

Glances runs the reader about every 30 seconds, so a change shows up within a
minute on the **Services** page.

A service that keeps crashing and being restarted (a systemd unit waiting in
`auto-restart`, a Docker container that is `restarting`) shows as **Failed**,
with its restart count, and alerts like any other failed service. A Docker
container that you stopped (`docker stop`, with a restart policy of
`always`, `unless-stopped` or `on-failure`) shows as **Not running**; one
that ran out of memory, or whose `on-failure:N` policy gave up, shows as
**Failed**.

## Backups

A backup that stops running often goes unnoticed, because a finished backup
job looks the same whether it ran an hour or a month ago. Two entries check
that it still runs:

- `timer` reads a systemd timer's last run and how the job ended. It fails
  when the last run failed, or (with `max_hours`) when the last run is
  older than that, or a run that hangs has gone on for longer than that.
- `file` checks the age of a file the backup writes or touches when it
  succeeds, for jobs that no systemd timer on the node runs (a cron job, a
  NAS task): `restic backup ... && touch /mnt/backup/last-success`. The
  path is absolute, without spaces. A network mount that stops answering
  shows as "timed out".

```json
{"type": "timer", "unit": "restic-backup.timer", "max_hours": 26, "label": "Backup"},
{"type": "file", "path": "/mnt/backup/last-success", "max_hours": 26, "label": "Offsite copy"}
```

A failed check alerts like a failed service. Allow some slack in
`max_hours`: 26 for a daily job, for example. Nodes set up
before this was added show it once their readers are updated (see
[Upgrade the readers and Glances on a node](/operations/running/#upgrade-the-readers-and-glances-on-a-node)).

![The Services page: each node with its listed services, running, failed or not running, and how long each has run or when it last ran; filters for problems, running and not running](../../../assets/screens/services.jpg)

To print a fresh suggestion of what to list:

```sh
python3 ~/.local/share/labmon-agent/read_services.py --suggest
```

The reader only queries state (for example `systemctl show`,
`launchctl print` or `docker inspect`) and never runs anything through a
shell. Set `docker_command` or
`pm2_command` in the file if those tools are not on the default `PATH` (for
example, pm2 installed through nvm).

## Containers and VMs

The same file can list the node's containers and VMs in an `environments`
block (Incus, Podman, Docker, Proxmox VE and libvirt), and tools to report
as installed (a `command` entry). Setup writes the block when it finds
Incus, Podman, Proxmox VE or libvirt. Docker containers are in the services
list instead (`"container": "*"`), so each appears once, with its health. If
the block is invalid, the node's page says so. See
[Containers and VMs](https://github.com/FakeZhiyuanLi/LabMon/blob/main/agent/README.md#containers-and-vms)
in the agent README for the format.

## Sessions and logins

Who is logged in is personal, so a node reports it only if you add a `facts`
block to the same `services.json`:

```json
"facts": {"sessions": true, "logins": true, "failed_logins": true}
```

- `sessions`: who is logged in now (`who`, or `loginctl` on distributions
  without utmp such as Arch and openSUSE Tumbleweed): user, from where, since
  when. Only sessions at a terminal or a desktop count, not SSH commands
  without a terminal.
- `logins`: the last 10 logins (`last`, or `wtmpdb last`).
- `failed_logins`: failed SSH logins in the last 24 hours, counted from the
  journal. The node's user must be able to read it (on many systems, the `adm`
  or `systemd-journal` group).

To be told about them, turn on the `ssh_logins` or `failed_logins` alert
rules. See [Alerts and notifications](/operations/running/#alerts-and-notifications).

## Storage health

Each node reports the health of its ZFS pools and Linux RAID arrays, and the
temperature of drives that have a sensor, without any setting. SMART asks
each drive for its own health and needs root on most systems, so a node checks
it only if you add a `storage` block to the same `services.json`:

```json
"storage": {"smart": true}
```

Without root, SMART shows as unknown. A degraded pool and a failed SMART
check raise the `pool_degraded` and `smart_failed` alerts. See
[Storage health](https://github.com/FakeZhiyuanLi/LabMon/blob/main/agent/README.md#storage-health)
in the agent README for the tools each reading needs.

## Next

- [Find your way around](/dashboard/tour/) the dashboard.
- [Connect your agent](/agents/providers/).
