# LabMon

LabMon is a small, self-hosted dashboard for the machines on your
[Tailscale](https://tailscale.com) tailnet, and for any Linux or macOS machine
you can reach over SSH. You **set it up and customize it by asking an
agent** (Claude Code, Codex, Gemini CLI, Cursor or any MCP client) instead of
editing config by hand. The agent proposes a layout, you open a preview link,
and the change goes live only when you approve it.

**[Website](https://labmon.betanine.dev/)** ·
**[User guide](https://docs.labmon.betanine.dev/)** ·
[Changelog](CHANGELOG.md) · [Security policy](SECURITY.md)

![The LabMon home page with made-up nodes: a banner saying seven things need attention, totals for nodes, CPU, memory, disk, network and services, a list of what needs attention beside the firing alerts (a waiting coding agent among them), and 7- and 30-day charts; the sidebar lists Home, Agents, Nodes, Services, Catalog, Projects, Tasks, Activity, Tailnet and Settings](site/screenshot.jpg)

- **Node health.** Live CPU, memory, disk, network, temperature, CPU clock,
  GPU (NVIDIA, AMD, Apple Silicon) and uptime for each node, with thermal throttling (counted on Intel, inferred
  from clocks and heat elsewhere). A day of history at poll resolution and 90
  days of hourly averages.
- **A breakdown behind every total.** Click any total on the home page
  (nodes, CPU, memory, disk, network, services, containers) for what makes it
  up: each node with a 24-hour trend, the busiest programs across all your
  nodes, and what is not running first. It stays live while it is open, and
  a service in it opens its full history.
- **Exact values on every chart.** Hover a chart for the value at that
  moment, its date and time, and what else was happening: busy cores and
  temperature with CPU, gigabytes used with memory and disk, in and out
  together for network. Points on longer ranges say they are hourly averages,
  the peak and low are marked, and each 24-hour chart in a breakdown has its
  average, peak and low underneath.
- **Who is logged in.** If you turn it on for a node: current sessions,
  recent logins and failed SSH logins, with optional alerts.
- **Alerts.** A node stops reporting, a disk fills up, a service fails, a
  ZFS pool or RAID array degrades, a drive fails SMART, a health check goes
  down, a certificate or a Tailscale key is about to expire: LabMon tells you
  through ntfy, Discord, Slack, Gotify, Telegram, email or a webhook, and
  keeps the history.
- **Services and environments.** The systemd units, Docker containers, pm2
  apps and backup jobs on each node (found for you at install, except
  backups), and each node's containers and
  VMs (Incus, Podman, Docker, Proxmox VE, libvirt).
- **Health checks.** HTTP(S), TCP and TLS checks with uptime over 24 hours,
  7 and 30 days, and certificate expiry.
- **Many nodes.** Optional tags in the registry; the Nodes and Services pages
  filter by name, status, tag or role, and a page of node cards can show one
  rack or site. Nodes with a problem come first.
- **Your whole tailnet.** Every device Tailscale knows: online, last seen, key
  expiry, tags, exit nodes, and which ones LabMon monitors.
- **Projects and tasks.** A shared tracker for what runs where, linked to the
  services each project depends on, with notes and an activity feed.
- **What uses each node.** A sortable process list per node, like top or htop:
  CPU per core, memory, threads and state, filtered or grouped by program.
  Program names only; LabMon never reads command-line arguments.
- **History of every service.** Click a service or container for its uptime
  over 24 hours, 7 and 30 days, an hour-by-hour strip of the last week, every
  state change, the projects that depend on it and its alerts.
- **Linux, macOS and Raspberry Pi.** systemd, OpenRC, runit and SysV
  services; launchd jobs and Homebrew services on macOS; Apple Silicon CPU
  temperature without root; every data disk and pool (ZFS, mergerfs, Unraid),
  with pool, RAID and drive health;
  Raspberry Pi throttling and under-voltage warnings.
- **When things were last active.** Every project shows its last activity,
  and every service and container how long it has been running or when it
  last ran. Things quiet past a threshold you choose are listed as sunset
  candidates, and a project can be archived in one click.
- **Settings in the browser.** LabMon's own health, its alert rules, poll
  interval and thresholds, and how it is set up, on one page. Each save keeps
  a backup of the config file; access and secrets stay in the file on the hub.
- **A service catalog for your agents.** When an agent builds a service, it
  publishes a card: endpoint, interface, requirements, limits and how to use
  it. You approve it, and the next agent finds it instead of asking you.
  Each card shows whether the service is up.
- **Collectors only the hub can read.** Each node's collector has its own
  password, kept on the hub, and `labmon setup acl` prints Tailscale grants
  that limit it to the hub as well.
- **Agents that can look things up.** Ask *"why is the NAS slow?"* and your
  agent reads live metrics, history, checks and alerts through read-only MCP
  tools.
- **Your coding agents at a glance.** The Agents page, with a wall view for a
  spare monitor, shows every Claude Code and Codex session on your machines:
  which need you (a permission prompt or a question), which are working (or
  waiting on a background command) and which finished, with the question or the
  last message, a strip of what each did (hover it for details), a panel with
  its history, and a phone alert when one has waited for you for a few minutes.
  The agents' own hooks report it.
- **Context that carries between agent sessions.** List a project's folders
  and repositories, and an agent that starts work there reads its state, open
  tasks and the last session's handoff, with a hook for Claude Code and Codex
  that does it before your first prompt. At the end it leaves a handoff for
  the next one.

![The CPU breakdown panel beside the home page in labmon demo: cores in use, the busiest and hottest node and the highest load, each node's CPU with load, temperature, a 24-hour trend and its summary, and a hover readout on the busiest node showing 99.0% CPU, about 7.9 of 8 cores busy and 90.4 °C at its highest in view, with its date and time](site/breakdown.jpg)

The hub is one Python process that uses only the standard library and keeps
its data in SQLite. Each node runs [Glances](https://github.com/nicolargo/glances)
plus a small read-only service reader. You need no database server, no Node.js
build and no cloud account.

> **Status: early (0.4.1).** LabMon was taken out of a personal homelab setup.
> The parts are tested on Linux and macOS, but the packaging is new. Expect
> rough edges, read the [security model](#security-model) before you install
> it, and see [CHANGELOG.md](CHANGELOG.md) for what changed.

### Set it up with your agent

Clone the repository on the machine that should be the hub, open your coding
agent (Claude Code, Codex, Gemini CLI, Cursor...) in that folder, and say
**"Set up LabMon"**:

```sh
git clone https://github.com/FakeZhiyuanLi/LabMon.git ~/LabMon
cd ~/LabMon
claude          # or codex, gemini, ...  then: "Set up LabMon"
```

The agent follows [SETUP.md](SETUP.md). It first runs
`labmon setup check`, which changes nothing and tells you whether this
machine can be the hub and which of your devices can be monitored, or what is
in the way (for example Windows, Python older than 3.9, or Tailscale not
logged in). Then it asks you which machines to add, where alerts should go and
who else may see the dashboard, installs the hub, adds each node only after
you approve it, and checks that everything reports. It never uses `sudo` or
handles your passwords: when a step needs root, it gives you the command.

You can run the check yourself first:

```sh
python3 ~/LabMon/scripts/labmon.py setup check
```

### Try it first

`labmon demo` starts a hub with five made-up machines on `127.0.0.1:8190`. It
needs no tailnet, config or nodes, contacts nothing, and deletes its data when
you stop it:

```sh
git clone https://github.com/FakeZhiyuanLi/LabMon.git ~/LabMon
python3 ~/LabMon/scripts/labmon.py demo     # then open http://127.0.0.1:8190/
```

### Why LabMon and not ...

| | LabMon | [Beszel](https://beszel.dev) | [Netdata](https://www.netdata.cloud) | [Uptime Kuma](https://uptime.kuma.pet) |
|---|---|---|---|---|
| Host metrics | Yes, every 15 s | Yes | Yes, every second | No |
| Uptime and certificate checks | HTTP, TCP, TLS | No | Some | Yes, many kinds |
| Alerts to your phone | ntfy, Discord, Slack, Gotify, Telegram, email, webhook | Yes | Yes | Yes, many services |
| Built for Tailscale | Binds to the tailnet only (or `127.0.0.1` without Tailscale); logins come from Tailscale; device list | No | No | No |
| Project and task tracker | Yes | No | No | No |
| Changed by AI agents, with your approval | Yes (MCP and CLI) | No | No | No |
| Hub needs | Python 3.9, standard library only | Go binary or Docker | Agent on each node, optional cloud | Node.js or Docker |

Pick Netdata for deep, per-second metrics; Uptime Kuma for many kinds of
external checks and notification services; Beszel for a polished metrics hub
with Docker stats. Pick LabMon if your machines live on a tailnet and you want
one small page that also tracks what runs where, and that your agent can read
and change.

## Quick start

### 1. Install the hub

The hub is the machine that runs the dashboard. It should be on your tailnet
(see [Without Tailscale](#without-tailscale) for the alternative) and needs
Python 3.9 or newer.

```sh
git clone https://github.com/FakeZhiyuanLi/LabMon.git ~/LabMon
cd ~/LabMon
deploy/install-hub.sh          # Linux (systemd user unit) or macOS (LaunchAgent)
```

On the first run, the installer writes `~/.config/labmon/config.json` from
`tailscale status`: this machine is the hub, your tailnet's domain is filled
in, and only your own Tailscale login may make changes. Then it starts the
hub, checks that it stayed up, and prints the address to open. On a tagged
machine, which Tailscale does not tie to a person, name the owner:
`deploy/install-hub.sh --owner you@example.com` (with Headscale, the login
`tailscale whois` shows, such as `alice`). If Tailscale is missing or logged
out, the installer writes nothing and says what to do. The config looks like
this:

```json
{
  "tailnet_domain": "example-tailnet.ts.net",
  "hub_node": "hub",
  "bind": "tailscale",
  "port": 8187,
  "state_dir": "~/.local/state/labmon",
  "node_user": "labmon",
  "registry": "nodes.json"
}
```

| Key | Meaning |
|---|---|
| `tailnet_domain` | Your MagicDNS suffix (see the DNS page of the Tailscale admin console). Optional when `bind` is an address (a hub without Tailscale). |
| `hub_node` | The hub's Tailscale machine name. `http://<hub_node>.<tailnet_domain>:<port>/` becomes an accepted origin. |
| `bind` | `"tailscale"` (default) binds to this machine's Tailscale IPv4 address only. A specific private address is also accepted: `127.0.0.1` for a hub without Tailscale (reached through an SSH tunnel), or a LAN address (with no `access` block anyone on that network can change projects and tasks; with one, only agents and scripts with an access token get in; see [Without Tailscale](#without-tailscale)). Wildcard (`0.0.0.0`, `::`) and public addresses are refused. |
| `port` | The dashboard port. |
| `state_dir` | Where the SQLite tracker and enrollment receipts are kept. |
| `node_user` | The default SSH user on nodes, used as `node_user@<node>.<tailnet_domain>`. |
| `registry` | The node registry. A relative path is resolved against the config file's folder. |
| `collector_port` | The Glances port on nodes (default `61208`). |
| `poll_seconds` | The collection interval (default `15`). |
| `check_hosts` | Optional. Extra hosts that `http-check` widgets may probe, besides registered nodes (for example `["nas.lan"]`). At most 50. |
| `public_mcp` | Optional, off by default. `{"base_url": "https://hub.<tailnet>.ts.net", "port": 8188}` starts a separate listener for chat apps (OAuth, read and propose only). See [docs/providers.md](docs/providers.md#chat-apps-chatgpt-claudeai-grok-and-others). |
| `access` | Gives Tailscale logins (`user@example.com`, or a plain user name with Headscale) a role (`read`, `propose` or `write`) and turns on remote MCP at `/mcp`. `write` also changes Settings, alerts included. The installer sets your own login to `write` (on a hub without Tailscale, `"local"`: the hub machine itself, on `127.0.0.1`). `"tag:<name>"` gives every tagged device with that tag a role. Logins, tags and `"*"` need Tailscale. Optional: `"tokens"`, the file where `labmon token add` keeps access-token hashes (default `access-tokens.json` next to the config), and `"tailscale_serve": true`, which trusts the login that `tailscale serve` passes on (only with `"bind": "127.0.0.1"`). Without `access`, anyone who can reach the hub can edit projects and tasks, and settings can be changed only from the hub machine (a browser on a hub bound to `127.0.0.1`, or an SSH tunnel to it) or in `config.json` (the header then says "Open to your tailnet", or "Open to your network" on a hub without Tailscale). See [the agent guide](docs/agent-guide.md#remote-mcp-inside-your-tailnet). |
| `public_origins` | Optional. Addresses people open the dashboard at through a reverse proxy, `tailscale serve` or a tunnel, for example `["https://hub.<tailnet>.ts.net", "https://example.com/labmon"]` (at most 10). The Host and Origin checks accept them, a path is a prefix that the proxy strips, and links given to agents use the first one. See [Behind a reverse proxy](docs/operations.md#behind-a-reverse-proxy-tailscale-serve-or-a-path-prefix). |
| `alerts` | Optional. Alert rules and notification targets (ntfy, a webhook in JSON, Discord, Slack, Gotify or Apprise format, Telegram, email over SMTP). Alerts are on with sensible defaults. See [docs/operations.md](docs/operations.md#alerts-and-notifications) and every target's fields in [docs/notifications.md](docs/notifications.md). |
| `history_days` | How long hourly averages are kept for the 7-, 30- and 90-day charts (default `90`). |
| `ssh_key` | The hub's key for SSH nodes (default `ssh/labmon_ed25519` next to the config; created by `ssh-add`). |
| `collector_passwords` | Each node collector's password (default `collector-passwords.json` next to the config; written by `bundle`, mode 0600). |

On Linux, keep the hub running after you log out (with `sudo` if it says
`Access denied`):

```sh
loginctl enable-linger "$(id -un)"
```

On macOS the hub runs while you are logged in and logs to
`~/Library/Logs/labmon-hub.log`.

Open `http://<hub_node>.<tailnet_domain>:8187/` from any device on your tailnet.
With an empty registry the dashboard loads and shows no nodes. You can use the
project tracker at once.

#### Without Tailscale

Tailscale is the way LabMon is meant to run. Without it, LabMon still works,
with these limits: the hub listens on `127.0.0.1` only and you open it through
an SSH tunnel, anyone who reaches it that way can change things, agents on
other machines reach remote MCP and the agent hooks only through a tunnel
(where they have write access, or the role of an
[access token](docs/operations.md#access-tokens) they send), and machines are added over SSH
([2b](#2b-or-add-a-machine-without-tailscale-over-ssh)).

```sh
deploy/install-hub.sh --no-tailscale
ssh -N -L 8187:127.0.0.1:8187 you@hub-machine   # from your computer, then open http://localhost:8187/
```

The installer gives `write` to `"local"`, the hub machine itself, which is
where the tunnel arrives. Without Tailscale no other caller can be
identified, so Tailscale logins and `"*"` in `access` never match. A LAN
address in `bind` works only after you remove the `access` block, and then
anyone on that network can change projects and tasks; prefer the tunnel. To
move to Tailscale later, set `bind` to `"tailscale"`, set `hub_node` and
`tailnet_domain`, and replace `"access": {"users": {"local": "write"}}` with
your own login, such as `"access": {"users": {"you@example.com": "write"}}`;
then restart the hub. If you keep `"local"`, nobody can open the dashboard: on
Tailscale the hub is never reached over `127.0.0.1`.

**Without a service (a quick try, or another system):**

```sh
python3 scripts/serve.py --config ~/.config/labmon/config.json
```

### 2. Add a node

Enrollment is a three-step handshake. The hub operator approves each node, and
no secret ever leaves the hub.

On the **hub**, build a one-time bundle:

```sh
python3 scripts/node_enroll.py bundle nas --role "Storage and backups"
python3 scripts/node_enroll.py deliver nas      # optional: copies it over existing SSH
```

On the **node**, unpack the bundle (if you did not use `deliver`) and run:

```sh
python3 prepare_node.py check
python3 prepare_node.py all
```

This installs the hub's enrollment key (the hub's own key, never yours,
limited to reading one file), a pinned Glances in a venv, the service reader,
and a systemd user unit (Linux) or a LaunchAgent (macOS). `check` first names
anything that would stop the collector (no systemd user session, no
`python3-venv`, a 32-bit Pi without a compiler) with its fix. Glances is
bound to the node's Tailscale IP. The script then writes an evidence manifest.
The bundle's [`README.md`](agent/README.md) explains each step.

Back on the **hub**, verify and approve:

```sh
python3 scripts/node_enroll.py enroll nas --check   # optional: the checks only, nothing written
python3 scripts/node_enroll.py enroll nas
```

The running hub notices the registry change and starts collecting from the
new node within one poll (15 seconds by default). You do not need to restart
it.

`enroll` pulls the manifest over SSH with strict host-key checking. It then
checks each claim against what the hub observes itself:

- the nonce
- the Tailscale nodekey and IPv4 address
- the SSH host key
- the checksum of the service reader
- whether the collector can be reached

It writes the registry only after you type the node id to confirm.

Other registry commands:

```sh
python3 scripts/node_registry.py validate
python3 scripts/node_registry.py check-tailscale     # registry vs. live tailnet
python3 scripts/node_registry.py retire nas --apply  # stop monitoring, keep the record
```

### 2b. Or add a machine without Tailscale, over SSH

Any Linux or macOS machine with Python 3.9+ that the hub can SSH to (a VPS,
a NAS, a Raspberry Pi or a Mac on your LAN) can be a node. When its `python3`
is older (3.6 on Rocky and RHEL 8), `ssh-add` uses an installed `python3.9`
to `python3.14` instead. No Glances, no open port and no
Tailscale on it. First connect from the hub once yourself and check the host
key fingerprint, so it is in your `~/.ssh/known_hosts`; LabMon never trusts a
host key on first sight. The hub logs in with a key, never a password: if
that connection asks for one, run `ssh-copy-id admin@nas.lan` first. Then, on
the **hub**:

```sh
python3 scripts/node_enroll.py ssh-add nas --target admin@nas.lan --role "Storage and backups" --check
python3 scripts/node_enroll.py ssh-add nas --target admin@nas.lan --role "Storage and backups"
```

With `--check` it only reads the node and prints what it would do; nothing
changes. Without it, it uses your own SSH access once to:

- copy LabMon's read-only readers to `~/.local/share/labmon-agent` on the node
  (or the folder given with `--agent-dir`);
- suggest a service list in `~/.config/labmon-agent/services.json` (Docker
  containers included), with an `environments` block when Incus, Podman,
  Proxmox VE or libvirt is there, so the node's containers and VMs show up
  too (rootless Podman included, because the reader runs in a normal SSH
  login session);
- add the hub's own monitoring key (`~/.config/labmon/ssh/labmon_ed25519`,
  created on first use) to the node's `authorized_keys` with `restrict` and a
  forced command, so that key can only print readings: no shell, no
  forwarding, no other command.

It then reads the node once through that key, shows the result and the host
key fingerprint, and adds the node to the registry after you type its id.
On an appliance whose home folder does not survive a reboot (Unraid), add
`--agent-dir /boot/config/labmon` or another folder on a disk that persists.
The guide's [NAS appliances](https://docs.labmon.betanine.dev/start/appliances/)
page lists what works on Unraid, TrueNAS, Synology and OpenMediaVault. If a
node's readers go missing, the hub shows `reader_missing`: run the same
`ssh-add` again to reinstall them.
The hub pins the host key: if the node ever presents a different one, the hub
stops reading it, marks it "SSH host key changed" and alerts at once.

SSH nodes get the same cards, charts, alerts, services, containers and
history as Tailscale nodes, marked "SSH". To take the hub's key and readers
off a node again (an edited `services.json` is kept):

```sh
python3 scripts/node_enroll.py ssh-remove --target admin@nas.lan
python3 scripts/node_registry.py retire nas --apply
```

### 3. Choose which services appear

On first install, each node's service list is filled with what is running
there: systemd services (without the ones every machine runs), pm2 apps
and all Docker containers. Review it in `~/.config/labmon-agent/services.json`.
Only the services listed in this file are reported:

```json
{
  "services": [
    {"type": "systemd", "unit": "ssh.service", "label": "SSH"},
    {"type": "systemd", "unit": "labmon-agent.service", "scope": "user", "label": "LabMon agent"},
    {"type": "docker", "container": "web", "label": "Website"},
    {"type": "docker", "container": "*", "label": "Docker"},
    {"type": "timer", "unit": "restic-backup.timer", "max_hours": 26, "label": "Backup"},
    {"type": "pm2", "app": "api", "label": "API"}
  ]
}
```

`"container": "*"` watches every container, including ones added later
(`"compose_project": "media"` watches one Compose project). A `timer` entry
fails when the backup it runs failed or is older than `max_hours`; a `file`
entry does the same for a file the backup touches.

Glances runs [`agent/read_services.py`](agent/read_services.py) about every
30 seconds (`read_services.py --suggest` prints a fresh suggestion). The reader only queries state (`systemctl show`, `docker inspect`,
`pm2 jlist`) and never runs anything through a shell. Set `docker_command` or
`pm2_command` if those tools are not on the default `PATH` (for example, pm2
installed through nvm).

The same file can list the node's containers and VMs (an `environments`
block for Incus, Podman, Docker, Proxmox VE and libvirt) and tools to report as installed (a
`command` entry). See the [agent README](agent/README.md#containers-and-vms).

### 4. Customize it with an agent

The whole dashboard (the navigation, the pages, and the widgets on each page)
is a versioned JSON spec. Ask your agent for the change, for example *"add a
24-hour disk chart for the NAS to the home page"*. The agent then runs:

```sh
labmon describe                                   # what widgets and data exist
labmon dashboard get > spec.json                  # the live layout
labmon --author claude-code dashboard propose spec.json --note "Disk chart for nas"
#   -> preview: http://hub.<tailnet>:8187/index.html?proposal=1a2b3c4d
labmon dashboard apply 1a2b3c4d                   # after you approve
labmon dashboard rollback 3                       # undo, any time
```

Agents that speak MCP (Claude Code, Codex CLI, Gemini CLI and others) get
the same operations as tools. `labmon mcp-config` prints the exact command
for your hub, and a few prompts to try:

```sh
claude mcp add --scope user labmon -- ssh hub labmon mcp
```

On a hub without Tailscale it names the hub machine (`you@hub-machine`), not
`localhost`. An agent that Tailscale cannot identify (on a tagged server, or
off the tailnet) can use an [access token](docs/operations.md#access-tokens)
instead; `labmon mcp-config` prints those settings too.

Besides changing the layout, agents can diagnose: `nodes_status`,
`node_detail`, `node_history`, `checks_status`, `alerts_list` and
`tailnet_devices` only read. They can also search the service catalog
(`services_catalog`, `service_get`) and publish a card for a service they
built (`service_publish`); you approve it on the hub with
`labmon catalog approve <id>`. See
[the service catalog](docs/agent-guide.md#the-service-catalog).

With an `access` policy in the config, the hub also serves these tools over
HTTP inside your tailnet. Agents on any of your devices can then connect
without SSH keys, as the Tailscale user they run under:

```sh
claude mcp add --scope user --transport http labmon http://hub.<tailnet>:8187/mcp
```

Setup for Codex CLI, Gemini CLI, Cursor, VS Code and agents that run
DeepSeek or other models is in [docs/providers.md](docs/providers.md).

A ready-made Claude Code skill is in
[integrations/claude-code/skills/labmon](integrations/claude-code/skills/labmon/SKILL.md).

#### Or edit the layout in the browser

**Customize** (the ⚙ button, or <kbd>,</kbd>) has **Edit layout…**, and every
page of your own has an **Edit this page** link. The editor lets you reorder
the sidebar, add and rename pages, and add, move, remove and set up widgets
with forms built from the same widget catalog agents use. A preview below
shows the page with live data. **Send as proposal** stores it like an
agent's proposal and gives you the `labmon dashboard apply ID` command to run
on the hub; nothing changes until you do. A draft based on an older layout is
refused, so two editors cannot overwrite each other.

#### Make the view your own

Settings that only change how this browser shows things are in **Customize**
and are stored in the browser, not on the hub: light, dark or system theme,
compact density, °C or °F, the refresh rate (or paused), which columns the
node table shows, and which pages appear in the sidebar. Click a node-table
heading to sort by it, and hover over any chart to read its value at that
time. The search box in the top bar (<kbd>⌘K</kbd> or <kbd>Ctrl+K</kbd>) jumps
to any page, node, service, container, project, task or catalog card. Press
<kbd>?</kbd> for keyboard shortcuts: <kbd>g</kbd> then a letter opens a page
(<kbd>g</kbd> <kbd>n</kbd> for Nodes), <kbd>/</kbd> searches, <kbd>r</kbd>
refreshes and <kbd>[</kbd> collapses the sidebar to icons.

Open dashboards switch to the new layout within one poll. The agent can also
add projects, tasks and notes (`labmon project add ...`). The full workflow,
the spec format and notes for each provider are in
[docs/agent-guide.md](docs/agent-guide.md).

### 5. Watch your coding agents

Install the agent hooks for Claude Code or Codex on the machine where the
agent runs, Windows included (experimental there):

```sh
python3 scripts/labmon.py hooks install --claude --codex --url http://hub.<tailnet>:8187/mcp
```

It merges LabMon's entries into the agent's settings, with a backup, and
`--dry-run` shows the changes first; see
[docs/agent-hooks.md](docs/agent-hooks.md) for the steps, the Windows
commands and the manual setup. Each session then shows on the **Agents** page
within a second. **Last** picks how far back
it looks (1 h to 3 days), and **Updates every** how often it asks the hub for
news: 1, 2, 5 (the default), 10, 15 or 30 seconds, saved in each browser
(also under **Customize**).

| Interval | Good for | Cost |
|---|---|---|
| 1–2 s | A wall monitor on a fast tailnet path | Most requests and redraws |
| 5 s (default) | Most people | Small |
| 10–30 s | Laptops and phones on battery, or many open tabs | Changes show up later |

What a shorter interval buys:

- Running clocks (time this turn, waiting for) tick every second instead of
  jumping.
- A change of state (needs you, finished) shows up sooner: on average after
  half the interval.

What it costs:

- One request per open page per interval: at 1 s, 3,600 an hour for each
  browser tab or monitor that has the page open. Each fetches the agent list
  (about 12 KB, 3 KB compressed) and takes the hub about 2 ms, so the hub
  itself barely notices, but a laptop or phone spends network and battery.
- The page redraws its cards on every update.
- When the hub is slow to reach (a relayed Tailscale path can add a few
  hundred milliseconds), an update can take longer than the interval. The page
  then skips updates rather than stacking them, so it updates as fast as the
  path allows, not faster.

What it does not change:

- Tool counts and the last tool reach the hub at most every 15 seconds,
  whatever the interval. State changes are sent as they happen.
- Updates stop while the tab is hidden and when refresh is paused.

## Architecture

```
 browser or agent on the tailnet
        │  HTTP (or MCP at /mcp), Tailscale IP only, role from tailscale whois or an access token
        ▼
 ┌──────────────────────────── hub ────────────────────────────┐
 │ scripts/serve.py      static UI + JSON API + /mcp           │
 │ scripts/tracker_backend.py                                  │
 │   ├─ ClusterCollector  polls each registry node             │
 │   └─ TrackerStore      SQLite: projects, tasks, activity,   │
 │                        24 h of readings, 90 days hourly     │
 │ ~/.config/labmon/{config.json, nodes.json,                  │
 │                   collector-passwords.json}                 │
 └───────┬─────────────────────────────────────────┬───────────┘
         │ GET /api/4/all with the node's          │ SSH with a forced-command key,
         │ password, to the registry's IPv4        │ pinned host key
         ▼                                         ▼
 ┌──────── Tailscale node ───────────┐   ┌──────── SSH node ────────────┐
 │ Glances (venv, Tailscale IP only) │   │ agent/read_node.py prints    │
 │   └─ readers, run as AMPs:        │   │ one reading; nothing listens │
 │      read_services, _environments,│   └──────────────────────────────┘
 │      _facts, _processes, _storage │
 └───────────────────────────────────┘
```

| Path | What it is |
|---|---|
| `index.html`, `assets/` | The front end: plain ES modules with no build step |
| `scripts/serve.py` | The HTTP server, with Host and Origin checks |
| `scripts/tracker_backend.py` | The collector, sanitising and SQLite store |
| `scripts/labmon_config.py` | The config loader |
| `scripts/labmon_setup.py` | `labmon setup check`, `ssh-check` and `acl`: compatibility and Tailscale grants |
| `scripts/collector_auth.py` | Collector passwords: generated and kept on the hub, hashes for the nodes |
| `scripts/hub_settings.py`, `scripts/lifecycle.py` | The Settings page and LabMon's own health; last activity and sunsetting |
| `scripts/alerts.py`, `scripts/catalog_store.py` | Alert rules and notifications; the service catalog |
| `scripts/dashboard_spec.py` | The widget catalog, spec validation and the default layout |
| `scripts/dashboard_store.py` | Dashboard versions, proposals, apply and rollback (SQLite) |
| `scripts/labmon.py`, `bin/labmon` | The agent-facing CLI |
| `scripts/labmon_ops.py` | The operations shared by the CLI and the MCP server |
| `scripts/labmon_hooks.py` | `labmon hooks install`: adds the agent hooks to Claude Code and Codex |
| `scripts/mcp_server.py` | The operations as MCP tools: over stdio (`labmon mcp`) and over HTTP (`/mcp`) |
| `scripts/public_mcp.py`, `scripts/oauth_store.py` | The public endpoint for chat apps: OAuth 2.1 with owner approval |
| `scripts/health_checks.py` | HTTP health checks for `http-check` widgets, limited to allowed hosts |
| `scripts/tailnet_identity.py` | Identifies callers with `tailscale whois`; access roles and tag entries |
| `scripts/access_tokens.py` | Access tokens for agents and scripts Tailscale cannot identify (hashes only) |
| `integrations/claude-code/` | The Claude Code skill |
| `integrations/instructions.md` | The same workflow for any agent's instructions file |
| `docs/providers.md` | Connecting Codex, Gemini CLI, Cursor, VS Code and other agents |
| `assets/js/dashboard.js`, `assets/js/widgets.js` | Render the navigation and pages from the spec |
| `assets/js/nodefilter.js` | Node filters by text, status, tag and role |
| `scripts/node_registry.py` | Registry validation, Tailscale comparison and retire |
| `scripts/node_enroll.py`, `scripts/node_ssh.py` | Bundle, deliver and enroll; adding and removing SSH nodes |
| `agent/glances-requirements.txt`, `scripts/check_pins.py` | The collector's pinned packages, and a check of them against PyPI's advisories |
| `scripts/ssh_collector.py` | Reads SSH nodes with the hub's key and a pinned host key |
| `agent/prepare_node.py` | Node setup (Linux systemd / macOS launchd) |
| `agent/read_*.py`, `agent/macos_sensors.py` | The read-only readers: services, containers and VMs, facts, processes, storage health, a whole reading for SSH nodes |
| `deploy/` | The hub service (systemd user unit, macOS LaunchAgent) and its installer |
| `SETUP.md`, `AGENTS.md` | The setup procedure an agent follows, and instructions for agents working in this repository |
| `guide/`, `site/` | The [user guide](https://docs.labmon.betanine.dev/) (Astro Starlight) and the [website](https://labmon.betanine.dev/) |

The hub collects **only** the nodes in the registry. It connects to the IPv4
address recorded at enrollment, never to an address it discovers. A peer that
is visible on the tailnet is never adopted automatically. Glances responses are
reduced to a fixed set of fields before they are stored or served. Command
output is never forwarded. Process lists carry program names only (never
command-line arguments) and are kept only in the hub's memory.

## Security model

The security of LabMon rests on these points. Read them before you install it.

1. **Tailscale is the main authentication.** LabMon has no passwords or user
   accounts of its own. Without an `access` policy, anyone who can reach the
   hub's port on your tailnet can read every page and can create or edit
   projects, tasks and notes. With a policy, the hub asks its own `tailscaled`
   (`tailscale whois`) who each caller is, and gives them only the role that
   the policy names (`read`, `propose` or `write`). Nothing the client sends
   can change who it is, except an access token: agents and scripts that
   Tailscale cannot identify can send one made on the hub (`labmon token add`;
   the hub keeps only its hash), and it has the role it was made with. Tagged
   devices act for no user: `"*"` does not cover them, a `"tag:<name>"` entry
   does. With `access.tailscale_serve` on, the hub also trusts the login that
   `tailscale serve` adds, on loopback connections only: anyone who can reach
   `127.0.0.1` on the hub (another account there, or an SSH port forward) can
   then send that header and claim any login, so turn it on only when nobody
   else has a shell or port forwarding on the hub. The installer writes a policy that gives only your
   own login `write`, and on a tagged machine it stops until you name one.
   The `write` role can also mute alerts and change Settings: turn alerts off, loosen alert
   rules and how often they repeat, change the poll interval and history
   retention (lowering it deletes history, after a confirmation), add extra
   health-check hosts (`check_hosts`) and change the quiet and archive
   thresholds. Give `write` only to people you would trust to turn alerts
   off. Logins and `"*"` need Tailscale; `"local"` means any caller on
   `127.0.0.1` (the hub machine itself, an SSH tunnel to it, another account
   there, or a reverse proxy on the hub and everyone behind it), and on a hub
   without Tailscale it is the only identity that can match. A hub without a
   policy says "Open to your tailnet" (or "Open to your network") in the
   header and warns in its log, and accepts settings changes only from the
   hub machine (`127.0.0.1`); on a hub bound to a Tailscale or LAN address,
   change them in `config.json`. Either way, use
   [Tailscale ACLs/grants](https://tailscale.com/kb/1018/acls) to limit who can
   reach `hub:8187` and the nodes' collector port: `labmon setup acl` prints
   grants for your hub and nodes. (Node collectors also have a password of
   their own; see point 5.)
2. **The dashboard binds only to the Tailscale IP.** With `"bind": "tailscale"`
   the hub reads its address from `tailscale ip -4` at startup. It refuses to
   start if it cannot find one, and it never falls back to another interface.
   Wildcard and public bind addresses are rejected in the config. The node collectors are
   bound the same way. A hub without Tailscale binds to the address in
   `bind`; `127.0.0.1`, reached through an SSH tunnel, is the supported setup.
3. **Write requests need a matching Origin.** Every request must carry a `Host`
   header that is the hub's own name or address (a defence against DNS
   rebinding). Every `POST`/`PATCH`/`DELETE` must also carry an `Origin` that
   exactly matches that host and port. A `Sec-Fetch-Site` header other than
   `same-origin` or `none` is rejected. Writes accept only `application/json`
   with a size limit. These checks stop other websites from driving the API
   from your browser. They are **not** authentication. Every response also
   forbids framing (`X-Frame-Options: DENY`, `frame-ancestors 'none'`), so
   another site cannot trick you into clicking inside the dashboard.
4. **Plain HTTP inside the tailnet.** Traffic is encrypted by WireGuard between
   tailnet devices. LabMon does not terminate TLS itself. Every connection that
   leaves the tailnet has its own encryption: SSH to SSH nodes, HTTPS to ntfy,
   Telegram and webhooks, STARTTLS or TLS to a mail server, and TLS from Tailscale Funnel for the optional
   public endpoint.
5. **Nodes are read-only and opt-in.** A node exposes only the Glances
   endpoints that LabMon requests (no web UI, no history), the service states
   that you list in `services.json`, and the names and resource use of its
   busiest programs (never their command-line arguments). Each collector added
   from a bundle has its own random password: the hub keeps it in
   `collector-passwords.json` (mode 0600), the node stores only the salted
   hash that Glances checks, so the bundle carries no secret, and enrollment
   checks that the collector refuses requests without it. Collectors added
   before 0.4.1 have none until you give them one with an update bundle
   (`node_enroll.py update-bundle <id> --rekey`); the Settings page lists them. The hub
   never runs commands on nodes. It uses SSH only during enrollment, to read
   the manifest, and the node agent installs the hub's key with `restrict`
   and a forced `cat` of that manifest, so the key opens no shell. You can
   remove that line from `~/.ssh/authorized_keys` once the node is enrolled.
   The collector's service has `NoNewPrivileges` and resource limits but no
   file-system sandbox (in a user service that sandbox hides other users'
   processes and stops rootless Podman), so Glances can write wherever the
   node's user can, `~/.ssh` included.
6. **Only the hub applies layout changes.** Agents and people with the
   `propose` or `write` role can submit proposals over HTTP (`/mcp`, or the
   dashboard's layout editor, which posts to `/api/dashboard/proposals` with
   the same Origin checks as every other change), but no
   role can apply, roll back or reset the layout over HTTP: those tools are
   offered only by `labmon` on the hub, or by `labmon mcp` over stdio there
   (for example through `ssh hub labmon mcp`). The server enforces this, so a
   remote agent cannot skip your approval even if it is told to. The `write`
   role can still edit projects, tasks and notes directly, and change
   Settings (point 1); every change is in the activity feed with who made
   it, and a changed project link is listed in full (added and removed URLs),
   so a link swapped by a misled agent shows up. At most 50 proposals can be
   open at once. The spec is plain data checked against a fixed widget
   catalog: it cannot contain HTML or scripts, links must be http(s), and all
   text is escaped when shown. Remote MCP at `/mcp` is off unless an
   `access` policy names who may use it, and it checks Host (and Origin,
   when one is sent) like the rest of the API. A proposal based on an older
   version is refused rather than overwriting newer work.
7. **The public endpoint for chat apps is off unless you configure it, and
   it is never the dashboard.** It is a separate listener on `127.0.0.1`
   that serves only OAuth and `/mcp`, and it reaches the internet only if you
   turn on Tailscale Funnel for its port. Its OAuth 2.1 flow:
   - Apps register themselves and must use PKCE (S256).
   - Each request completes only after you run `labmon connect approve
     <code>` on the hub. Approval is not an MCP tool, so no agent can approve
     its own access.
   - Access tokens last an hour and refresh tokens rotate. Codes, tokens and
     client secrets are stored hashed, and an authorization code is spent on
     first use, even when the exchange fails.
   - Connected apps get at most the `propose` role: read and propose, never
     apply or edit.
   - Anyone can register an app, so the endpoint limits the damage: errors are
     shown on its own page instead of redirecting to the app (no open
     redirect); apps never approved are forgotten after an hour; registration
     is rate-limited; each app may have two requests waiting; and the approval
     page and `labmon connect list` show the address an app returns to, since
     its name is self-chosen.
   - The listener drops a client that stalls for 10 seconds and serves at most
     32 connections at once, so a flood cannot exhaust the hub.
8. **Health checks and the device list stay inside what you trust.** Checks
   (HTTP, TCP and TLS) run only for the applied layout, which only you can
   apply, and only against registered nodes and hosts in `check_hosts`. Only
   the status, timing and certificate dates are kept; bodies are never read.
   HTTPS and TLS checks verify the certificate unless the layout pins its
   fingerprint or turns verification off for that check.
   The tailnet page comes from the hub's own `tailscale status`; LabMon needs
   no Tailscale API key and changes nothing.
9. **Alert targets are secrets.** Topic URLs and bot tokens live only in the
   config file (keep it at mode 0600). They are never logged, shown in the
   dashboard or returned by the CLI or MCP tools, and notifications never
   follow redirects.
10. **SSH nodes can only be read.** The hub's monitoring key sits in each SSH
    node's `authorized_keys` with `restrict` and a forced command, so even a
    stolen hub key can only fetch readings. The hub ignores your SSH config
    and known_hosts when it reads: it connects with its own key only, to the
    `user@host` in the registry, and accepts only the host key recorded
    there (`StrictHostKeyChecking=yes`). A changed host key stops collection
    and raises an alert. Adding a node needs your own SSH access and a host
    key you already trust.
11. **Enrollment is verified and approved by a person.** Bundles hold no
   secrets, expire after 24 hours by default, and carry a one-time nonce.
   Identity is checked against Tailscale and `known_hosts`, not against what
   the node reports. The registry, backups and receipts are written with mode
   `0600`. Glances and every one of its dependencies are pinned by version
   and hash (`agent/glances-requirements.txt`), and pip refuses a file that
   does not match. On Python 3.10 or newer the node gets a Glances release
   with no known advisories; Python 3.9 can only run Glances 4.4.1, which has
   known vulnerabilities, so `prepare_node.py` builds the collector with a
   newer Python when the node has one and warns when it does not. The
   collector answers only requests addressed to the node's own tailnet
   address. Compare the bundle's SHA-256 (printed by `bundle`) on the node
   when you copy it by hand, and run `prepare_node.py remove-key` there after
   approval if you want the enrollment key line gone (it never removes a key
   you log in with).

Report security issues privately, as [SECURITY.md](SECURITY.md) describes,
before you disclose them publicly.

## Operations

Alerts and notification targets, upgrades, backup and restore (`labmon
backup`, `labmon export`), uninstalling and troubleshooting are in
[docs/operations.md](docs/operations.md). For a quick look from the hub's
shell:

```sh
labmon status          # every node: reachable, CPU, memory, disk, failed services
labmon alerts list     # firing, waiting and recently resolved alerts
labmon alerts mute --node nas --hours 4   # hold a node's alert messages back for a while
labmon checks          # health checks with uptime
labmon tailnet         # every device on the tailnet
```

## Development

```sh
python3 -m unittest discover -s tests -v    # Python 3.9+, standard library only
node --test tests/js/*.test.mjs             # front-end logic (Node 18+)
```

GitHub Actions runs both on Linux and macOS with Python 3.9 and 3.13. See
[CONTRIBUTING.md](CONTRIBUTING.md) before you open a pull request. The user
guide builds with `cd guide && npm ci && npm run build`.

`labmon demo` is the quickest way to see a change in the browser. For a local
run with an empty registry:

```sh
mkdir -p /tmp/labmon && cat > /tmp/labmon/config.json <<'JSON'
{"tailnet_domain": "example-tailnet.ts.net", "hub_node": "hub", "bind": "127.0.0.1",
 "port": 8187, "state_dir": "/tmp/labmon/state", "node_user": "labmon"}
JSON
python3 scripts/serve.py --config /tmp/labmon/config.json
# then open http://127.0.0.1:8187/
```

## Roadmap

- **Approve chat-app connections from the dashboard** (for `write` users), not
  only from the hub's shell.
- **More data sources** for widgets, such as values from a fixed list of
  read-only commands.
- **An ask box in the dashboard** that hands a request to your agent.

## License

[MIT](LICENSE)
