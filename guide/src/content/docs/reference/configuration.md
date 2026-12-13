---
title: Hub configuration
description: Every key in the hub's config.json.
---

The hub reads `~/.config/labmon/config.json` (or the file in
`$LABMON_CONFIG`). The installer writes it for you; see
[Install the hub](/start/install/). Keep it at mode `0600`: once you add
notification targets it holds secrets.

```json
{
  "tailnet_domain": "example-tailnet.ts.net",
  "hub_node": "hub",
  "bind": "tailscale",
  "port": 8187,
  "state_dir": "~/.local/state/labmon",
  "node_user": "your-login-name",
  "registry": "nodes.json"
}
```

## Keys

| Key | Meaning |
|---|---|
| `tailnet_domain` | Your MagicDNS suffix (see the DNS page of the Tailscale admin console). Optional when `bind` is an address (a hub without Tailscale). |
| `hub_node` | The hub's Tailscale machine name. `http://<hub_node>.<tailnet_domain>:<port>/` becomes an accepted origin. |
| `bind` | `"tailscale"` (default) binds to this machine's Tailscale IPv4 address only. A specific private address is also accepted: `127.0.0.1` for a hub without Tailscale (reached through an SSH tunnel), or a LAN address (with no `access` block anyone on that network can change projects and tasks; with one, only agents and scripts with an access token get in; see [A LAN address instead of a tunnel](/start/install/#a-lan-address-instead-of-a-tunnel)). Wildcard (`0.0.0.0`, `::`) and public addresses are refused. |
| `port` | The dashboard port. |
| `state_dir` | Where the SQLite tracker and enrollment receipts are kept. |
| `node_user` | The default SSH user on nodes, used as `node_user@<node>.<tailnet_domain>`. The installer sets your login name on the hub. |
| `registry` | The node registry. A relative path is resolved against the config file's folder. |
| `collector_port` | The Glances port on nodes (default `61208`). |
| `collector_passwords` | Each node collector's password (default `collector-passwords.json` next to the config; written when you build a bundle, mode 0600). |
| `poll_seconds` | The collection interval (default `15`). |
| `check_hosts` | Optional. Extra hosts that health checks may probe, besides registered nodes (for example `["nas.lan"]`). At most 50. |
| `history_days` | How long hourly averages are kept for the 7-, 30- and 90-day charts (default `90`). |
| `access` | Gives Tailscale logins (`user@example.com`, or a plain user name with Headscale) a role (`read`, `propose` or `write`) and turns on remote MCP at `/mcp`. `write` also changes Settings, alerts included. The installer sets your own login to `write` (on a hub without Tailscale, `"local"`: the hub machine itself, on `127.0.0.1`). `"tag:<name>"` gives every tagged device with that tag a role. Logins, tags and `"*"` need Tailscale. Optional: `"tokens"`, the file where `labmon token add` keeps access-token hashes (default `access-tokens.json` next to the config), and `"tailscale_serve": true`, which trusts the login that `tailscale serve` passes on (only with `"bind": "127.0.0.1"`). Without `access`, anyone who can reach the hub can edit projects and tasks, and settings can be changed only from the hub machine (a browser on a hub bound to `127.0.0.1`, or an SSH tunnel to it) or in `config.json` (the header then says "Open to your tailnet", or "Open to your network" on a hub without Tailscale). See [Give other people access](/reference/security/#give-other-people-access). |
| `alerts` | Optional. Alert rules and notification targets (ntfy, a webhook in JSON, Discord, Slack, Gotify or Apprise format, Telegram, email over SMTP). Alerts are on with sensible defaults. Optional `quiet_hours` (`{"from": "22:00", "to": "07:00"}`), and per target of any type `min_severity`, `kinds`, `quiet_hours` and `agent_detail`; see [Send each alert where it belongs](/operations/running/#send-each-alert-where-it-belongs). See [Alerts and notifications](/operations/running/#alerts-and-notifications) and every target's fields in [Notification targets](/operations/notifications/). |
| `lifecycle` | Optional. `{"quiet_days": 30, "sunset_days": 90}`: when projects get a Quiet tag and when things become sunset candidates. See [Last activity and sunsetting](/operations/running/#last-activity-and-sunsetting). |
| `public_mcp` | Optional, off by default. `{"base_url": "https://hub.<tailnet>.ts.net", "port": 8188}` starts a separate listener for chat apps (OAuth, read and propose only). See [Chat apps](/agents/providers/#chat-apps-chatgpt-claudeai-grok-and-others). |
| `public_origins` | Optional. Addresses people open the dashboard at through a reverse proxy, `tailscale serve` or a tunnel, for example `["https://hub.<tailnet>.ts.net", "https://example.com/labmon"]` (at most 10). The Host and Origin checks accept them, a path is a prefix that the proxy strips, and links given to agents use the first one. See [Behind a reverse proxy](/operations/running/#behind-a-reverse-proxy-tailscale-serve-or-a-path-prefix). |
| `ssh_key` | The hub's key for SSH nodes (default `ssh/labmon_ed25519` next to the config; created by `ssh-add`). |

## What you can change in the browser

People with the `write` role can change the poll interval, history retention,
`check_hosts`, the `lifecycle` thresholds and every alert rule on the
**Settings** page. Each save is checked, written atomically, applied without a
restart, recorded in the activity feed, and keeps a backup of the old file as
`config.json.bak-<time>` (the newest 10 are kept).

![The Configuration tab of LabMon settings: the poll interval, how long hourly history is kept, when things are called quiet and suggested for archiving, extra health-check hosts, notifications, and the alert rules with their thresholds and defaults](../../../assets/screens/settings.jpg)

Access, notification targets, the bind address and port, `public_origins`, the
public endpoint, the SSH key and the paths are shown read-only. Change them in the file, then
restart the hub:

```sh
# Linux
systemctl --user restart labmon-hub

# macOS
launchctl kickstart -k gui/$(id -u)/local.labmon.hub
```

## Other files

- `~/.config/labmon/nodes.json`: the node registry (mode `0600`). The
  enrollment scripts write it, and the hub reloads it within one poll. A
  node's record may set `offline_alert` (`false`, or minutes) for a machine
  that sleeps; see [A node that sleeps](/operations/running/#a-node-that-sleeps).
  Each node may also have an optional `tags` list for grouping and filtering
  on the dashboard, for example `"tags": ["rack-a", "gpu"]`: at most 16 tags,
  each 1-32 lowercase letters, digits, dots, dashes or underscores, starting
  with a letter or digit. Add them by editing the file; a node without `tags`
  has none. A bad tag makes the registry invalid, and a running hub then keeps
  the last good one.
- `~/.config/labmon/ssh/labmon_ed25519`: the hub's read-only key for SSH
  nodes. Backups do not include it, so copy it yourself.
- `~/.local/state/labmon/tracker.sqlite3`: projects, tasks, activity, metric
  history, layouts and the catalog. Never edit it directly.
- `~/.config/labmon-agent/services.json`, on each node: the services,
  environments, facts and SMART checks that the node reports. See
  [Choose which services appear](/start/services/).

## Limits

The hub refuses anything over these limits, with an error that names the
limit. Nothing over a limit is dropped without a word.

| What | Limit |
|---|---|
| Hosts in `check_hosts` | 50 |
| Checks in one `http-check` widget | 20 |
| Distinct health check URLs in a layout, across all its widgets (the same URL twice counts once) | 100 |
| Service catalog cards with a `health` URL (distinct URLs) | 30 |
| Active service catalog cards | 100 |
| Pages of a layout's own, and widgets per page | 20 and 30 |
| Rows in a list widget (`limit`), node ids in a `nodes` option, links in a `links` widget | 50, 50 and 20 |
| Alert mutes in effect at once, and the length of one | 100, and 720 hours |
| Access tokens, and a token's name | 100; 1 to 63 lowercase letters, digits, `.`, `_` or `-`, starting with a letter or digit |
| Notification targets (`alerts.notify`) | 5 |
| Addresses in `public_origins` | 10 |
| Tags on one node in the registry | 16, each 1 to 32 lowercase letters, digits, `.`, `_` or `-` |

The hub runs the layout's checks and the catalog's together every poll
interval, on their own timer, 16 at a time, each with a 4-second timeout. It
reads at most 32 nodes at once, each on its own schedule (see
[Polling and disk use](/operations/running/#polling-and-disk-use)). A layout or catalog saved by an
older version of LabMon can hold more checks than these limits allow. The hub
then runs the first 130, layout checks first and catalog cards last, and shows
the rest as **Not checked**, with the reason (the hub log also says how many).
To fix it, remove health URLs from catalog cards (or retire cards) until 30 or
fewer distinct URLs remain, and trim the layout to 100 or fewer distinct check
URLs.

One limit applies to what a node sends, so there is nothing to refuse: the hub
keeps at most **32 file systems per node**, the main disk and then the 31
fullest of the others (by whole percent, then by mount point). A node with
more shows, and alerts on, only those 32, so the ones left out are the
emptiest.

The hub also keeps at most 8 GPUs, 32 pools and RAID arrays, and 32 drives
per node, in the order the node lists them.

## How long data is kept

| Data | Kept for |
|---|---|
| Readings at every poll | 24 hours |
| Hourly averages and hourly health-check results | `history_days` (default 90 days) |
| Hourly record of each service and container | 90 days |
| State changes of each service and container | The newest 200 |
| Resolved alerts | 30 days |
| Closed layout and catalog proposals | 30 days |
| Layout versions, projects, tasks, notes, activity | Until you delete them |
| Process lists | Only the latest, in memory |
| Config backups (`config.json.bak-<time>`) | The newest 10 |
