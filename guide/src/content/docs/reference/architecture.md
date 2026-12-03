---
title: Architecture
description: How the hub, the nodes and the dashboard fit together, and where each part lives in the repository.
---

```text
 browser on the tailnet
        │  HTTP, Tailscale IP only
        ▼
 ┌──────────────────────── hub ────────────────────────┐
 │ scripts/serve.py      static UI + JSON API          │
 │ scripts/tracker_backend.py                          │
 │   ├─ ClusterCollector  polls each registry node     │
 │   └─ TrackerStore      SQLite: projects, tasks,     │
 │                        activity, metric history     │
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

- The **hub** is one Python process that uses only the standard library. It
  serves the dashboard and a JSON API, polls every node in the registry every
  `poll_seconds`, runs health checks and alert rules after each poll, and keeps
  everything in one SQLite file.
- Each **Tailscale node** runs a pinned Glances bound to its Tailscale address,
  plus LabMon's read-only readers for services, facts (clocks, throttling,
  logins) and containers.
- An **SSH node** runs nothing permanently. The hub calls the same readers
  over SSH with a key whose only allowed command prints one reading.
- The **front end** is plain ES modules with no build step. It renders the
  sidebar and pages from the layout spec.
- **Agents** use the `labmon` command on the hub, or the same operations as
  MCP tools over stdio (`labmon mcp`) or over HTTP at `/mcp` inside the
  tailnet.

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
| `scripts/mcp_server.py` | The operations as MCP tools, over stdio and HTTP |
| `scripts/public_mcp.py`, `scripts/oauth_store.py` | The public endpoint for chat apps: OAuth 2.1 with owner approval |
| `scripts/health_checks.py` | Health checks, limited to allowed hosts |
| `scripts/tailnet_identity.py` | Identifies callers with `tailscale whois`; access roles |
| `scripts/node_registry.py` | Registry validation, Tailscale comparison and retire |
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
