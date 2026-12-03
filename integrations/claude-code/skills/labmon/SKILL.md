---
name: labmon
description: Customize or update a LabMon dashboard (Tailscale node monitoring with projects and tasks). Use when the user asks to change, add, remove or rearrange dashboard pages, widgets, charts or links, or to add or update LabMon projects, tasks or notes.
---

# Changing a LabMon dashboard

LabMon's layout is a versioned JSON spec on the hub. You change it through
proposals that the user previews before anything goes live. Never edit LabMon's
database or state files directly.

## Pick the interface

- **MCP tools** (preferred): if tools named `mcp__labmon__*` are available,
  use them: `describe`, `dashboard_get`, `dashboard_validate`,
  `dashboard_propose`, `dashboard_apply`, `dashboard_history`,
  `dashboard_rollback`, `projects_list`, `project_add`, `task_add` and the
  rest.
- **CLI**: otherwise, run `labmon` on the hub (or `ssh <hub> labmon ...`). It
  has the same operations, and every command prints one JSON document.

## Changing the layout

1. Call `describe` to see the widget catalog, the options of each widget, the
   metrics, the registered nodes and the projects.
2. Call `dashboard_get` and start from that spec. Change only what the user
   asked for, and keep their other pages and widgets.
3. Optionally, call `dashboard_validate` to check the spec. Fix every error;
   errors carry exact paths. Warnings about unknown nodes or projects are
   allowed but worth mentioning.
4. Call `dashboard_propose` with the full spec and a one-line `note`.
5. Give the user the `preview` URL from the result, with a short summary of
   the change. Stop there and wait.
6. Call `dashboard_apply` only when the user approves, or when they already
   told you to apply directly. Over remote MCP (HTTP) the apply, rollback and
   reset tools are not offered: ask the user to run
   `labmon dashboard apply <id>` on the hub.
7. If apply returns `stale_proposal`, someone changed the layout in the
   meantime. Get the current spec again, redo the edit, and propose again.
8. To undo, use `dashboard_rollback <version>` or `dashboard_reset`. Find
   versions with `dashboard_history`.

### Spec rules

- Pages live in `pages`. `nav` lists page ids in order; the first one is the
  landing page.
- Built-in pages (`nodes`, `services`, `projects`, `tasks`, `activity`) can be
  reordered or left out of `nav`, but cannot be redefined.
- Use only widget types and options from `describe`. Two consecutive widgets
  with `"width": "half"` share a row.
- Text is plain text, and links must be http(s). Never put HTML or Markdown
  in a spec.

## Projects, tasks and notes

Use `project_add`, `project_update`, `task_add`, `task_update`, `task_delete`
and `note_add`. They take effect immediately, without a proposal, so confirm
first if the request is ambiguous. Look up ids with `projects_list` and
`tasks_list`.

## Diagnosing

To answer questions about the homelab ("is everything OK?", "why is X slow?"),
read before you suggest anything: `nodes_status` first, then `node_detail` and
`node_history` for the node in question, `checks_status` for health checks and
`alerts_list` for alerts (CLI: `labmon status`, `labmon node ID`,
`labmon history ID --range 6h`, `labmon checks`, `labmon alerts list`). These
tools change nothing. Quote the numbers you saw, and say how old the sample is
(`secondsSinceLastSample`).
