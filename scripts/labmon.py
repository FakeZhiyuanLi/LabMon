#!/usr/bin/env python3
"""labmon: change the LabMon dashboard and tracker from the hub's shell.

Built for agents (Claude Code, Codex, Gemini CLI, ...) as much as for people:
every command prints one JSON document on stdout and exits non-zero on
failure. Run it on the hub (or over SSH: ``ssh hub labmon describe``).

Dashboard layout (always proposal -> preview -> apply):
  describe                          widgets, options, pages, nodes and projects
  dashboard get [--version N]       the current (or an older) spec
  dashboard validate FILE|-         check a spec without storing it
  dashboard propose FILE|- --note   store a proposal; prints a preview URL and diff
  dashboard show ID                 a proposal and its status
  dashboard apply ID                make a proposal the live layout
  dashboard discard ID              drop a proposal
  dashboard history                 applied versions, newest first
  dashboard rollback VERSION        re-apply an older version (as a new version)
  dashboard reset                   go back to the built-in default layout

Tracker data:
  projects | tasks                  list as JSON
  project add JSON | project update ID JSON
  task add JSON    | task update ID JSON | task delete ID
  note add PROJECT_ID TEXT
"""
from __future__ import annotations

import argparse
import difflib
import ipaddress
import json
import os
from pathlib import Path
import sys

from dashboard_spec import SpecError, describe as describe_catalog, validate
from dashboard_store import DashboardError, DashboardStore
from labmon_config import ConfigError, load_config
from node_registry import RegistryError
from tracker_backend import APIError, TrackerStore, load_node_config

MAX_INPUT_BYTES = 256 * 1024


class CLIError(Exception):
    pass


class Context:
    """Opens the hub's stores the same way the server does."""

    def __init__(self, config_path=None, author=None):
        self.config = load_config(config_path)
        self.nodes = load_node_config(self.config.registry, self.config.tailnet_domain, self.config.collector_port)
        self.store = TrackerStore(self.config.state_dir, node_ids=[n["id"] for n in self.nodes])
        self.dashboard = DashboardStore(self.store)
        self.author = author or os.environ.get("LABMON_AUTHOR") or "cli"

    @property
    def node_ids(self):
        return [n["id"] for n in self.nodes]

    def project_ids(self):
        return [p["id"] for p in self.store.projects()]

    def base_url(self):
        if self.config.bind == "tailscale":
            host = self.config.hub_hostname
        else:
            host = self.config.bind if ipaddress.ip_address(self.config.bind).version == 4 else f"[{self.config.bind}]"
        return f"http://{host}:{self.config.port}"


def read_json(source):
    """A JSON value from a file path, '-' for stdin, or inline JSON text."""
    if source == "-":
        raw = sys.stdin.read(MAX_INPUT_BYTES + 1)
    elif source.lstrip().startswith(("{", "[")):
        raw = source
    else:
        path = Path(source).expanduser()
        if not path.is_file():
            raise CLIError(f"no such file: {path}")
        raw = path.read_text(encoding="utf-8")
    if len(raw) > MAX_INPUT_BYTES:
        raise CLIError(f"input is larger than {MAX_INPUT_BYTES} bytes")
    try:
        return json.loads(raw)
    except json.JSONDecodeError as error:
        raise CLIError(f"input is not valid JSON: {error}") from error


def spec_diff(old, new):
    lines = difflib.unified_diff(json.dumps(old, indent=2).splitlines(), json.dumps(new, indent=2).splitlines(),
                                 "current", "proposed", lineterm="", n=2)
    return "\n".join(lines)


# ---- dashboard ---------------------------------------------------------------

def cmd_describe(ctx, args):
    current = ctx.dashboard.current()
    return {**describe_catalog(),
            "current_version": current["version"],
            "nodes": [{"id": n["id"], "name": n["name"], "role": n["role"]} for n in ctx.nodes],
            "projects": [{"id": p["id"], "name": p["name"], "status": p["status"], "node": p["node"]} for p in ctx.store.projects()],
            "preview_url_template": ctx.base_url() + "/index.html?proposal=<id>"}


def cmd_get(ctx, args):
    return ctx.dashboard.version(args.version) if args.version is not None else ctx.dashboard.current()


def cmd_validate(ctx, args):
    warnings = validate(read_json(args.spec), ctx.node_ids, ctx.project_ids())
    return {"valid": True, "warnings": warnings}


def cmd_propose(ctx, args):
    spec = read_json(args.spec)
    current = ctx.dashboard.current()
    result = ctx.dashboard.propose(spec, note=args.note, author=ctx.author, known_nodes=ctx.node_ids, known_items=ctx.project_ids())
    return {**result, "preview": f"{ctx.base_url()}/index.html?proposal={result['id']}",
            "apply": f"labmon dashboard apply {result['id']}", "diff": spec_diff(current["spec"], spec)}


def cmd_show(ctx, args):
    return ctx.dashboard.proposal(args.id)


def cmd_apply(ctx, args):
    return ctx.dashboard.apply(args.id)


def cmd_discard(ctx, args):
    return ctx.dashboard.discard(args.id)


def cmd_history(ctx, args):
    return {"current": ctx.dashboard.current()["version"], "versions": ctx.dashboard.history()}


def cmd_rollback(ctx, args):
    return ctx.dashboard.rollback(args.version, author=ctx.author)


def cmd_reset(ctx, args):
    return ctx.dashboard.rollback(0, author=ctx.author)


# ---- tracker -----------------------------------------------------------------

def cmd_projects(ctx, args):
    return {"projects": ctx.store.projects()}


def cmd_tasks(ctx, args):
    return {"tasks": ctx.store.tasks()}


def _with_revision(ctx, kind, ident, fields):
    """Apply fields on top of the record's current revision (CLI edits are explicit)."""
    if not isinstance(fields, dict):
        raise CLIError("expected a JSON object of fields")
    table = ctx.store.projects() if kind == "project" else ctx.store.tasks()
    current = next((row for row in table if row["id"] == ident), None)
    if current is None:
        raise CLIError(f"no {kind} with id {ident}")
    return ctx.store.update(kind, ident, {**fields, "revision": current["revision"]})


def cmd_project(ctx, args):
    if args.action == "add":
        return {"project": ctx.store.create_project(read_json(args.json))}
    return {"project": _with_revision(ctx, "project", args.id, read_json(args.json))}


def cmd_task(ctx, args):
    if args.action == "add":
        return {"task": ctx.store.create_task(read_json(args.json))}
    if args.action == "update":
        return {"task": _with_revision(ctx, "task", args.id, read_json(args.json))}
    task = next((t for t in ctx.store.tasks() if t["id"] == args.id), None)
    if task is None:
        raise CLIError(f"no task with id {args.id}")
    ctx.store.delete_task(args.id, task["revision"])
    return {"deleted": args.id}


def cmd_note(ctx, args):
    return {"note": ctx.store.add_note({"projectId": args.project, "text": args.text})}


def build_parser():
    parser = argparse.ArgumentParser(prog="labmon", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", help="hub config (default: $LABMON_CONFIG or ~/.config/labmon/config.json)")
    parser.add_argument("--author", help="who is making the change, e.g. claude-code (default: $LABMON_AUTHOR or cli)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("describe", help="everything needed to write a dashboard spec").set_defaults(run=cmd_describe)

    dash = sub.add_parser("dashboard", help="view and change the dashboard layout").add_subparsers(dest="action", required=True)
    get = dash.add_parser("get", help="print the current spec")
    get.add_argument("--version", type=int)
    get.set_defaults(run=cmd_get)
    for name, run, help_text in (("validate", cmd_validate, "check a spec"), ("propose", cmd_propose, "store a proposal for preview")):
        p = dash.add_parser(name, help=help_text)
        p.add_argument("spec", help="file path, '-' for stdin, or inline JSON")
        if name == "propose":
            p.add_argument("--note", default="", help="one line: what changed and why")
        p.set_defaults(run=run)
    for name, run in (("show", cmd_show), ("apply", cmd_apply), ("discard", cmd_discard)):
        p = dash.add_parser(name)
        p.add_argument("id", help="proposal id")
        p.set_defaults(run=run)
    dash.add_parser("history").set_defaults(run=cmd_history)
    rollback = dash.add_parser("rollback")
    rollback.add_argument("version", type=int)
    rollback.set_defaults(run=cmd_rollback)
    dash.add_parser("reset", help="return to the built-in default layout").set_defaults(run=cmd_reset)

    sub.add_parser("projects").set_defaults(run=cmd_projects)
    sub.add_parser("tasks").set_defaults(run=cmd_tasks)
    project = sub.add_parser("project").add_subparsers(dest="action", required=True)
    p = project.add_parser("add")
    p.add_argument("json")
    p = project.add_parser("update")
    p.add_argument("id")
    p.add_argument("json")
    for p in project.choices.values():
        p.set_defaults(run=cmd_project)
    task = sub.add_parser("task").add_subparsers(dest="action", required=True)
    p = task.add_parser("add")
    p.add_argument("json")
    p = task.add_parser("update")
    p.add_argument("id")
    p.add_argument("json")
    p = task.add_parser("delete")
    p.add_argument("id")
    for p in task.choices.values():
        p.set_defaults(run=cmd_task)
    note = sub.add_parser("note").add_subparsers(dest="action", required=True)
    p = note.add_parser("add")
    p.add_argument("project")
    p.add_argument("text")
    p.set_defaults(run=cmd_note)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        ctx = Context(args.config, args.author)
        result = {"ok": True, **args.run(ctx, args)}
        code = 0
    except SpecError as error:
        result, code = {"ok": False, "error": "invalid_spec", "problems": error.problems}, 2
    except (DashboardError, APIError) as error:
        result, code = {"ok": False, "error": error.code, "message": error.message}, 2
    except (CLIError, ConfigError, RegistryError) as error:
        result, code = {"ok": False, "error": "usage", "message": str(error)}, 2
    print(json.dumps(result, indent=2))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
