# LabMon

LabMon is a small, self-hosted dashboard for the machines on your
[Tailscale](https://tailscale.com) tailnet. You **customize it by asking an
agent** (Claude Code today; other providers are planned) instead of editing
config by hand. The agent proposes a layout, you open a preview link, and the
change goes live only when you approve it. It gives you three things:

- **Node health.** Live CPU, memory, disk, network, temperature and uptime for
  each node, with 24 hours of history.
- **Services and environments.** The state of the systemd units, Docker
  containers and pm2 apps that you choose to list on each node. Also each
  node's containers and VMs (Incus, Podman, Docker), and whether chosen tools
  are installed.
- **Projects and tasks.** A shared tracker for what runs where, with notes and
  an activity feed.

The hub is one Python process that uses only the standard library and keeps
its data in SQLite. Each node runs [Glances](https://github.com/nicolargo/glances)
plus a small read-only service reader. You need no database server, no Node.js
build and no cloud account.

> **Status: early.** LabMon was taken out of a personal homelab setup. The
> parts are tested, but the packaging is new. Expect rough edges and read the
> [security model](#security-model) before you install it.

## Quick start

### 1. Install the hub

The hub is the machine that runs the dashboard. It must be on your tailnet and
have Python 3.9 or newer.

```sh
git clone https://github.com/FakeZhiyuanLi/LabMon.git ~/LabMon
cd ~/LabMon
deploy/install-hub.sh          # Linux (systemd user unit) or macOS (LaunchAgent)
```

On the first run, the installer copies two files and then stops:

- `config/labmon.example.json` to `~/.config/labmon/config.json`
- an empty registry to `~/.config/labmon/nodes.json`

Edit the config:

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
| `tailnet_domain` | Your MagicDNS suffix (see the DNS page of the Tailscale admin console). |
| `hub_node` | The hub's Tailscale machine name. `http://<hub_node>.<tailnet_domain>:<port>/` becomes an accepted origin. |
| `bind` | `"tailscale"` (default) binds to this machine's Tailscale IPv4 address only. A specific IP address is also accepted, for example `127.0.0.1` for local testing. Wildcard addresses (`0.0.0.0`, `::`) are refused. |
| `port` | The dashboard port. |
| `state_dir` | Where the SQLite tracker and enrollment receipts are kept. |
| `node_user` | The default SSH user on nodes, used as `node_user@<node>.<tailnet_domain>`. |
| `registry` | The node registry. A relative path is resolved against the config file's folder. |
| `collector_port` | The Glances port on nodes (default `61208`). |
| `poll_seconds` | The collection interval (default `15`). |
| `check_hosts` | Optional. Extra hosts that `http-check` widgets may probe, besides registered nodes (for example `["nas.lan"]`). |
| `public_mcp` | Optional, off by default. `{"base_url": "https://hub.<tailnet>.ts.net", "port": 8188}` starts a separate listener for chat apps (OAuth, read and propose only). See [docs/providers.md](docs/providers.md#chat-apps-chatgpt-claudeai-grok-and-others). |
| `access` | Optional. Gives Tailscale logins a role (`read`, `propose` or `write`) and turns on remote MCP at `/mcp`. See [the agent guide](docs/agent-guide.md#remote-mcp-inside-your-tailnet). |

Then start the hub with the command the installer printed:

```sh
systemctl --user enable --now labmon-hub        # Linux
loginctl enable-linger "$(id -un)"              # Linux: keep running after logout
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.labmon.hub.plist   # macOS
```

On macOS the hub runs while you are logged in and logs to
`~/Library/Logs/labmon-hub.log`.

Open `http://<hub_node>.<tailnet_domain>:8187/` from any device on your tailnet.
With an empty registry the dashboard loads and shows no nodes. You can use the
project tracker at once.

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

This installs your public SSH key, a pinned Glances in a venv, the service
reader, and a systemd user unit (Linux) or a LaunchAgent (macOS). Glances is
bound to the node's Tailscale IP. The script then writes an evidence manifest.
The bundle's [`README.md`](agent/README.md) explains each step.

Back on the **hub**, verify and approve:

```sh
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

### 3. Choose which services appear

On each node, edit `~/.config/labmon-agent/services.json`. Only the services
listed in this file are reported:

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

Glances runs [`agent/read_services.py`](agent/read_services.py) about every
15 seconds. The reader only queries state (`systemctl show`, `docker inspect`,
`pm2 jlist`) and never runs anything through a shell. Set `docker_command` or
`pm2_command` if those tools are not on the default `PATH` (for example, pm2
installed through nvm).

The same file can list the node's containers and VMs (an `environments`
block for Incus, Podman and Docker) and tools to report as installed (a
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
the same operations as tools:

```sh
claude mcp add --scope user labmon -- ssh hub labmon mcp
```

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

Open dashboards switch to the new layout within one poll. The agent can also
add projects, tasks and notes (`labmon project add ...`). The full workflow,
the spec format and notes for each provider are in
[docs/agent-guide.md](docs/agent-guide.md).

## Architecture

```
 browser on the tailnet
        │  HTTP, Tailscale IP only
        ▼
 ┌──────────────────────── hub ────────────────────────┐
 │ scripts/serve.py      static UI + JSON API          │
 │ scripts/tracker_backend.py                          │
 │   ├─ ClusterCollector  polls each registry node     │
 │   └─ TrackerStore      SQLite: projects, tasks,     │
 │                        activity, 24 h of metrics    │
 │ ~/.config/labmon/{config.json,nodes.json}           │
 └──────────────┬──────────────────────────────────────┘
                │  GET /api/4/all (or per plugin), every poll_seconds
                ▼  to the IPv4 recorded in the registry
 ┌──────────────────────── node ───────────────────────┐
 │ Glances (venv, bound to Tailscale IP, read-only)    │
 │   └─ [amp_services] → agent/read_services.py        │
 │                        reads services.json          │
 └─────────────────────────────────────────────────────┘
```

| Path | What it is |
|---|---|
| `index.html`, `assets/` | The front end: plain ES modules with no build step |
| `scripts/serve.py` | The HTTP server, with Host and Origin checks |
| `scripts/tracker_backend.py` | The collector, sanitising and SQLite store |
| `scripts/labmon_config.py` | The config loader |
| `scripts/dashboard_spec.py` | The widget catalog, spec validation and the default layout |
| `scripts/dashboard_store.py` | Dashboard versions, proposals, apply and rollback (SQLite) |
| `scripts/labmon.py`, `bin/labmon` | The agent-facing CLI |
| `scripts/labmon_ops.py` | The operations shared by the CLI and the MCP server |
| `scripts/mcp_server.py` | The operations as MCP tools: over stdio (`labmon mcp`) and over HTTP (`/mcp`) |
| `scripts/public_mcp.py`, `scripts/oauth_store.py` | The public endpoint for chat apps: OAuth 2.1 with owner approval |
| `scripts/health_checks.py` | HTTP health checks for `http-check` widgets, limited to allowed hosts |
| `scripts/tailnet_identity.py` | Identifies callers with `tailscale whois`; access roles |
| `integrations/claude-code/` | The Claude Code skill |
| `integrations/instructions.md` | The same workflow for any agent's instructions file |
| `docs/providers.md` | Connecting Codex, Gemini CLI, Cursor, VS Code and other agents |
| `assets/js/dashboard.js`, `assets/js/widgets.js` | Render the navigation and pages from the spec |
| `scripts/node_registry.py` | Registry validation, Tailscale comparison and retire |
| `scripts/node_enroll.py` | Bundle, deliver and enroll |
| `agent/prepare_node.py` | Node setup (Linux systemd / macOS launchd) |
| `agent/read_services.py` | The generic read-only service reader |
| `deploy/` | The hub service (systemd user unit, macOS LaunchAgent) and its installer |

The hub collects **only** the nodes in the registry. It connects to the IPv4
address recorded at enrollment, never to an address it discovers. A peer that
is visible on the tailnet is never adopted automatically. Glances responses are
reduced to a fixed set of fields before they are stored or served. Process
lists and command output are never forwarded.

## Security model

The security of LabMon rests on these points. Read them before you install it.

1. **Tailscale is the only authentication.** LabMon has no passwords or user
   accounts of its own. Without an `access` policy, anyone who can reach the
   hub's port on your tailnet can read every page and can create or edit
   projects, tasks and notes. With a policy, the hub asks its own `tailscaled`
   (`tailscale whois`) who each caller is, and gives them only the role that
   the policy names (`read`, `propose` or `write`). Nothing the client sends
   can change who it is. Either way, use
   [Tailscale ACLs/grants](https://tailscale.com/kb/1018/acls) to limit who can
   reach `hub:8187` and the nodes' collector port.
2. **The dashboard binds only to the Tailscale IP.** With `"bind": "tailscale"`
   the hub reads its address from `tailscale ip -4` at startup. It refuses to
   start if it cannot find one, and it never falls back to another interface.
   Wildcard bind addresses are rejected in the config. The node collectors are
   bound the same way.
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
   tailnet devices. LabMon does not terminate TLS itself.
5. **Nodes are read-only and opt-in.** A node exposes only the Glances
   endpoints that LabMon requests: no web UI, no process list, no history. It
   also exposes the service states that you list in `services.json`. The hub
   never runs commands on nodes. It uses SSH only during enrollment, to read
   the manifest, and the node agent installs the hub's key with `restrict`
   and a forced `cat` of that manifest, so the key opens no shell. You can
   remove that line from `~/.ssh/authorized_keys` once the node is enrolled.
6. **Only the hub applies layout changes.** Agents and people with the
   `propose` or `write` role can submit proposals over HTTP (`/mcp`), but no
   role can apply, roll back or reset the layout over HTTP: those tools are
   offered only by `labmon` on the hub, or by `labmon mcp` over stdio there
   (for example through `ssh hub labmon mcp`). The server enforces this, so a
   remote agent cannot skip your approval even if it is told to. The `write`
   role can still edit projects, tasks and notes directly. The spec is plain
   data checked against a fixed widget catalog: it cannot contain HTML or
   scripts, links must be http(s), and all text is escaped when shown. Remote
   MCP at `/mcp` is off unless an `access` policy names who may use it, and it
   checks Host (and Origin, when one is sent) like the rest of the API. A
   proposal based on an older version is refused rather than overwriting
   newer work.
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
8. **Enrollment is verified and approved by a person.** Bundles hold no
   secrets, expire after 24 hours by default, and carry a one-time nonce.
   Identity is checked against Tailscale and `known_hosts`, not against what
   the node reports. The registry, backups and receipts are written with mode
   `0600`.

Report security issues privately to the maintainer before you disclose them
publicly.

## Development

```sh
python3 -m unittest discover -s tests -v    # Python 3.9+, standard library only
node --test tests/js/*.test.mjs             # front-end logic (Node 18+)
```

For a local run with an empty registry:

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
