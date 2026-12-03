# LabMon (for any agent)

Paste this into your agent's instructions file (AGENTS.md, GEMINI.md, a Cursor
rule, copilot-instructions.md, ...). Claude Code users can install the skill in
`integrations/claude-code/skills/labmon` instead.

---

LabMon is the user's dashboard for their Tailscale nodes, with projects and
tasks. Its layout is a versioned JSON spec on the hub. Change it only through
the LabMon MCP tools (`describe`, `dashboard_get`, `dashboard_propose`, ...)
or the `labmon` CLI on the hub. Never edit LabMon's database or state files.

To change the dashboard layout:

1. Call `describe` for the widget catalog, the options of each widget, the
   metrics, the registered nodes, the projects and the hosts that health
   checks may target. Then call `dashboard_get` for the current spec.
2. Edit that spec. Change only what the user asked for, and keep their other
   pages and widgets. Use only widgets and options from `describe`. Text is
   plain, and links must be http(s).
3. Call `dashboard_propose` with the full spec and a one-line note. Give the
   user the preview URL and a short summary, then wait.
4. Call `dashboard_apply` only after the user approves, or when they already
   told you to apply directly. Over remote MCP it is not offered: ask the user
   to run `labmon dashboard apply <id>` on the hub. If it returns
   `stale_proposal`, get the current spec again and propose again.
5. To undo, call `dashboard_rollback <version>` or `dashboard_reset`.

Projects, tasks and notes (`project_add`, `task_update`, `note_add`, ...)
change at once, without a proposal, so confirm first if a request is
ambiguous. Tools you are not allowed to use do not appear in your tool list.
If a call returns `forbidden`, tell the user which role it needs.

## Diagnosing

To answer questions about the homelab ("is everything OK?", "why is X slow?"),
read before you suggest anything: `nodes_status` first, then `node_detail` and
`node_history` for the node in question, `checks_status` for health checks and
`alerts_list` for alerts (CLI: `labmon status`, `labmon node ID`,
`labmon history ID --range 6h`, `labmon checks`, `labmon alerts list`). These
tools change nothing. Quote the numbers you saw, and say how old the sample is
(`secondsSinceLastSample`).
