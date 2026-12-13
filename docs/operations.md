# Keep LabMon running

How to set up alerts, upgrade, back up, restore and remove LabMon, and where
to look when something is wrong. Commands run on the hub unless a step says
otherwise.

## Alerts and notifications

Alerts are on by default. After every poll the hub checks these rules:

| Rule | Default | Fires when |
|---|---|---|
| `node_offline_minutes` | 5 | a node has not reported for this many minutes |
| `disk_percent` | 90 | any of a node's file systems is at least this full (for 2 minutes; one alert per file system) |
| `memory_percent` | off | memory use is at least this high (for 2 minutes) |
| `service_failed` | on | a listed service has failed or is missing (for 1 minute) |
| `check_down_minutes` | 2 | a health check has been down this long |
| `tls_expiry_days` | 14 | an HTTPS or `tls://` certificate expires within this many days |
| `key_expiry_days` | 14 | a tailnet device's Tailscale key expires within this many days |
| `temperature_c` | 90 | the CPU is at least this hot (for 5 minutes) |
| `throttling` | on | the CPU is thermal throttling (for 2 minutes) |
| `ssh_logins` | off | someone is logged in (one alert per session; needs `"sessions": true` on the node) |
| `failed_logins` | off | at least this many failed SSH logins in 24 hours (needs `"failed_logins": true` on the node) |
| `undervoltage` | on | a Raspberry Pi reports under-voltage right now (its power supply or cable is too weak) |
| `gpu_temperature_c` | 90 | a GPU is at least this hot (for 5 minutes) |
| `pool_degraded` | on | a ZFS pool or Linux RAID array is degraded or failed (for 1 minute; one alert per pool) |
| `smart_failed` | on | a drive fails its SMART health check (needs `"storage": {"smart": true}` on the node) |

A disk, memory or temperature alert that has fired clears only when the
reading is clearly back: 2 points below the disk limit, 3 points below the
memory limit and 3 °C below the temperature limit. So a disk that hovers at
89 to 90% fires once, not every few minutes. Before it fires, the reading
must be at or above the limit on every poll of the wait; one reading below
the limit cancels the wait. The
resolved message says what changed, for example "Disk on nas is back below
90%" or "nas is reporting again". The alert list (and `labmon alerts`,
`alerts_list`) keeps what was wrong for a resolved alert, with the resolve
text beside it (`resolvedText`).

How throttling is detected: throttle events on Intel, the speed limit on
macOS, and on CPUs without a counter (AMD) a CPU that is hot, busy and well
below its top clock.

The GPU, pool and SMART rules only apply to nodes that report GPUs or
storage health, which needs the readers from this version (`read_facts.py`
and `read_storage.py`; see
[Upgrade the readers and Glances on a node](#upgrade-the-readers-and-glances-on-a-node)).
The node's page then has a **GPU** tile and a **GPUs** panel, and a
**Storage health** panel with each pool, RAID array and drive (SMART result
and temperature). When a pool or drive cannot be read (the reading is out
of date or missing, or SMART could not tell), its alert is held, not
resolved. The GPU alert is held the same way while the GPU reading is out
of date. The
[agent README](../agent/README.md#storage-health) says which tools each
reading needs.

A systemd service that keeps crashing and being restarted (it waits in
`auto-restart` between tries) counts as failed, with its restart count, and
raises `service_failed`. The node's service reader (`read_services.py`)
decides this, so on a node set up with an older LabMon it shows only after
the node's readers are updated; see
[Upgrade the readers and Glances on a node](#upgrade-the-readers-and-glances-on-a-node).

The same goes for Docker containers: one that you stopped (`docker stop`,
with a restart policy) shows as not running and raises nothing, while one
that ran out of memory or whose `on-failure:N` policy gave up raises
`service_failed`. Backup checks (`timer` and `file` entries in
`services.json`) raise `service_failed` when the last run failed or is older
than its `max_hours`. All of these need updated readers on the node too.
Updating the readers keeps the node's `services.json`: to watch every
container, replace the per-container entries with
`{"type": "docker", "container": "*", "label": "Docker"}`, and remove
`docker` from the `environments` sources if you do not want each container
listed twice.

Which disks are watched: every file system that holds data, such as ext4,
XFS, btrfs, ZFS, APFS, and the mergerfs and Unraid (shfs) pools. An Incus or
LXD storage pool (for example `/var/lib/incus/storage-pools/default`) is
watched; the containers' own mounts below it are not. Memory file systems
(tmpfs), container layers (overlay), snap packages, network shares, removable
media under `/run` and read-only file systems (disk images, a sealed "/") are
left out. On macOS only the Data volume and the volumes Finder shows are
watched: the system's own volumes, the recovery volume and Xcode's simulator
runtimes are left out. A file system mounted in more than one place is counted
once. The datasets of a ZFS pool share its free space, so LabMon shows the
pool as one disk at its shortest mount point. On nodes read over SSH, the use
comes from `zfs list` and includes snapshots, unmounted datasets and volumes.
On Glances nodes it is the mounted datasets' data plus the pool's free space:
the free space is exact, but the use reads low when snapshots are large.
The hub keeps at most 32 file systems per node: the main disk and the 31
fullest of the others.

Each file system has its own alert. When a node has more than one, the alert
names the mount, for example "Disk /mnt/tank on nas is 97% full". The main
disk keeps the key `node:<id>:disk` it always had, so an alert that fires
during an upgrade carries on; the others have the key `node:<id>:disk:<mount>`.
Tailscale (Glances) nodes already report every disk-backed file system, so
their data disks show, with their own alerts, as soon as the hub is upgraded.
ZFS pools and mergerfs and Unraid (shfs) shares need the new `glances.conf`,
which an update bundle installs. SSH nodes set up with an older LabMon report
only `/` and one data volume until their readers are replaced. For both, see
[Upgrade the readers and Glances on a node](#upgrade-the-readers-and-glances-on-a-node).

Firing and resolved alerts appear in the activity feed, in `labmon alerts
list`, in the `alert-list` widget and in the `alerts_list` MCP tool. To be
told on your phone, add notification targets to the hub config:

```json
"alerts": {
  "rules": {"disk_percent": 85, "memory_percent": 95},
  "repeat_hours": 12,
  "notify": [
    {"type": "ntfy", "url": "https://ntfy.sh/pick-a-long-random-topic"},
    {"type": "webhook", "url": "https://example.com/labmon-hook"},
    {"type": "webhook", "format": "discord", "url": "https://discord.com/api/webhooks/..."},
    {"type": "telegram", "bot_token": "123456:ABC...", "chat_id": "123456789"},
    {"type": "email", "host": "smtp.example.com", "username": "me@example.com",
     "password_file": "~/.config/labmon/smtp-password", "to": "me@example.com"}
  ]
}
```

- **ntfy** sends a push notification (install the ntfy app and subscribe to
  the topic). Anyone who knows a public ntfy.sh topic can read it, so use a
  long random name, your own ntfy server, or `"token"` for an access token.
- **webhook** POSTs JSON: `title`, `status` (`firing` or `resolved`),
  `severity`, `text`, `key`, `at` and `hub`. With `"format"` set to
  `discord`, `slack`, `gotify` or `apprise`, it sends the body that service
  expects instead.
- **telegram** sends a message from your bot to a chat.
- **email** sends a message over SMTP, with STARTTLS (the default) or TLS.
  Keep the password in its own file or an environment variable.

At most 5 targets. Every field of every target, and how to reach other
services (Pushover, Matrix, Signal, Home Assistant and many more) through
ntfy, Home Assistant or Apprise, is in
[Notification targets](notifications.md).

A rule set to `null` is off; `"enabled": false` turns alerts off. Rules
apply to every node; only the offline alert can be changed for one node (see
[A node that sleeps](#a-node-that-sleeps)). Restart the hub after changing
the config, then check every target:

```sh
labmon alerts test
```

> [!CAUTION]
> The config now holds secrets (topic URLs, bot tokens, maybe an SMTP
> password). Keep it at mode 0600. LabMon never logs targets or shows them in
> the dashboard.

### Send each alert where it belongs

Every target gets every alert unless you give it these optional fields:

| Field | Default | What it does |
|---|---|---|
| `min_severity` | `"info"` | Send only alerts at least this severe: `info`, `warn` or `problem`. |
| `kinds` | all | Send only these kinds: `node` (anything about a node), `check` (health checks), `tls` (certificates), `tailnet` (Tailscale keys), `agent` (coding agents). |
| `quiet_hours` | the global one | `{"from": "22:00", "to": "07:00"}` in the hub's local time, or `null` for none on this target. |
| `agent_detail` | `true` | `false` leaves an agent's question out of the message, which then says only "Codex on gpu is waiting for you". |

Problems are a node that is not reporting, a full disk, a failed service, a
health check that is down, under-voltage, a changed SSH host key, a degraded
ZFS pool or RAID array and a drive that fails SMART. A finished agent is
`info`. Everything else is a warning.

`quiet_hours` directly under `alerts` applies to every target that does not
set its own. During quiet hours a target's messages are **held, not
dropped**. When the quiet hours end, it gets what is still true, as one
message if there are four or more: an alert that fired and cleared during
the quiet hours is not sent at all, and one that fired before and cleared
during them is sent as resolved. A message that failed and falls due for
another try during quiet hours is held too. A "waiting for you" message about
an agent you answered meanwhile is dropped. Held messages are kept in memory only, so
a hub restart drops them. To be woken for real problems only, add a second
target with `"min_severity": "problem"` and `"quiet_hours": null`:

```json
"alerts": {
  "quiet_hours": {"from": "22:00", "to": "07:00"},
  "notify": [
    {"type": "ntfy", "url": "https://ntfy.sh/pick-a-long-random-topic", "agent_detail": false},
    {"type": "telegram", "bot_token": "123456:ABC...", "chat_id": "123456789",
     "min_severity": "problem", "kinds": ["node", "check"], "quiet_hours": null}
  ]
}
```

Agent alerts are on by default (`agent_waiting_minutes`), and their message
includes what the agent asks, up to 200 characters, which can be a command
line or a file path. Set `"agent_detail": false` on a target that other
people can read, such as a public ntfy.sh topic.

### A node that sleeps

A laptop or desktop that sleeps at night would page you each time it goes
away, and show red under **Needs attention** all night. Set `offline_alert`
on its record in the registry (`~/.config/labmon/nodes.json`); the hub reads
the change within one poll:

```json
{"id": "laptop", "hostname": "laptop", "role": "Work laptop", "offline_alert": false, "...": "..."}
```

- `true` (the default): the `node_offline_minutes` rule applies.
- `false`: no alert when the node stops reporting.
- A number of minutes, from 1 to 10080: alert only when the node has been
  away this long, for example `720` for a desktop that should be back by
  morning.

While such a node is away and no alert has fired for it, the dashboard shows
it grey as **Asleep, last seen …** and leaves it out of **Needs attention**.
A changed SSH host key still alerts at once, and `"node_offline_minutes":
null` still turns the offline alert off for every node. When the node
reports again, its disks and services are judged as usual. If you remove
the node and enroll it again, the new record has no `offline_alert`: add it
again.

### Quiet a noisy alert

By default each alert sends one message when it fires and one when it
resolves, so a known problem does not keep paging you. With `repeat_hours`
above 0, a firing alert is sent again at that interval. When four or more
alerts happen at once (a switch fails, the hub's uplink comes back), they go
out as one message that lists them, webhooks get every event in its
`events` field, and the activity feed gets one line for them. An alert that fired and cleared before its message went out is
not sent at all. If a target does not take a message (the network is often
down just when an alert fires), it gets up to 4 more tries after the first,
waiting 30 seconds, 1.5, 3 and 5 minutes after each failed try (10 minutes in
all), together with any newer alerts, and then it is given up; the **Health**
tab shows how many are waiting. A target that answers with HTTP 4xx (such as a
wrong token or chat ID) is not tried again, except 408 and 429, which are; no
answer, 5xx and other statuses are. Every failure is logged, with the HTTP
status when there was one. Waiting messages are kept in memory only, so a hub
restart drops them. If the alert resolves before its message got through, that target gets only the resolve,
which says the alert could not be sent. After the hub was asleep, paused or restarted, alerts wait
their full hold time again before they fire.

To keep alerts quiet for a while (maintenance, a move, a node you are
fixing), **mute** them. On a node's page, choose **Mute alerts** for 1 hour,
8 hours, 1 day or 7 days. On the hub:

```sh
labmon alerts mute --node nas --hours 4 --note "disk swap"
labmon alerts mute --match "node:*:service:backup*" --hours 24
labmon alerts mutes          # the mutes in effect, with their ids
labmon alerts unmute ID      # end one early
```

`--node` covers every alert about that node (its key starts with
`node:<id>:`). `--match` is a pattern for alert keys, with `*` and `?`;
`labmon alerts list` shows the keys. With both, an alert must match both. A
mute lasts at most 720 hours. Muted alerts still fire, resolve and show in
the alert list (marked **Muted**) and in the activity feed; only their
messages are held back. If an alert that fired while muted still holds when
the mute ends, it is sent then; if it cleared meanwhile, nothing is sent.
An alert that was sent before the mute and clears during it sends no
resolve message either. A firing message that was held for quiet hours or
waiting for another try when its alert was muted is dropped: if the alert
still holds when the mute ends, it is sent then (to every target, so one
that got it before the mute gets it again); if it clears during the mute,
nothing is sent. `labmon alerts silence`, `silences` and `unsilence` are
other names for these commands.
The alert list shows the mutes in effect with an **Unmute** button, and the
activity feed records who muted what. Muting needs the `write` role; without
an access policy, only the hub machine can mute, as with Settings.

To stop an alert for good:

- change or turn off its rule on **Settings → Configuration** (it applies to
  every node);
- for one service, remove it from that node's `services.json`;
- for one health check, remove it from the layout;
- for one node, retire the node (`python3 scripts/node_registry.py retire <id> --apply`);
- to stop every alert, set `"enabled": false` under `alerts`.

Nothing watches the hub itself: while it is down, no alerts are sent. To be
told when it stops, point another monitor at
`http://<hub_node>.<tailnet_domain>:8187/healthz`.

## Settings, health and setup

The **Settings** page (or <kbd>g</kbd> <kbd>m</kbd>) has three tabs:

- **Health:** LabMon checks itself:
  - whether polls run on schedule, and the slowest node read;
  - how many nodes report;
  - the database size and free disk;
  - the latest backup;
  - whether alerts have somewhere to go, and whether the last delivery worked;
  - the access policy and the config file's permissions;
  - registry and SSH key problems.
- **Configuration:** the poll interval, hourly history retention, the extra
  health-check hosts, the quiet and sunset thresholds, and every alert rule.
  People with the `write` role can change these. When you save, LabMon checks
  the file with the same code that reads it at start. It copies the old file
  to `config.json.bak-<time>` (the newest 10 are kept), writes the new one
  (mode 0600), applies it at once and records the change in the activity
  feed. The hub refuses a save that is based on an older file (another
  editor, or a change by hand). **Send a test** sends a test notification
  (once every 30 seconds). On a hub without an access policy, settings can be
  changed only from the hub machine: a browser on it at
  `http://127.0.0.1:8187/`, or through an SSH tunnel to it, when `bind` is
  `127.0.0.1`. Elsewhere the page shows them read-only and says why; edit
  `config.json` on the hub instead.
- **Setup:** the commands to connect agents, the registered nodes and how each
  is reached, and the common commands on the hub.

The access policy, notification targets (they hold secrets), the bind address
and port, `public_origins`, the public endpoint, the SSH key and the paths are
shown read-only.
Change them in the config file on the hub, then restart the hub (see
[Restart the hub](#restart-the-hub)). The Health tab says when the file was
changed but not applied.

## Polling and disk use

The hub reads each node on its own schedule: a node's next read is due one
poll interval after its last one began. At most 32 nodes are read at once. A
node that is slow or down delays only itself; a read gives up after 10
seconds, and a collector that accepts the connection but sends nothing for 6
seconds is a timeout at once, without asking it for each part separately.
Health checks run on their own timer, every poll interval, so slow nodes do
not delay them. **Settings → Health** warns when one node's read takes longer
than the interval, and names it. It also names nodes whose read is more than
one interval late: a hung reader, or more slow nodes than the 32 readers.

The hub writes each node's reading to the database soon after the read
finishes, in one transaction with the other nodes read at the same time. To
spare SD cards, the rest is written less often: a node's latest snapshot and
each check's latest result when they change and otherwise once a minute (a
snapshot sooner with a long `poll_seconds`, so that `labmon nodes` does not
call it stale), and the hourly up/total counts (for uptime) every 10 minutes
and when an hour ends. A normal stop or restart (SIGTERM from systemd or
launchd, or Ctrl-C) writes them first; a crash or `kill -9` loses at most
those 10 minutes of counts.

What to expect, measured on a synthetic run (`poll_seconds` 15, each node
reporting 10 services, 10 health checks, 25 simulated hours, SQLite with 4 KB
pages; `python3 tests/bench_writes.py 10 6000` in the repository repeats it
for 10 nodes). The rows for 10 and 200 nodes were measured; the others are estimated
from them. Writes are the bytes SQLite wrote to its log (WAL); copying the log
back into the database adds up to as much again, usually less.

| Nodes | Log writes per day | Database after 24 hours | Database after 90 days (estimate) |
|---|---|---|---|
| 1 | about 50 MB | about 2 MB | about 4 MB |
| 10 | about 0.55 GB | 18 MB | about 40 MB |
| 50 | about 2 GB | about 90 MB | about 190 MB |
| 200 | about 7.4 GB | 360 MB | about 760 MB |

Most of the writes are the 24 hours of readings at every poll, so writes grow
with the number of nodes and fall as `poll_seconds` grows (30 seconds halves
them). The 90-day size adds the hourly averages (`history_days`) and the
hourly record of each service and container; each extra service or container
adds about 0.1 MB per node over 90 days. On an SD card with more than about
10 nodes, put the hub's state on an SSD or a USB drive, or raise
`poll_seconds`.

## Access tokens

An access token lets an agent or script that Tailscale cannot identify use
`/mcp` (and the agent hooks) and the API: a tagged server, a machine off the
tailnet, or any caller of a hub without Tailscale. Tokens work only on a hub
with an access policy. On the hub:

```sh
labmon token add ci-server --role write   # prints the token once
labmon token list                         # names, roles, when made; never the tokens
labmon token revoke ci-server             # refused from the next request on
```

The client sends it as `Authorization: Bearer <token>`. A token has the role
it was made with, whatever the access policy says. A wrong or revoked token
is refused outright: the hub never falls back to the caller's Tailscale
identity. The hub keeps only a hash of each token, in `access-tokens.json`
next to the config (mode 0600, included in `labmon backup`; `access.tokens`
in the config moves it). Changes take effect without a restart.
A refused token gets `401` with `WWW-Authenticate: Bearer error="invalid_token"`.
If `access-tokens.json` is broken, no token works until you fix it; the 401
message and Settings > Health say so. A hub on a LAN address with an access
policy lets in only callers with a token; once a token exists, the hub treats
that as an agents-only hub and stops warning that nobody can open the
dashboard.
`labmon mcp-config` prints agent settings that use a token. For the agent
hooks, set `LABMON_TOKEN` in the hook's environment, for example
`LABMON_TOKEN=$(cat ~/.config/labmon/token) python3 .../labmon_context.py --url ...`.

## Behind a reverse proxy, tailscale serve or a path prefix

The hub accepts requests only for its own name or address. To open it through
another address, list that address in `public_origins` in the config and
restart the hub:

```json
"public_origins": ["https://hub.example-tailnet.ts.net", "https://example.com/labmon"]
```

- The `Host` and `Origin` checks accept these addresses, and links that LabMon
  gives agents (previews, `labmon mcp-config`) use the first one.
- A path such as `/labmon` is a prefix: the proxy must strip it before it
  forwards the request, and you open `https://example.com/labmon/` with the
  trailing slash. The dashboard uses only relative links.
- Who the caller is still comes from the hub's own checks, not from the proxy.
  A proxy on the hub machine connects from `127.0.0.1`, so with an access
  policy its users get the `"local"` role; without a policy they can change
  settings too. Do not give `"local"` more than you would give everyone who
  can reach the proxy.
- An `Authorization: Bearer` header is LabMon's only when its value starts
  with `lmt_` (an access token). A proxy that passes its own OAuth or OIDC
  token upstream is ignored, and the caller is identified as above.

**tailscale serve (HTTPS on your tailnet).** `tailscale serve` passes on the
caller's Tailscale login in the `Tailscale-User-Login` header. LabMon trusts
that header only when you turn it on, and only for connections from
`127.0.0.1`:

```json
"bind": "127.0.0.1",
"public_origins": ["https://hub.example-tailnet.ts.net"],
"access": {"users": {"you@example.com": "write", "*": "read"}, "tailscale_serve": true}
```

```sh
tailscale serve --bg --https=443 http://127.0.0.1:8187
```

Then open `https://hub.example-tailnet.ts.net/`. With `tailscale_serve` on,
`"local"` no longer applies: a request to `127.0.0.1` without the header
(tagged devices and Funnel traffic get none) is refused unless it has an
access token. Tagged devices therefore need a token through serve; a
`"tag:<name>"` entry works only when they connect to the hub directly.
Anyone who can reach `127.0.0.1:8187` on the hub could send the header
themselves and claim any login, `write` included: another account on the hub
machine, or anyone who can forward a port to it over SSH (`ssh -L`). Turn
this on only when nobody else has a shell or SSH port forwarding on the hub.
Keep the serve address in `public_origins`: without it the hub refuses
requests for that address and gives agents a URL on `127.0.0.1`, and
`labmon setup check` and the hub's log warn about it.

Do not point `tailscale serve` (or a proxy on the hub) at the hub's Tailscale
address instead of `127.0.0.1`: `tailscale whois` would then name the hub's
owner for every caller. The hub refuses to identify such requests (they are
denied), and it also refuses requests that carry `tailscale serve` or Funnel
headers while `tailscale_serve` is off; `labmon setup check` warns when
`public_origins` is set on a hub bound to its Tailscale address.

With `tailscale_serve` on, every other proxy on the hub (nginx, Caddy) must
remove the `Tailscale-User-Login`, `Tailscale-User-Name` and
`Tailscale-User-Profile-Pic` headers from the requests it forwards. Proxies
pass a client's own headers on by default, so otherwise anyone who can reach
that proxy could claim any login. `labmon setup check` warns when
`public_origins` lists an address that is not a `*.ts.net` HTTPS address
while `tailscale_serve` is on.

## Last activity and sunsetting

After every poll the hub records, for each service and container, when it
first saw it, when its state last changed and when it last ran. A time marked
"+" (for example "for 35d+") began when LabMon started tracking it, so the real
start is earlier. Projects show their last activity: changes to the project,
its tasks and its notes.

```json
"lifecycle": {"quiet_days": 30, "sunset_days": 90}
```

Projects quiet for `quiet_days` get a Quiet tag. Projects, containers and
services quiet for `sunset_days` (no activity, or not running) are listed as
sunset candidates on the Projects page, where a project can be archived. An
archived project keeps its history and can be restored; LabMon never stops or
deletes anything on a node. `labmon lifecycle` (MCP: `lifecycle_status`) gives
the same view to agents.

## Processes and service history

Each node's page has a **Processes** panel: the busiest processes by CPU and
memory from the node's `read_processes.py`, sortable by any column, with a
filter and a "group by program" view. The hub keeps only the latest list, in
memory; it is never written to the database.

Click any service, container or VM to open its history:

- uptime over 24 hours, 7 and 30 days;
- the last week, hour by hour (the hourly record is kept for 90 days);
- every state change (the newest 200 are kept);
- the projects that depend on it, and its alerts.

Nodes enrolled before the process view need the process reader added once;
see [Upgrade the readers and Glances on a node](#upgrade-the-readers-and-glances-on-a-node).

## The service catalog

Agents publish catalog cards as proposals. They appear on the Catalog page
under "Waiting for your approval", with the proposed card and a diff when it
replaces an older version. Decide on the hub:

```sh
labmon catalog pending              # open proposals
labmon catalog proposal ID          # one proposal with its card
labmon catalog approve ID           # publish (or retire) as proposed
labmon catalog discard ID           # drop it
```

No HTTP role can approve, so an agent connected over the tailnet or a chat
app cannot list its own card. An agent that runs `labmon` on the hub (for
example through `ssh hub labmon mcp`) acts as you and can approve; tell it
not to. Cards with a
`health` URL are checked every poll interval. The catalog holds at most 30
distinct health URLs (cards that share a URL count once): a card that would
add a 31st is refused when it is proposed or approved.
A down check raises the usual `check_down_minutes` alert. Cards are readable by anyone
with the read role; the hub refuses text that looks like a credential.
Approved and retired cards are in `labmon export` and in backups.

## Upgrade

Back up first (`labmon backup`). Then, on the hub:

```sh
cd ~/LabMon
git pull
```

Restart the hub to load the new code (see [Restart the hub](#restart-the-hub)).
Running `deploy/install-hub.sh` again is safe: it keeps your config. The
database upgrades itself on start: new tables are added, and nothing is
removed. Read `CHANGELOG.md` for changes that need a step from you: each
release lists them under **Upgrading** (for the next release, see the
"Unreleased" section), with the commands to run.

To run the tests first (optional):

```sh
python3 -m unittest discover -s tests
```

### Restart the hub

```sh
# Linux
systemctl --user restart labmon-hub

# macOS
launchctl kickstart -k gui/$(id -u)/local.labmon.hub
```

### Upgrade the readers and Glances on a node

When `CHANGELOG.md` says the readers, the Glances pins or the collector's
settings changed, build an **update bundle** for each Tailscale node. It
carries the current readers, `glances-requirements.txt` and the settings, and
keeps the collector's password, so the hub keeps reading the node throughout.
On the hub:

```sh
cd ~/LabMon
python3 scripts/node_enroll.py update-bundle <id>
python3 scripts/node_enroll.py deliver <id>    # or copy the archive it names and unpack it yourself
```

Then, on the node, in the folder that `deliver` printed:

```sh
python3 prepare_node.py update
```

`update` reinstalls the readers, installs Glances from the pinned and hashed
requirements (in a new venv if a newer Python is available, or if the old
venv no longer works), and rewrites `glances.conf` and the service unit,
which hold the Host check and the no-update-check setting; then it restarts
the collector. It does not touch SSH keys or your service list. Like an
enrollment bundle, an update bundle expires after a day (`--ttl-hours` to
change that).

**After a distro upgrade changes `python3`** (Arch, Fedora, openSUSE
Tumbleweed and other rolling or twice-yearly releases), the collector's venv
may no longer run, and the node stops reporting. The collector's log says so
(`journalctl --user -u labmon-agent`). Run `update` from an update bundle: it
finds the broken venv and builds a new one on the current Python. Collectors
set up or updated since this check was added point their venv at the
versioned interpreter (for example `python3.12`), so an upgrade leaves them
on the old Python while it is still installed.

**The service unit of older collectors** ran Glances in a systemd sandbox
(`PrivateTmp`, `ProtectSystem`, `ProtectHome`). On systemd 254 and newer that
sandbox shows every other user's processes as `nobody` in the process list,
and rootless Podman cannot run in it. The current unit keeps
`NoNewPrivileges` and the CPU, memory and task limits and drops the sandbox.
Without it, Glances can write wherever the node's user can, its home folder
included (see [the security model](../README.md#security-model)). Run
`update` on a node to give it the current unit.

Glances releases without known vulnerabilities need **Python 3.10 or newer**
on the node. If `update` warns that the collector runs on 3.9, install a newer
Python there (`python3.12` or similar on the PATH, `~/.local/bin`,
`/opt/homebrew/bin` or `/usr/local/bin`) and run `update` again.

**A new collector password.** If a node shows `password_refused` (its password
file and the hub's no longer match, for example after restoring an old
backup), or it was added before LabMon 0.4.1 and has no password, add
`--rekey`: the hub switches to a new password at once, and the node accepts it
when `update` has run there.

**SSH nodes** have no collector to update. To replace their readers, run
`ssh-add` again with the same id and `--target` (and `--port`, if you used
it). For a node that is already registered it reinstalls the readers and the
hub's key line and leaves the registry record as it is; `--role` is not
needed, and `--name` and `--role` are not applied. The readers stay in the
folder that the hub's key line names, so a node added with `--agent-dir`
keeps it; give `--agent-dir` only to move them. A move copies the node's
`services.json` to the new folder when there is none there yet, and leaves the
old copies in place. It refuses when the pinned host key is not in your
`known_hosts`.

### Add a node again

The registry keeps a retired node's record, and the same id cannot be added
twice. To add it again, retire it (if it is not yet), remove the record, and
build a new bundle:

```sh
python3 scripts/node_registry.py retire <id> --apply
python3 scripts/node_registry.py remove <id>           # a dry run: shows the record it would delete
python3 scripts/node_registry.py remove <id> --apply   # backs up the registry and writes a receipt
python3 scripts/node_enroll.py bundle <id> --role "..."
```

## Back up and restore

```sh
labmon backup                         # ~/labmon-backup-<time>.tar.gz, mode 0600
labmon backup --output /mnt/nas/labmon.tar.gz
labmon export > labmon-export.json    # projects, tasks, notes, layouts as JSON
```

A backup holds a consistent copy of the database (safe while the hub runs),
the config, the node registry, the collector passwords and the access-token
hashes (if there are any). Metric history is kept in it too.

> [!CAUTION]
> A backup includes your notification secrets and collector passwords, so
> store it privately.

A backup does **not** include the hub's SSH key for SSH nodes
(`~/.config/labmon/ssh/labmon_ed25519` and its `.pub`). Copy it yourself,
with mode 0600. Without it, SSH nodes stop reporting on a new hub until you
remove them and run `ssh-add` again.

To restore on the same or a new hub, stop the hub, copy the files back, and
start it again:

```sh
# Linux
systemctl --user stop labmon-hub
# macOS
launchctl bootout gui/$(id -u)/local.labmon.hub
```

```sh
tar -xzf labmon-backup-<time>.tar.gz
cp labmon-backup-<time>/tracker.sqlite3 ~/.local/state/labmon/tracker.sqlite3
cp labmon-backup-<time>/config.json ~/.config/labmon/config.json
cp labmon-backup-<time>/nodes.json ~/.config/labmon/nodes.json
cp labmon-backup-<time>/collector-passwords.json ~/.config/labmon/  # if the backup has it
chmod 600 ~/.local/state/labmon/tracker.sqlite3 ~/.config/labmon/*.json
```

```sh
# Linux
systemctl --user start labmon-hub
# macOS
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.labmon.hub.plist
```

On a new machine, also change `hub_node` in the config if the hub's Tailscale
name changed, and give the new hub's address access to the nodes' collector
port in your Tailscale ACLs.

## Uninstall

First retire each node, so the hub stops polling it. On the hub:

```sh
cd ~/LabMon
python3 scripts/node_registry.py retire <id> --apply
```

On each Tailscale node, stop the collector and remove its files:

```sh
# Linux
systemctl --user disable --now labmon-agent
rm ~/.config/systemd/user/labmon-agent.service

# macOS
launchctl bootout gui/$(id -u)/local.labmon.agent
rm ~/Library/LaunchAgents/local.labmon.agent.plist
```

```sh
# From the node's bundle folder (any bundle for this node, however old). It removes only the line that enrollment added.
python3 prepare_node.py remove-key
rm -r ~/.local/share/labmon-agent ~/.config/labmon-agent ~/.local/state/labmon-agent
rm -rf ~/labmon-onboarding   # the bundle, if `deliver` unpacked it here
```

`remove-key` never deletes the owner's own login key: if you log in to the
node with the key that the bundle carried, that line stays and the command
says so. Without the bundle folder, delete the line that starts with
`restrict,command="cat ` and ends in `labmon-agent/manifest.json" ...` from
`~/.ssh/authorized_keys` by hand.

For an SSH node, run this on the hub. It removes the hub's key and the
readers:

```sh
python3 scripts/node_enroll.py ssh-remove --target admin@nas.lan
```

Last, on the hub:

```sh
# Linux
systemctl --user disable --now labmon-hub
rm ~/.config/systemd/user/labmon-hub.service

# macOS
launchctl bootout gui/$(id -u)/local.labmon.hub
rm ~/Library/LaunchAgents/local.labmon.hub.plist
```

```sh
rm ~/.local/bin/labmon
```

Then remove `~/.config/labmon` and `~/.local/state/labmon` when you no longer
need the data (take a backup first).

## When something is wrong

| What you see | Look at |
|---|---|
| The hub does not start | `journalctl --user -u labmon-hub -n 50` (Linux) or `~/Library/Logs/labmon-hub.log` (macOS). Config errors name the key. With `"bind": "tailscale"` the hub waits until Tailscale has an address, and the service tries again every 10 seconds. |
| The dashboard does not load | Use the full address, `http://<hub_node>.<tailnet_domain>:8187/`, or the hub's Tailscale IP, from a device on your tailnet. Check that the hub runs (`curl http://<hub_node>.<tailnet_domain>:8187/healthz` answers `{"ok": true, ...}`) and that your Tailscale ACLs let your device reach port 8187. A Mac hub runs only while you are logged in. |
| `origin_denied` | The address in the browser is not the hub's own. The hub accepts its full tailnet name or its Tailscale IP, on its own port, and the addresses in `public_origins`: not a short name such as `http://hub:8187/`, or a proxy or LAN address that is not listed (see [Behind a reverse proxy](#behind-a-reverse-proxy-tailscale-serve-or-a-path-prefix)). A hub on `127.0.0.1` accepts `localhost`; through an SSH tunnel, use the same port on both ends. |
| `invalid_token` | The request has an `Authorization: Bearer` token that the hub does not know: mistyped, revoked, or made on another hub. `labmon token list` on the hub shows the tokens it accepts. |
| `forbidden` | Your Tailscale login's role does not allow this. See the roles in [the security model](../README.md#security-model). |
| The hub stops after you log out (Linux) | Run `loginctl enable-linger "$(id -un)"` once on the hub. |
| A node is "not reporting" | `labmon node <id>` shows the last error. `password_refused` means the node's collector has a password the hub does not have (for example after restoring an old backup): build an update bundle with `--rekey` and run `prepare_node.py update` on the node (see [Upgrade the readers and Glances on a node](#upgrade-the-readers-and-glances-on-a-node)). `timeout` or `unreachable` means the hub cannot reach the collector port: check your Tailscale ACLs, a firewall on the node, which must let the collector port in on the Tailscale interface (`prepare_node.py check` prints the command for the node's firewall; firewalld: `sudo firewall-cmd --permanent --add-port=61208/tcp && sudo firewall-cmd --reload`, with `--zone=<zone>` added when `firewall-cmd --get-zone-of-interface=tailscale0` names one; ufw: `sudo ufw allow in on tailscale0 to any port 61208 proto tcp`; NixOS: `networking.firewall.interfaces.tailscale0.allowedTCPPorts = [ 61208 ];`. To let the whole tailnet reach every port instead: `--zone=trusted --add-interface=tailscale0`, `ufw allow in on tailscale0` or `networking.firewall.trustedInterfaces = [ "tailscale0" ];`), and whether the node's collector (`labmon-agent`) runs: `systemctl --user status labmon-agent` on the node. On a Linux node, run `loginctl enable-linger "$(id -un)"` once so it keeps running after you log out. Its log: `journalctl --user -u labmon-agent` (Linux) or `~/.local/state/labmon-agent/glances.err.log` (macOS). |
| An SSH node is "not reporting" | `labmon node <id>`: `unreachable` means SSH failed (is the machine up, is the hub's key still in its `authorized_keys`?). Run `ssh -i ~/.config/labmon/ssh/labmon_ed25519 user@host` from the hub: it should print one JSON reading. |
| An SSH node shows `reader_missing` | The hub's key reached the node, but its forced command found no reader (or no `python3`). This happens on appliances whose home folder lives in memory, such as Unraid, after every reboot, or after an OS update replaced the system. If `python3` comes from a plugin that installs it at boot (Unraid), wait until it is back. Otherwise run `ssh-add` again for the node on the hub: it reinstalls the readers in the folder the node was added with. If they were in the home folder of an appliance, move them with `--agent-dir` and a folder on a disk that survives a reboot (see [NAS appliances](https://docs.labmon.betanine.dev/start/appliances/)). |
| "SSH host key changed" | The node presented a different host key than the registry records, and the hub stopped reading it. If you reinstalled the machine or rotated its keys, check the new fingerprint on the machine itself, then set `ssh_host_key` in the registry to the new key (`ssh-keyscan -t ed25519 host`, compared with the fingerprint). Otherwise treat it as an attack. |
| A node's services say "Unknown" | The service list is older than 90 seconds. Run `python3 ~/.local/share/labmon-agent/read_services.py` on the node to see the reader's output. |
| A node's page says its environments block is invalid | The `environments` block in the node's `services.json` has an error, so its containers and VMs are not read (the page keeps the last list, marked stale). Run `python3 ~/.local/share/labmon-agent/read_environments.py` on the node: it prints the reason. |
| A health check of a NAS or Proxmox UI says "TLS error" | The device has a self-signed certificate. Pin it with `fingerprint`, or set `"verify": false`, on that check; see [Health checks](https://docs.labmon.betanine.dev/dashboard/layout/#health-checks). "certificate fingerprint mismatch" means the device has a new certificate: check it, then update the fingerprint. |
| **Settings → Health** says a node takes longer than the interval | That node's reads are slow or time out. Other nodes and health checks keep their own schedule. Look at `labmon node <id>`, or raise `poll_seconds`. |
| **Settings → Health** says nodes are read late | Their reads start more than one interval after they are due. Either more than 32 nodes are slow or down at the same time, or a reader is stuck. Fix or remove the dead nodes, or raise `poll_seconds`; restart the hub if it stays. |
| A health check says "Not allowed" | The host is neither a registered node nor in `check_hosts` in the hub config. |
| A health check says "Not checked" | The layout and the catalog together hold more checks than the hub runs (130), which only an older version could save. The hub runs the layout's checks first and the catalog's last, so the checks it skips are usually catalog cards. Remove health URLs from catalog cards (or retire cards) until 30 or fewer distinct URLs remain, and trim the layout to 100 or fewer distinct check URLs. The hub log says how many checks it skipped. |
| No alerts arrive | `labmon alerts test` reports each target's result. Check that Settings → Health shows a target and the last delivery, that alerts are not turned off, and that the rule is on. Rules wait before they fire (for example 5 minutes for a node that stops reporting). |
| "Open to your tailnet" (or "your network") in the header | The hub has no access policy, so everyone who can reach it can edit projects and tasks. Settings can be changed only from the hub machine (on a hub bound to `127.0.0.1`: a browser on it, or an SSH tunnel to it), or by editing `config.json` on the hub. See [the security model](../README.md#security-model). |
| "may not view this LabMon" for a tagged device | Tagged devices act for no user, so `"*"` does not cover them. Give the tag a role in `access.users`, for example `"tag:server": "read"`, or give the agent on it an [access token](#access-tokens). |
| "Lowering history ... cannot be brought back" when saving settings | A shorter `history_days` deletes the older hourly averages at the next poll. Confirm only if you mean it. |
| The installer says the hub "did not stay up" | It printed the hub's last log lines: usually Tailscale not logged in, or a config error. Fix that and run `deploy/install-hub.sh` again. |
