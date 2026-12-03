"""The operations behind both the labmon CLI and the MCP server.

Each operation takes an open Context and plain values, and returns a dict.
``run`` wraps one call in the shared result envelope:
``{"ok": true, ...}`` on success, or ``{"ok": false, "error": code, ...}``.
"""
from __future__ import annotations

import difflib
import ipaddress
import json
import os

from dashboard_spec import SpecError, describe as describe_catalog, validate
from health_checks import check_hosts as allowed_check_hosts
from dashboard_store import DashboardError, DashboardStore
from labmon_config import ConfigError, load_config
from node_registry import RegistryError
from oauth_store import OAuthError, OAuthStore
from tracker_backend import APIError, TrackerStore, load_node_config

WORKFLOW = (
    "1. describe (or dashboard_get) to see what exists",
    "2. edit the current spec; change only what was asked",
    "3. dashboard_propose with a one-line note; share the preview URL",
    "4. dashboard_apply only after the user approves (over remote MCP, the user applies it on the hub)",
    "5. on stale_proposal: get the current spec again and propose again",
)


class OpError(Exception):
    """A request that cannot be carried out as given."""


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

    @property
    def check_hosts(self):
        return allowed_check_hosts(self.nodes, self.config.tailnet_domain, self.config.check_hosts)

    def project_ids(self):
        return [p["id"] for p in self.store.projects()]

    def base_url(self):
        if self.config.bind == "tailscale":
            host = self.config.hub_hostname
        else:
            host = self.config.bind if ipaddress.ip_address(self.config.bind).version == 4 else f"[{self.config.bind}]"
        return f"http://{host}:{self.config.port}"


def spec_diff(old, new):
    lines = difflib.unified_diff(json.dumps(old, indent=2).splitlines(), json.dumps(new, indent=2).splitlines(),
                                 "current", "proposed", lineterm="", n=2)
    return "\n".join(lines)


def run(fn, *args, **kwargs):
    """Call an operation and return (ok, envelope)."""
    try:
        return True, {"ok": True, **fn(*args, **kwargs)}
    except SpecError as error:
        return False, {"ok": False, "error": "invalid_spec", "problems": error.problems}
    except (DashboardError, APIError) as error:
        return False, {"ok": False, "error": error.code, "message": error.message}
    except OAuthError as error:
        return False, {"ok": False, "error": error.error, "message": error.description}
    except (OpError, ConfigError, RegistryError) as error:
        return False, {"ok": False, "error": "invalid_request", "message": str(error)}


# ---- dashboard ---------------------------------------------------------------

def describe(ctx):
    current = ctx.dashboard.current()
    return {**describe_catalog(),
            "current_version": current["version"],
            "nodes": [{"id": n["id"], "name": n["name"], "role": n["role"]} for n in ctx.nodes],
            "projects": [{"id": p["id"], "name": p["name"], "status": p["status"], "node": p["node"]} for p in ctx.store.projects()],
            "preview_url_template": ctx.base_url() + "/index.html?proposal=<id>",
            "check_hosts": sorted(ctx.check_hosts),
            "workflow": list(WORKFLOW)}


def dashboard_get(ctx, version=None):
    return ctx.dashboard.version(version) if version is not None else ctx.dashboard.current()


def dashboard_validate(ctx, spec):
    return {"valid": True, "warnings": validate(spec, ctx.node_ids, ctx.project_ids(), ctx.check_hosts)}


def dashboard_propose(ctx, spec, note=""):
    current = ctx.dashboard.current()
    result = ctx.dashboard.propose(spec, note=note, author=ctx.author, known_nodes=ctx.node_ids, known_items=ctx.project_ids(),
                                   check_hosts=ctx.check_hosts)
    return {**result, "preview": f"{ctx.base_url()}/index.html?proposal={result['id']}",
            "apply": f"labmon dashboard apply {result['id']}", "diff": spec_diff(current["spec"], spec)}


def dashboard_show(ctx, proposal_id):
    return ctx.dashboard.proposal(proposal_id)


def dashboard_apply(ctx, proposal_id):
    return ctx.dashboard.apply(proposal_id)


def dashboard_discard(ctx, proposal_id):
    return ctx.dashboard.discard(proposal_id)


def dashboard_history(ctx):
    return {"current": ctx.dashboard.current()["version"], "versions": ctx.dashboard.history()}


def dashboard_rollback(ctx, version):
    return ctx.dashboard.rollback(version, author=ctx.author)


def dashboard_reset(ctx):
    return ctx.dashboard.rollback(0, author=ctx.author)


# ---- tracker -----------------------------------------------------------------

def projects_list(ctx):
    return {"projects": ctx.store.projects()}


def tasks_list(ctx):
    return {"tasks": ctx.store.tasks()}


def _fields(value):
    if not isinstance(value, dict):
        raise OpError("expected a JSON object of fields")
    return value


def _update_current(ctx, kind, ident, fields):
    """Apply fields on top of the record's current revision (these edits are explicit)."""
    table = ctx.store.projects() if kind == "project" else ctx.store.tasks()
    current = next((row for row in table if row["id"] == ident), None)
    if current is None:
        raise OpError(f"no {kind} with id {ident}")
    return ctx.store.update(kind, ident, {**_fields(fields), "revision": current["revision"]})


def project_add(ctx, fields):
    return {"project": ctx.store.create_project(_fields(fields))}


def project_update(ctx, project_id, fields):
    return {"project": _update_current(ctx, "project", project_id, fields)}


def task_add(ctx, fields):
    return {"task": ctx.store.create_task(_fields(fields))}


def task_update(ctx, task_id, fields):
    return {"task": _update_current(ctx, "task", task_id, fields)}


def task_delete(ctx, task_id):
    task = next((t for t in ctx.store.tasks() if t["id"] == task_id), None)
    if task is None:
        raise OpError(f"no task with id {task_id}")
    ctx.store.delete_task(task_id, task["revision"])
    return {"deleted": task_id}


def note_add(ctx, project_id, text):
    return {"note": ctx.store.add_note({"projectId": project_id, "text": text})}


# ---- public endpoint for chat apps (owner only; never offered as MCP tools) ----

def connect_list(ctx):
    public = ctx.config.public_mcp
    return {"enabled": public is not None, "url": f"{public.base_url}/mcp" if public else None, **OAuthStore(ctx.store).overview()}


def connect_approve(ctx, code):
    return OAuthStore(ctx.store).decide(code, approve=True)


def connect_deny(ctx, code):
    return OAuthStore(ctx.store).decide(code, approve=False)


def connect_revoke(ctx, client_id):
    return OAuthStore(ctx.store).revoke(client_id)
