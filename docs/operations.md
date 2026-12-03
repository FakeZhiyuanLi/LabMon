# Running LabMon

How to set up alerts, upgrade, back up, restore and remove LabMon, and where
to look when something is wrong. Commands run on the hub unless a step says
otherwise.

## Alerts and notifications

Alerts are on by default. After every poll the hub checks these rules:

| Rule | Default | Fires when |
|---|---|---|
| `node_offline_minutes` | 5 | a node has not reported for this many minutes |
| `disk_percent` | 90 | a node's root disk is at least this full (for 2 minutes) |
| `memory_percent` | off | memory use is at least this high (for 2 minutes) |
| `service_failed` | on | a listed service has failed or is missing (for 1 minute) |
| `check_down_minutes` | 2 | a health check has been down this long |
| `tls_expiry_days` | 14 | an HTTPS or `tls://` certificate expires within this many days |
| `key_expiry_days` | 14 | a tailnet device's Tailscale key expires within this many days |
| `temperature_c` | 90 | the CPU is at least this hot (for 5 minutes) |
| `throttling` | on | the CPU is thermal throttling (for 2 minutes): throttle events on Intel, the speed limit on macOS, or hot, busy and well below its top clock on CPUs without a counter (AMD) |
| `ssh_logins` | off | someone is logged in (one alert per session; needs `"sessions": true` on the node) |
| `failed_logins` | off | at least this many failed SSH logins in 24 hours (needs `"failed_logins": true` on the node) |
| `undervoltage` | on | a Raspberry Pi reports under-voltage right now (its power supply or cable is too weak) |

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
    {"type": "telegram", "bot_token": "123456:ABC...", "chat_id": "123456789"}
  ]
}
```

- **ntfy** sends a push notification (install the ntfy app and subscribe to
  the topic). Anyone who knows a public ntfy.sh topic can read it, so use a
  long random name, your own ntfy server, or `"token"` for an access token.
- **webhook** POSTs JSON: `title`, `status` (`firing` or `resolved`),
  `severity`, `text`, `key`, `at` and `hub`.
- **telegram** sends a message from your bot to a chat.

A rule set to `null` is off; `"enabled": false` turns alerts off. With
`repeat_hours` above 0 a firing alert is sent again at that interval.
Restart the hub after changing the config, then check every target:

```sh
labmon alerts test
```

The config now holds secrets (topic URLs, bot tokens). Keep it at mode 0600.
LabMon never logs targets or shows them in the dashboard.

## Settings, health and setup

The **Settings** page (or <kbd>g</kbd> <kbd>m</kbd>) has three tabs:

- **Health:** LabMon checks itself: polls on schedule and how long they take,
  how many nodes report, database size and free disk, the latest backup, whether
  alerts have somewhere to go and the last delivery worked, the access policy,
  the config file's permissions, and registry or SSH key problems.
- **Configuration:** the poll interval, hourly history retention, the extra
  health-check hosts, the quiet and sunset thresholds, and every alert rule.
  People with the `write` role can change these. A save is checked by the same
  code that reads the config at start, writes the file atomically (mode 0600)
  after copying the old one to `config.json.bak-<time>` (the newest 10 are
  kept), applies at once without a restart and is recorded in the activity
  feed. A save based on an older file (another editor, or a change by hand) is
  refused. **Send a test** sends a test notification (once every 30 seconds).
- **Setup:** the commands to connect agents, the registered nodes and how each
  is reached, and the common commands on the hub.

The access policy, notification targets (they hold secrets), the bind address
and port, the public endpoint, the SSH key and the paths are shown read-only.
Change them in the config file on the hub, then `systemctl --user restart
labmon-hub`; the Health tab says when the file was changed but not applied.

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
memory; it is never written to the database. Clicking any service, container
or VM opens its history: uptime over 24 hours, 7 and 30 days, the last week
hour by hour, every state change (the newest 200 are kept), the projects that
depend on it and its alerts. The hourly record is kept for 90 days.

Existing Tailscale nodes need the process reader added once: copy
`agent/read_processes.py` (and, on Macs, `agent/macos_sensors.py` next to
`read_facts.py`) to the node's LabMon reader folder, add the
`[amp_processes]` section from `agent/README.md` to `glances.conf`, and
restart Glances. SSH nodes get both the next time you run `ssh-add` for them.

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

No MCP role can approve, so an agent cannot list its own card. Cards with a
`health` URL are checked after each poll (at most 30), and a down check
raises the usual `check_down_minutes` alert. Cards are readable by anyone
with the read role; the hub refuses text that looks like a credential.
Approved and retired cards are in `labmon export` and in backups.

## Upgrade

Each release is a folder; `current` points at the one that runs, so you can go
back at once.

```sh
cd ~/LabMon && git pull                      # or check out a release tag
python3 -m unittest discover -s tests        # optional: run the tests
```

If you installed from a git checkout with `deploy/install-hub.sh`, restart the
hub to load the new code:

```sh
systemctl --user restart labmon-hub          # Linux
launchctl kickstart -k gui/$(id -u)/local.labmon.hub   # macOS
```

To keep the previous version ready for a rollback, unpack each version into
its own folder and switch a symlink instead:

```sh
git -C ~/LabMon archive --prefix=labmon-$(git -C ~/LabMon rev-parse --short HEAD)/ HEAD \
  | tar -x -C ~/.local/share/labmon/releases
ln -sfn releases/labmon-<rev> ~/.local/share/labmon/current.new && mv -T ~/.local/share/labmon/current.new ~/.local/share/labmon/current
systemctl --user restart labmon-hub
```

The database upgrades itself: new tables are added on start, and nothing is
removed. Back up first anyway.

Node agents rarely need an upgrade. To pick up a newer agent, build a new
bundle for the node (`scripts/node_enroll.py bundle <id> ...`) and run
`python3 prepare_node.py install` there; its service list is kept.

## Back up and restore

```sh
labmon backup                         # ~/labmon-backup-<time>.tar.gz, mode 0600
labmon backup --output /mnt/nas/labmon.tar.gz
labmon export > labmon-export.json    # projects, tasks, notes, layouts as JSON
```

A backup holds a consistent copy of the database (safe while the hub runs),
the config and the node registry. It includes notification secrets, so store
it privately. Metric history older than the backup is kept in it too.

To restore on the same or a new hub:

```sh
systemctl --user stop labmon-hub
tar -xzf labmon-backup-<time>.tar.gz
cp labmon-backup-<time>/tracker.sqlite3 ~/.local/state/labmon/tracker.sqlite3
cp labmon-backup-<time>/config.json ~/.config/labmon/config.json
cp labmon-backup-<time>/nodes.json ~/.config/labmon/nodes.json
chmod 600 ~/.local/state/labmon/tracker.sqlite3 ~/.config/labmon/*.json
systemctl --user start labmon-hub
```

On a new machine, also change `hub_node` in the config if the hub's Tailscale
name changed, and give the new hub's address access to the nodes' collector
port in your Tailscale ACLs.

## Uninstall

On the hub:

```sh
systemctl --user disable --now labmon-hub && rm ~/.config/systemd/user/labmon-hub.service   # Linux
launchctl bootout gui/$(id -u)/local.labmon.hub && rm ~/Library/LaunchAgents/local.labmon.hub.plist   # macOS
rm ~/.local/bin/labmon
```

Then remove `~/.config/labmon` and `~/.local/state/labmon` when you no longer
need the data (take a backup first).

On each node:

```sh
systemctl --user disable --now labmon-agent && rm ~/.config/systemd/user/labmon-agent.service   # Linux
launchctl bootout gui/$(id -u)/local.labmon.agent && rm ~/Library/LaunchAgents/local.labmon.agent.plist   # macOS
python3 prepare_node.py remove-key   # from the node's bundle, or delete the hub's line in ~/.ssh/authorized_keys
rm -r ~/.local/share/labmon-agent ~/.config/labmon-agent ~/.local/state/labmon-agent
```

Retire the node in the registry first (`scripts/node_registry.py retire <id>
--apply`) so the hub stops polling it.

On an SSH node, from the hub:

```sh
python3 scripts/node_enroll.py ssh-remove --target admin@nas.lan   # the hub's key and the readers
```

## When something is wrong

| What you see | Look at |
|---|---|
| The hub does not start | `journalctl --user -u labmon-hub -n 50` (Linux) or `~/Library/Logs/labmon-hub.log` (macOS). Config errors name the key. |
| A node is "not reporting" | `labmon node <id>` shows the last error: `timeout` or `unreachable` means the hub cannot reach the collector port (Tailscale ACLs, or the agent is stopped: `systemctl --user status labmon-agent` on the node). |
| An SSH node is "not reporting" | `labmon node <id>`: `unreachable` means SSH failed (is the machine up, is the hub's key still in its `authorized_keys`?). Run `ssh -i ~/.config/labmon/ssh/labmon_ed25519 user@host` from the hub: it should print one JSON reading. |
| "SSH host key changed" | The node presented a different host key than the registry records, and the hub stopped reading it. If you reinstalled the machine or rotated its keys, check the new fingerprint on the machine itself, then set `ssh_host_key` in the registry to the new key (`ssh-keyscan -t ed25519 host`, compared with the fingerprint). Otherwise treat it as an attack. |
| A node's services say "Unknown" | The service list is older than 90 seconds. Run `python3 ~/.local/share/labmon-agent/read_services.py` on the node to see the reader's output. |
| A health check says "Not allowed" | The host is neither a registered node nor in `check_hosts` in the hub config. |
| No alerts arrive | `labmon alerts test` reports each target's result. |
| "Open to your whole tailnet" in the header | The hub has no access policy; see the README's security model. |
