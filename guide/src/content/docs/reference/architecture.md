---
title: Architecture
description: How the hub, the nodes and the dashboard fit together, and where each part lives in the repository.
---

```text
  browser, phone       agents (MCP, CLI)
        │ HTTP, tailnet only   │ SSH or /mcp
        ▼                      ▼
 ┌──────────────── hub ───────────────┐
 │ serve.py: dashboard + JSON API     │
 │ collector: polls every node        │
 │ health checks, alert rules         │
 │ SQLite: history, projects, layouts │
 └──┬──────────────┬───────────────┬──┘
    │ Glances API  │ SSH, forced   │ ntfy, webhook,
    ▼ :61208       ▼ command       ▼ Telegram, email
 Tailscale node  SSH node
 Glances +       readers run
 readers         per poll
```

- The **hub** is one Python process that uses only the standard library. It
  serves the dashboard and a JSON API, reads every node in the registry every
  `poll_seconds` (each node on its own schedule, at most 32 at once), runs
  health checks and alert rules on their own timer, and keeps everything in
  one SQLite file.
- Each **Tailscale node** runs a pinned Glances bound to its Tailscale address,
  plus LabMon's read-only readers for services, facts (clocks, throttling,
  logins, GPUs), containers, processes and storage health (pools, RAID, SMART).
- An **SSH node** runs nothing permanently. The hub calls the same readers
  over SSH with a key whose only allowed command prints one reading.
- The **front end** is plain ES modules with no build step. It renders the
  sidebar and pages from the layout spec.
- **Agents** use the `labmon` command on the hub, or the same operations as
  MCP tools over stdio (`labmon mcp`) or over HTTP at `/mcp` inside the
  tailnet. Chat apps can use an optional, separate endpoint on
  `127.0.0.1:8188`, reached through Tailscale Funnel.
- **Alerts** go out through ntfy, a webhook (plain, Discord, Slack, Gotify or
  Apprise), Telegram or email after each poll.

The hub collects **only** the nodes in the registry. It connects to the IPv4
address recorded at enrollment, never to an address it discovers. A peer that
is visible on the tailnet is never adopted automatically.

## In the repository

| Path | What it is |
|---|---|
| `index.html`, `assets/` | The front end: plain ES modules with no build step |
| `scripts/serve.py` | The HTTP server, with Host and Origin checks |
| `scripts/tracker_backend.py` | The collector, sanitising and SQLite store |
| `scripts/labmon_config.py` | The config loader |
| `scripts/dashboard_spec.py` | The widget catalog, spec validation and the default layout |
| `scripts/dashboard_store.py` | Dashboard versions, proposals, apply and rollback |
| `scripts/labmon.py`, `bin/labmon` | The CLI for people and agents |
| `scripts/labmon_ops.py` | The operations shared by the CLI and the MCP server |
| `scripts/labmon_hooks.py` | `labmon hooks install`: adds the agent hooks to Claude Code and Codex |
| `scripts/mcp_server.py` | The operations as MCP tools, over stdio and HTTP |
| `scripts/public_mcp.py`, `scripts/oauth_store.py` | The public endpoint for chat apps: OAuth 2.1 with owner approval |
| `scripts/health_checks.py` | Health checks, limited to allowed hosts |
| `scripts/tailnet_identity.py` | Identifies callers with `tailscale whois`; access roles and tag entries |
| `scripts/access_tokens.py` | Access tokens for agents and scripts Tailscale cannot identify (hashes only) |
| `scripts/node_registry.py` | Registry validation, Tailscale comparison and retire |
| `agent/glances-requirements.txt`, `scripts/check_pins.py` | The collector's pinned packages, and a check of them against PyPI's advisories |
| `scripts/node_enroll.py` | Bundle, deliver, enroll, and SSH nodes |
| `agent/prepare_node.py` | Node setup (Linux systemd, macOS launchd) |
| `agent/read_services.py` | The read-only service reader |
| `deploy/` | The hub service (systemd user unit, macOS LaunchAgent) and its installer |
| `integrations/` | The Claude Code skill and instructions for other agents |
| `guide/` | This guide (Astro Starlight) |
| `site/` | The project home page, labmon.betanine.dev |

## Development

```sh
python3 -m unittest discover -s tests -v    # Python 3.9+, standard library only
node --test tests/js/*.test.mjs             # front-end logic (Node 18+)
```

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
