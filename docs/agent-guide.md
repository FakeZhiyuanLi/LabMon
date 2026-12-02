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

Built-in pages (`nodes`, `services`, `projects`, `tasks`, `activity`) can be
reordered in `nav` or removed from it. They stay reachable by link. Two
widgets in a row with `"width": "half"` share a line.

## Using a specific agent

- **Claude Code.** Give it shell access to the hub (on the hub, or through
  SSH) and ask in plain words, for example: *"Add a 24-hour disk chart for the
  NAS to the home page and show me a preview."* To make it permanent, add one
  line to your `CLAUDE.md`: `Change the LabMon dashboard with the labmon CLI;
  see docs/agent-guide.md.`
- **Codex CLI, Gemini CLI and other agents with a shell.** These work the same
  way. Point them at this guide from `AGENTS.md` or `GEMINI.md`.
- **Chat-only assistants (ChatGPT, Grok, Gemini, DeepSeek in a browser).**
  Paste the output of `labmon describe` and `labmon dashboard get`, and ask
  for a new spec. Then run `labmon dashboard propose` with the reply yourself.
  A planned MCP server will let MCP-capable clients call these operations
  directly.
