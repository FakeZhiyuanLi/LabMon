# LabMon node agent

This bundle prepares one machine to be monitored by a LabMon hub. It was built
for this node only and expires (see `enrollment.json`, `expires_at`).

## What it installs

All of it goes in your own home directory. It needs no root access.

| Piece | Where | Why |
|---|---|---|
| The hub's **public** enrollment key (the hub's own key, not the operator's login key), restricted to `cat` of the manifest (`restrict,command=...`) | `~/.ssh/authorized_keys` | so the hub can read the evidence manifest, and nothing else; remove the line after enrollment if you like |
| Glances (pinned by version and hash) in a venv | `~/.local/share/labmon-agent/venv` | CPU, memory, disk and network readings |
| `read_services.py` | `~/.local/share/labmon-agent/` | reports the services you list |
| Service list | `~/.config/labmon-agent/services.json` | which services the hub may see; on first install it lists what is running now (review it); kept if it already exists |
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

If a firewall is on (firewalld, ufw or the NixOS firewall), `check` and
`all` print a `firewall` line with the command that lets the hub reach the
collector over Tailscale. Run it, or the hub cannot read the node.

On a headless Linux node, run this so that the collector survives logout:

```sh
loginctl enable-linger "$(id -un)"
```

Tell the hub operator when the steps are done. The operator then runs
`node_enroll.py enroll <id>`, which compares your manifest against what the
hub observes and asks the operator to approve.

Before you run anything, check that the bundle is the one the operator built:
`node_enroll.py bundle` prints the archive's SHA-256, and `shasum -a 256
onboard-<id>.tar.gz` here must show the same value. Inside the bundle,
`prepare_node.py` checks every payload file against `enrollment.json`.

After the operator has approved the node, the hub never needs SSH again. You
can take away the key line that `prepare_node.py` added:

```sh
python3 prepare_node.py remove-key     # delete the enrollment key line
```

The key in the bundle is the hub's own enrollment key
(`~/.config/labmon/ssh/labmon_enroll_ed25519` on the hub), which nobody logs
in with, so restricting or removing it never affects your own SSH access.

Bundles made by earlier versions of LabMon carried the operator's own public SSH key
instead. If that key was already in `~/.ssh/authorized_keys` here,
`prepare_node.py` added nothing, and `remove-key` leaves that line alone and
says so.

> [!CAUTION]
> With such an older bundle, `remove-key --login-key` and
> `restrict-key --login-key` also change the operator's own login line: the
> first deletes it, the second limits it to reading the manifest. After
> either one, that key can no longer open a shell on this machine. Use them
> only if you can still log in another way.

## Choosing which services appear

On first install the list is filled with what is running now, without the
ones every machine runs: systemd services (system and user), launchd jobs and
Homebrew services (macOS), OpenRC and runit services (Alpine, Void and other
systems without systemd), Docker containers and pm2 apps. To see that suggestion again, for example after you add a service:

```sh
python3 ~/.local/share/labmon-agent/read_services.py --suggest
```

Edit `~/.config/labmon-agent/services.json`. Only the entries in this file are
reported:

```json
{
  "services": [
    {"type": "systemd", "unit": "ssh.service", "label": "SSH"},
    {"type": "systemd", "unit": "labmon-agent.service", "scope": "user", "label": "LabMon agent"},
    {"type": "docker", "container": "web", "label": "Website"},
    {"type": "pm2", "app": "api", "label": "API"},
    {"type": "launchd", "job": "com.example.backup", "scope": "user", "label": "Backup (macOS)"},
    {"type": "brew", "formula": "postgresql@16", "label": "Postgres (Homebrew)"},
    {"type": "openrc", "service": "nginx", "label": "nginx (Alpine)"},
    {"type": "runit", "service": "sshd", "label": "SSH (Void)"},
    {"type": "sysv", "service": "smbd", "label": "Samba (init script)"}
  ],
  "pm2_command": "pm2",
  "docker_command": "docker"
}
```

The reader is read-only. It runs `systemctl show`, `launchctl print`,
`brew services list`, `rc-service NAME status`, `sv status NAME`,
`service NAME status`, `docker inspect` and `pm2 jlist`, and never starts or
stops anything. `"scope": "user"` works for systemd and launchd. `sv status`
usually needs root; without it runit services show as unavailable.

## What uses the machine (processes)

`read_processes.py` is a fourth Glances command (built into the SSH reader).
It reports the busiest processes by CPU and by memory: program name, user,
CPU per core, memory, threads and state. It never reports arguments, which
can hold passwords, and cuts names that a server rewrites to show its status
("postgres: alice shop 10.0.0.5 idle" becomes "postgres"). Add it to
`glances.conf` next to the others:

```ini
[amp_processes]
enable=true
refresh=15
one_line=false
command=/usr/bin/python3 -B /path/to/read_processes.py
```

## macOS and Raspberry Pi

On Apple Silicon Macs `read_facts.py` reports the hottest CPU die sensor,
read through IOKit with `macos_sensors.py` (no root and no extra software;
keep it next to `read_facts.py`). On a Raspberry Pi it reports the firmware's
throttling and under-voltage flags (`vcgencmd get_throttled`); under-voltage
means the power supply or cable is too weak.

## Throttling, clocks, GPUs and logins

`read_facts.py` (a third Glances command, built into the SSH reader) always
reports thermal throttling and CPU clocks: Intel's throttle counters and
throttled time from `/sys`, the current and top clock of each CPU, and the
CPU speed limit on macOS. It also reports each GPU it finds:

- NVIDIA: load, memory, temperature and power from `nvidia-smi` (installed
  with the driver). On a laptop that puts its NVIDIA GPU to sleep when it is
  not used, `nvidia-smi` would wake it, so while the GPU sleeps it is not run
  and the GPU shows as asleep and idle. A sleeping AMD GPU shows the same way.
- AMD: load and memory (`gpu_busy_percent`, `mem_info_vram_*`) and the
  card's temperature and power from `/sys/class/drm/card*/device`. Intel
  cards show only where they have a hwmon sensor; most integrated Intel GPUs
  report nothing and do not show.
- Apple Silicon: load and the memory the GPU uses, from `ioreg`. macOS gives
  no GPU temperature without root.

Who is logged in is personal, so it is reported only if you add a `facts`
block to `services.json`:

```json
"facts": {"sessions": true, "logins": true, "failed_logins": true}
```

- `sessions`: who is logged in now (`who`): user, from where, since when.
  On distributions without utmp (such as Arch and openSUSE Tumbleweed) the
  sessions come from `loginctl` instead. Like `who`, it lists only sessions at
  a terminal or a desktop: SSH commands without a terminal (scripts, and the
  hub's own reading of an SSH node) are left out.
- `logins`: the last 10 logins (`last`, or `wtmpdb last` where wtmpdb
  replaced wtmp).
- `failed_logins`: failed SSH logins in the last 24 hours, counted from the
  journal. Your user must be able to read it (on many systems, the `adm` or
  `systemd-journal` group).

## Storage health

`read_storage.py` is a fifth Glances command (built into the SSH reader). It
reports:

- each ZFS pool's health (`zpool list`, or the kernel's
  `/proc/spl/kstat/zfs/<pool>/state` where `zpool` is missing or refused):
  online, degraded or faulted. An online pool that `zpool status -x` lists
  with read, write, checksum or data errors counts as degraded;
- each Linux software RAID array (`/proc/mdstat`): healthy, degraded (a
  missing or failed member, also while it rebuilds) or inactive;
- drive temperatures from the kernel's sensors: `nvme` for NVMe drives, and
  `drivetemp` for SATA drives (load it with `modprobe drivetemp`, and list it
  in `/etc/modules-load.d/` to keep it after a reboot).

SMART asks each drive for its own health and needs root on most systems, so
it is checked only if you turn it on in `services.json`:

```json
"storage": {"smart": true}
```

It runs `smartctl -H -j -n standby` (from smartmontools) for each drive, which
never wakes a sleeping drive. The reader's commands share a budget of a few
seconds, so a slow or hung drive cannot make the node late: a drive not
checked in time shows as unknown. LabMon never uses `sudo`, so where the reader
cannot open the drive, SMART shows as unknown. A tool that is missing or
refused gives no line or "unknown", and never stops the node's other
readings. Add it to `glances.conf` next to the others:

```ini
[amp_storage]
enable=true
refresh=30
one_line=false
command=/usr/bin/python3 -B /path/to/read_storage.py --config /path/to/services.json
```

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

## Nodes without Tailscale (SSH)

On a machine that the hub reaches over SSH you do not run `prepare_node.py`.
The hub's `node_enroll.py ssh-add` copies `read_node.py` and the other
readers to
`~/.local/share/labmon-agent` and adds one line to `~/.ssh/authorized_keys`:

```
restrict,command="/usr/bin/python3 -B /home/you/.local/share/labmon-agent/read_node.py --config /home/you/.config/labmon-agent/services.json" ssh-ed25519 AAAA... labmon-hub@hub
```

On a ZFS host (Proxmox, TrueNAS) the ZFS cache (ARC) above its minimum size
counts as available memory, as Glances counts it on Tailscale nodes, so the
two kinds of node show the same figure.

`restrict` turns off terminals and every kind of forwarding, and the forced
command means that key runs the reader and nothing else, whatever the hub
asks for. `read_node.py` reads `/proc` and `/sys` on Linux (BusyBox systems
included) or runs `top`, `vm_stat`, `netstat` and `sysctl` on macOS (turn on
Remote Login), and runs the same service, process and container readers as
Glances does on other nodes. To stop
it, delete that line (or run `ssh-remove` on the hub).
