#!/usr/bin/env python3
"""labmon: change the LabMon dashboard and tracker from the hub's shell.

Built for agents (Claude Code, Codex, Gemini CLI, ...) as much as for people.
Every command prints one JSON document on stdout and exits non-zero on
failure. Run it on the hub (or over SSH: ``ssh hub labmon describe``).

Dashboard layout (always propose, then preview, then apply):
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
  projects                          list projects
  agents                            coding agents: which need you, which work, which finished
  tasks                             list tasks
  project add JSON                  add a project
  project update ID JSON            change a project
  task add JSON                     add a task
  task update ID JSON               change a task
  task delete ID                    delete a task
  project context [ID|NAME] [--path P --remote R]
                                    a project's shared context for an agent
  note add PROJECT_ID TEXT [--handoff]
                                    add a note (or an end-of-session handoff)

Service catalog (cards say what runs where and how to use it):
  catalog list [--query Q] [--kind K] [--node N] [--tag T]
                                    search the cards
  catalog show SERVICE              one card in full, with its health
  catalog publish FILE|- --note     propose a card (new, or a new version)
  catalog retire SERVICE --note     propose removing a card
  catalog pending                   proposals waiting for approval
  catalog proposal ID               one proposal with its card
  catalog approve ID                publish or retire a card as proposed
  catalog discard ID                drop a proposal

Live state (read only):
  status                            every node: reachable, metrics, failed services
  node ID                           one node in detail
  history NODE [--range R]          metric history (1h 6h 24h 7d 30d 90d)
  checks                            health checks with uptime
  lifecycle                         last activity of projects, services and containers; sunset candidates
  alerts list                       alerts and the rules in effect
  alerts test                       send a test notification to every target
  alerts mute [--node ID] [--match PATTERN] --hours N [--note TEXT]
                                    keep alert messages back for a while (maintenance, a sleeping laptop)
  alerts mutes                      the mutes in effect
  alerts unmute ID                  end a mute now
                                    (alerts silence, silences and unsilence are the same commands)
  tailnet                           every device on the tailnet

Backups and export:
  backup [--output FILE]            database, config and registry as a private .tar.gz
  export                            projects, tasks, notes and layouts as JSON

Try it:
  demo [--port 8190]                a hub with made-up nodes on 127.0.0.1, no setup needed

Set it up (works before LabMon is installed; see SETUP.md):
  setup check [--json]              can this machine be the hub, and what can it monitor?
  setup ssh-check USER@HOST         can a machine without Tailscale be a node?
  setup acl                         Tailscale grants that let only the hub read the nodes

Agents over MCP:
  mcp                               serve the same operations over stdio (MCP)
  mcp-config                        ready-to-paste settings for Claude Code, Codex and others

Agent hooks (run on the machine where Claude Code or Codex runs; no hub config needed):
  hooks install --claude|--codex --url URL [--dry-run]
                                    add LabMon's hooks to the agent's settings (backed up first)

Access tokens for agents and scripts Tailscale cannot identify (needs an access policy):
  token add NAME --role ROLE        make a token (read, propose or write); printed once, only its hash is kept
  token list                        token names, roles and when they were made
  token revoke NAME                 stop accepting a token at once

Chat apps on the public endpoint (see public_mcp in the config):
  connect list                      pending requests and connected apps
  connect approve CODE              allow an app's access request
  connect deny CODE                 refuse an app's access request
  connect revoke CLIENT_ID          disconnect an app and invalidate its tokens
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

import labmon_ops as ops

MAX_INPUT_BYTES = 256 * 1024


def read_json(source):
    """A JSON value from a file path, '-' for stdin, or inline JSON text."""
    if source == "-":
        raw = sys.stdin.read(MAX_INPUT_BYTES + 1)
    elif source.lstrip().startswith(("{", "[")):
        raw = source
    else:
        path = Path(source).expanduser()
        if not path.is_file():
            raise ops.OpError(f"no such file: {path}")
        raw = path.read_text(encoding="utf-8")
    if len(raw) > MAX_INPUT_BYTES:
        raise ops.OpError(f"input is larger than {MAX_INPUT_BYTES} bytes")
    try:
        return json.loads(raw)
    except json.JSONDecodeError as error:
        raise ops.OpError(f"input is not valid JSON: {error}") from error


# Each CLI command: (operation, function from parsed args to its arguments).
COMMANDS = {
    "describe": (ops.describe, lambda a: ()),
    "dashboard get": (ops.dashboard_get, lambda a: (a.version,)),
    "dashboard validate": (ops.dashboard_validate, lambda a: (read_json(a.spec),)),
    "dashboard propose": (ops.dashboard_propose, lambda a: (read_json(a.spec), a.note)),
    "dashboard show": (ops.dashboard_show, lambda a: (a.id,)),
    "dashboard apply": (ops.dashboard_apply, lambda a: (a.id,)),
    "dashboard discard": (ops.dashboard_discard, lambda a: (a.id,)),
    "dashboard history": (ops.dashboard_history, lambda a: ()),
    "dashboard rollback": (ops.dashboard_rollback, lambda a: (a.version,)),
    "dashboard reset": (ops.dashboard_reset, lambda a: ()),
    "projects": (ops.projects_list, lambda a: ()),
    "agents": (ops.agents_status, lambda a: ()),
    "tasks": (ops.tasks_list, lambda a: ()),
    "project add": (ops.project_add, lambda a: (read_json(a.json),)),
    "project update": (ops.project_update, lambda a: (a.id, read_json(a.json))),
    "task add": (ops.task_add, lambda a: (read_json(a.json),)),
    "task update": (ops.task_update, lambda a: (a.id, read_json(a.json))),
    "task delete": (ops.task_delete, lambda a: (a.id,)),
    "note add": (ops.note_add, lambda a: (a.project, a.text, "handoff" if a.handoff else "note")),
    "project context": (ops.project_context, lambda a: (a.project or "", a.path, a.remote, a.home, a.host, a.notes, a.repo_root)),
    "catalog list": (ops.catalog_list, lambda a: (a.query, a.kind, a.node, a.tag)),
    "catalog show": (ops.catalog_get, lambda a: (a.service,)),
    "catalog publish": (ops.catalog_publish, lambda a: (read_json(a.card), a.note)),
    "catalog retire": (ops.catalog_retire, lambda a: (a.service, a.note)),
    "catalog pending": (ops.catalog_proposals, lambda a: ()),
    "catalog proposal": (ops.catalog_show, lambda a: (a.id,)),
    "catalog approve": (ops.catalog_approve, lambda a: (a.id,)),
    "catalog discard": (ops.catalog_discard, lambda a: (a.id,)),
    "status": (ops.nodes_status, lambda a: ()),
    "node": (ops.node_detail, lambda a: (a.id,)),
    "history": (ops.node_history, lambda a: (a.node, a.range)),
    "checks": (ops.checks_status, lambda a: ()),
    "lifecycle": (ops.lifecycle_status, lambda a: ()),
    "alerts list": (ops.alerts_list, lambda a: ()),
    "alerts test": (ops.alerts_test, lambda a: ()),
    "alerts mute": (ops.alerts_mute, lambda a: (a.node, a.match, a.hours, a.note)),
    "alerts mutes": (ops.alerts_mutes, lambda a: ()),
    "alerts unmute": (ops.alerts_unmute, lambda a: (a.id,)),
    "tailnet": (ops.tailnet_list, lambda a: ()),
    "backup": (ops.backup, lambda a: (a.output,)),
    "export": (ops.export, lambda a: ()),
    "mcp-config": (ops.mcp_config, lambda a: ()),
    "token add": (ops.token_add, lambda a: (a.name, a.role)),
    "token list": (ops.token_list, lambda a: ()),
    "token revoke": (ops.token_revoke, lambda a: (a.name,)),
    "connect list": (ops.connect_list, lambda a: ()),
    "connect approve": (ops.connect_approve, lambda a: (a.code,)),
    "connect deny": (ops.connect_deny, lambda a: (a.code,)),
    "connect revoke": (ops.connect_revoke, lambda a: (a.client_id,)),
}


def _group(sub, name, help_text=None):
    return sub.add_parser(name, help=help_text).add_subparsers(dest="action", required=True)


# Other names for the same command.
ALIASES = {"alerts silence": "alerts mute", "alerts silences": "alerts mutes", "alerts unsilence": "alerts unmute"}


def build_parser():
    parser = argparse.ArgumentParser(prog="labmon", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", help="hub config (default: $LABMON_CONFIG or ~/.config/labmon/config.json)")
    parser.add_argument("--author", help="who is making the change, e.g. claude-code (default: $LABMON_AUTHOR or cli)")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("describe", "projects", "agents", "tasks", "status", "checks", "lifecycle", "tailnet", "export", "mcp-config"):
        sub.add_parser(name)
    sub.add_parser("node").add_argument("id")
    history = sub.add_parser("history")
    history.add_argument("node")
    history.add_argument("--range", default="1h", choices=("1h", "6h", "24h", "7d", "30d", "90d"))
    sub.add_parser("backup").add_argument("--output", help="archive path (default ~/labmon-backup-<time>.tar.gz)")
    alerts = _group(sub, "alerts", "alerts and notifications")
    alerts.add_parser("list")
    alerts.add_parser("test", help="send a test message to every notification target")
    mute = alerts.add_parser("mute", aliases=["silence"], help="keep the messages of a node's alerts, or of matching alert keys, back for a while")
    mute.add_argument("--node", help="node id: every alert about this node")
    mute.add_argument("--match", help='alert key pattern (* and ?), e.g. "node:nas:service:*" or "check:*"')
    mute.add_argument("--hours", type=float, required=True, help="how long, up to 720")
    mute.add_argument("--note", default="", help="one line: why")
    alerts.add_parser("mutes", aliases=["silences"], help="the mutes in effect")
    alerts.add_parser("unmute", aliases=["unsilence"], help="end a mute now").add_argument("id", help="mute id (see alerts mutes)")
    sub.add_parser("mcp", help="serve LabMon's operations to an MCP client over stdio")

    dash = _group(sub, "dashboard", "view and change the dashboard layout")
    dash.add_parser("get").add_argument("--version", type=int)
    for name in ("validate", "propose"):
        p = dash.add_parser(name)
        p.add_argument("spec", help="file path, '-' for stdin, or inline JSON")
        if name == "propose":
            p.add_argument("--note", default="", help="one line: what changed and why")
    for name in ("show", "apply", "discard"):
        dash.add_parser(name).add_argument("id", help="proposal id")
    dash.add_parser("history")
    dash.add_parser("rollback").add_argument("version", type=int)
    dash.add_parser("reset", help="return to the built-in default layout")

    for group, actions in (("project", ("add", "update")), ("task", ("add", "update", "delete"))):
        sub_group = _group(sub, group)
        for action in actions:
            p = sub_group.add_parser(action)
            if action != "add":
                p.add_argument("id")
            if action != "delete":
                p.add_argument("json", help="file path, '-' for stdin, or inline JSON")
        if group == "project":
            context = sub_group.add_parser("context", help="a project's shared context, by id or name, or by folder and Git remote")
            context.add_argument("project", nargs="?", help="project id or exact name")
            for flag in ("path", "remote", "home", "host", "repo-root"):
                context.add_argument("--" + flag, default="")
            context.add_argument("--notes", type=int, default=6)
    catalog = _group(sub, "catalog", "the service catalog")
    listing = catalog.add_parser("list")
    for flag in ("query", "kind", "node", "tag"):
        listing.add_argument("--" + flag, default="")
    catalog.add_parser("show").add_argument("service")
    publish = catalog.add_parser("publish")
    publish.add_argument("card", help="file path, '-' for stdin, or inline JSON")
    publish.add_argument("--note", default="", help="one line: what changed and why")
    retire = catalog.add_parser("retire")
    retire.add_argument("service")
    retire.add_argument("--note", required=True, help="one line: why")
    catalog.add_parser("pending")
    for name in ("proposal", "approve", "discard"):
        catalog.add_parser(name).add_argument("id", help="proposal id")
    token = _group(sub, "token", "access tokens for /mcp and the API")
    add = token.add_parser("add")
    add.add_argument("name", help="what the token is for, e.g. ci-server")
    add.add_argument("--role", required=True, choices=("read", "propose", "write"))
    token.add_parser("list")
    token.add_parser("revoke").add_argument("name")
    connect = _group(sub, "connect", "chat apps on the public MCP endpoint")
    connect.add_parser("list")
    for name in ("approve", "deny"):
        connect.add_parser(name).add_argument("code", help="the code shown on the app's authorization page")
    connect.add_parser("revoke").add_argument("client_id")
    note = _group(sub, "note").add_parser("add")
    note.add_argument("project")
    note.add_argument("text")
    note.add_argument("--handoff", action="store_true", help="an end-of-session handoff for the next agent")
    return parser


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] in (["--version"], ["version"]):
        from labmon_version import describe
        print(f"labmon {describe()}")
        return 0
    if argv[:1] == ["demo"]:  # needs no config, so it skips the usual setup
        import demo
        return demo.main(argv[1:])
    if argv[:1] == ["setup"]:  # runs before LabMon is installed: checks this machine and the tailnet
        import labmon_setup
        return labmon_setup.main(argv[1:])
    if argv[:1] == ["hooks"]:  # runs on an agent's machine, which need not be the hub
        import labmon_hooks
        return labmon_hooks.main(argv[1:])
    args = build_parser().parse_args(argv)
    if args.command == "mcp":
        from mcp_server import serve
        return serve(config_path=args.config, author=args.author)
    key = args.command if not getattr(args, "action", None) else f"{args.command} {args.action}"
    key = ALIASES.get(key, key)
    operation, arguments = COMMANDS[key]

    def call():
        ctx = ops.Context(args.config, args.author)
        return operation(ctx, *arguments(args))
    ok, result = ops.run(call)
    print(json.dumps(result, indent=2))
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
