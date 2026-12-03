# Driving LabMon with an agent

LabMon is designed so that you change the dashboard by asking an agent, not by
editing config files yourself. The agent works through the `labmon` command
on the hub:

1. It reads what is possible.
2. It writes a new layout as a **proposal**.
3. It gives you a preview link.
4. It applies the proposal only when you agree.

Every applied change becomes a version that you can roll back.

Phase 1 covers the layout (pages, navigation, widgets) and the existing data
(nodes, services, projects, tasks, notes). New data sources come later.

## Where the agent runs

`labmon` must run on the hub, because it reads the hub's config and state.
There are two ways to set this up:

- Run the agent on the hub itself.
- Run the agent anywhere you have SSH access to the hub, and prefix each
  command, for example `ssh hub labmon describe`.

`deploy/install-hub.sh` links the command into `~/.local/bin/labmon`.

## Connect over MCP (recommended)

`labmon mcp` serves the same operations as MCP tools over stdio. The client
starts it through SSH, so LabMon opens no extra network port and the agent
acts with your SSH account on the hub. SSH must log in without a prompt
(key-based, no passphrase prompt), because the client cannot answer one.

**Claude Code:**

```sh
claude mcp add --scope user labmon -- ssh hub labmon mcp
```

If `labmon` is not on the hub's PATH for non-interactive SSH, use the full
path, for example `ssh hub ~/LabMon/bin/labmon mcp`.

**Codex CLI** (`~/.codex/config.toml`):

```toml
[mcp_servers.labmon]
command = "ssh"
args = ["hub", "labmon", "mcp"]
```

**Gemini CLI and other JSON-configured clients** (`mcpServers` in their
settings file):

```json
{"mcpServers": {"labmon": {"command": "ssh", "args": ["hub", "labmon", "mcp"]}}}
```

The tools are `describe`, `dashboard_get`, `dashboard_validate`,
`dashboard_propose`, `dashboard_show`, `dashboard_apply`,
`dashboard_discard`, `dashboard_history`, `dashboard_rollback`,
`dashboard_reset`, `projects_list`, `tasks_list`, `project_add`,
`project_update`, `task_add`, `task_update`, `task_delete` and `note_add`.

- Read-only tools are marked read-only. `dashboard_apply`, `dashboard_rollback`,
  `dashboard_reset` and `task_delete` are marked destructive, so clients that
  ask before risky calls will ask.
- The client's name (for example `claude-code`) is recorded as the author of
  each change.

**Claude Code skill.** To teach Claude Code the workflow, copy
`integrations/claude-code/skills/labmon` to `~/.claude/skills/labmon`. It uses
the MCP tools when they are connected and the CLI otherwise.

## Remote MCP inside your tailnet

The hub can also serve the MCP tools over HTTP at `/mcp`, so agents on any of
your devices can connect without SSH keys. Turn it on with an access policy
in the hub config. The policy names Tailscale logins and gives each one a
role:

```json
"access": {"users": {"you@example.com": "write", "*": "read"}}
```

| Role | Allows |
|---|---|
| `read` | View the dashboard and use read-only tools. |
| `propose` | Also `dashboard_propose` and `dashboard_discard`. |
| `write` | Also edit projects, tasks and notes (web and MCP). |

`"*"` means any user on your tailnet. `"local"` means requests from the hub
machine itself. Tagged devices act for no user and get no role.

The hub identifies each caller by asking its own `tailscaled`
(`tailscale whois`). Clients send no token, and nothing they send can change
who they are. The caller's login is recorded as the author of each change.
`tools/list` shows only the tools that the caller's role allows.

No role can apply, roll back or reset the layout over HTTP. `dashboard_apply`,
`dashboard_rollback` and `dashboard_reset` are offered only over stdio on the
hub (`labmon mcp`, for example through `ssh hub labmon mcp`). A remote agent
proposes and gives you the preview link; you apply with
`labmon dashboard apply <id>` on the hub. This is enforced by the server, not
only by instructions to the agent.

```sh
claude mcp add --scope user --transport http labmon http://hub.<tailnet>:8187/mcp
```

Other clients take the same URL as a "streamable HTTP" MCP server. The
endpoint is reachable only inside your tailnet. Chat apps such as ChatGPT,
Claude.ai and Grok connect from their own cloud, so they use the separate
public endpoint instead (off by default; read and propose only). See
[providers.md](providers.md#chat-apps-chatgpt-claudeai-grok-and-others).

## The workflow (for the agent)

Every command prints one JSON document. A non-zero exit code means it failed.

```sh
labmon describe                       # widget catalog, options, metrics, nodes, projects
labmon dashboard get > spec.json      # the live spec and its version
# ...edit spec.json...
labmon dashboard validate spec.json   # errors with exact paths; warnings for missing nodes/projects
labmon --author claude-code dashboard propose spec.json --note "Add a disk chart for nas"
#   -> {"id": "1a2b3c4d", "preview": "http://hub.<tailnet>:8187/index.html?proposal=1a2b3c4d", "diff": "..."}
labmon dashboard apply 1a2b3c4d       # only after the user approves
```

The agent should follow these rules:

- **Always propose first and share the preview link.** Apply only when the
  user says so, unless they have told you to apply your own changes directly.
- **Start from the current spec** (`dashboard get`). Change only what was
  asked for, and keep the user's other pages and widgets.
- **If `apply` fails with `stale_proposal`**, the layout changed after you
  proposed. Run `dashboard get` again, redo the edit, and propose again.
  Never force anything.
- **Use only widgets from `describe`.** The spec is data. HTML, scripts and
  unknown fields are rejected.
- **Write a short `--note`** saying what changed and why. It appears in the
  dashboard's activity feed and in `dashboard history`.
- **Undo with** `labmon dashboard rollback <version>` or
  `labmon dashboard reset` (the built-in default). Both add a new version;
  history is never deleted.
- **Never edit the SQLite database or the state files directly.**

Tracker updates use the same command:

```sh
labmon projects | labmon tasks
labmon project add '{"name": "Backups", "node": "nas", "status": "active"}'
labmon project update <id> '{"nextAction": "Rotate the old snapshots"}'
labmon task add '{"projectId": "<id>", "title": "Check retention", "priority": "high"}'
labmon task update <id> '{"status": "done"}'
labmon note add <project-id> "Backup ran 42 min; disk at 62%"
```

## The spec in one example

```json
{
  "schema": 1,
  "title": "LabMon",
  "nav": ["home", "ops", "nodes", "services", "projects", "tasks", "activity"],
  "pages": [
    {"id": "home", "title": "Home", "widgets": [
      {"type": "summary"},
      {"type": "attention"},
      {"type": "metric-chart", "node": "nas", "metric": "diskPercent", "range": "24h", "width": "half"},
      {"type": "service-list", "status": "problem", "title": "Problems", "width": "half"},
      {"type": "node-grid", "title": "Nodes"}
    ]},
    {"id": "ops", "title": "Ops", "widgets": [
      {"type": "cluster-totals"},
      {"type": "task-list", "title": "Open tasks"},
      {"type": "links", "title": "Bookmarks", "items": [{"label": "Tailscale", "url": "https://login.tailscale.com/admin"}]}
    ]}
  ]
}
```

**Health checks.** An `http-check` widget lists URLs that the hub probes
after every poll. It shows up or down, the status code and the response time,
and a failed check appears in the attention list:

```json
{"type": "http-check", "title": "Sites", "checks": [
  {"label": "Website", "url": "https://nas.<tailnet>/", "expect": 200},
  {"label": "Jellyfin", "url": "http://nas:8096/health"}
]}
```

The hub only probes registered nodes (by id, Tailscale name or address) and
the hosts that the operator lists in `check_hosts` in the hub config.
`describe` returns the allowed hosts, and a proposal that targets any other
host is rejected. Agents cannot widen this list, because it is not part of
the spec.

Built-in pages (`nodes`, `services`, `projects`, `tasks`, `activity`) can be
reordered in `nav` or removed from it. They stay reachable by link. Two
widgets in a row with `"width": "half"` share a line.

## Using a specific agent

For full setup per client, see [providers.md](providers.md).

- **Claude Code.** Add the MCP server and the skill (see above), then ask in
  plain words, for example: *"Add a 24-hour disk chart for the NAS to the home
  page and show me a preview."* Without MCP, it can use the `labmon` CLI over
  SSH just as well.
- **Codex CLI, Gemini CLI and other MCP-capable agents.** Add the MCP server
  with the config above. Agents with only a shell can use the CLI; point them
  at this guide from `AGENTS.md` or `GEMINI.md`.
- **Chat-only assistants (ChatGPT, Grok, Gemini, DeepSeek in a browser).**
  Paste the output of `labmon describe` and `labmon dashboard get`, and ask
  for a new spec. Then run `labmon dashboard propose` with the reply yourself.
  Or turn on LabMon's public endpoint, which is limited to reading and
  proposing; see [providers.md](providers.md#chat-apps-chatgpt-claudeai-grok-and-others).
