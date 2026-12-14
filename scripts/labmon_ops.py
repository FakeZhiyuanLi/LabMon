"""The operations behind both the labmon CLI and the MCP server.

Each operation takes an open Context and plain values, and returns a dict.
``run`` wraps one call in the shared result envelope:
``{"ok": true, ...}`` on success, or ``{"ok": false, "error": code, ...}``.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import difflib
import io
import ipaddress
import json
import os
from pathlib import Path
import sqlite3
import tarfile
import tempfile
import time

from alerts import AlertConfigError, AlertStore, Notifier, describe_targets, mark_asleep
from catalog_store import KINDS, TRUST_NOTE, CatalogError, CatalogStore, summary as card_summary
from dashboard_spec import SpecError, describe as describe_catalog, validate
from health_checks import check_hosts as allowed_check_hosts
from dashboard_store import DashboardError, DashboardStore
import access_tokens
from labmon_config import ConfigError, config_path, identifies_callers, load_config, tailscale_binary
from node_registry import RegistryError
from oauth_store import OAuthError, OAuthStore
from project_context import build_context, find_project
from agent_sessions import AgentError, AgentStore, EVENTS as AGENT_EVENTS, TOOLS as AGENT_TOOLS
from tailnet_devices import TailnetDevices
from tracker_backend import APIError, TrackerStore, load_node_config, parse_time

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
        self.config_file = config_path
        self.config = load_config(config_path)
        self.nodes = load_node_config(self.config.registry, self.config.tailnet_domain, self.config.collector_port)
        self.store = TrackerStore(self.config.state_dir, node_ids=[n["id"] for n in self.nodes], history_days=self.config.history_days)
        self.dashboard = DashboardStore(self.store)
        self.catalog = CatalogStore(self.store)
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
        if self.config.public_origins:  # people open the dashboard through a proxy, tailscale serve or a tunnel
            return self.config.public_origins[0]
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
    except CatalogError as error:
        envelope = {"ok": False, "error": error.code, "message": error.message}
        return False, ({**envelope, "problems": error.problems} if error.problems else envelope)
    except OAuthError as error:
        return False, {"ok": False, "error": error.error, "message": error.description}
    except (OpError, ConfigError, RegistryError) as error:
        return False, {"ok": False, "error": "invalid_request", "message": str(error)}


# ---- dashboard ---------------------------------------------------------------

def describe(ctx):
    current = ctx.dashboard.current()
    return {**describe_catalog(),
            "current_version": current["version"],
            "nodes": [{"id": n["id"], "name": n["name"], "role": n["role"], "tags": n.get("tags") or [], "transport": n.get("transport", "tailscale")}
                      for n in ctx.nodes],
            "projects": [{"id": p["id"], "name": p["name"], "status": p["status"], "node": p["node"]} for p in ctx.store.projects()],
            "preview_url_template": ctx.base_url() + "/index.html?proposal=<id>",
            "check_hosts": sorted(ctx.check_hosts),
            "catalog": {"services": [s["id"] for s in ctx.catalog.services()], "kinds": list(KINDS)},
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
    return ctx.store.update(kind, ident, {**_fields(fields), "revision": current["revision"]}, author=ctx.author)


def project_add(ctx, fields):
    return {"project": ctx.store.create_project(_fields(fields), author=ctx.author)}


def project_update(ctx, project_id, fields):
    return {"project": _update_current(ctx, "project", project_id, fields)}


def task_add(ctx, fields):
    return {"task": ctx.store.create_task(_fields(fields), author=ctx.author)}


def task_update(ctx, task_id, fields):
    return {"task": _update_current(ctx, "task", task_id, fields)}


def task_delete(ctx, task_id):
    task = next((t for t in ctx.store.tasks() if t["id"] == task_id), None)
    if task is None:
        raise OpError(f"no task with id {task_id}")
    ctx.store.delete_task(task_id, task["revision"], author=ctx.author)
    return {"deleted": task_id}


def note_add(ctx, project_id, text, kind="note"):
    return {"note": ctx.store.add_note({"projectId": project_id, "text": text, "kind": kind or "note"}, author=ctx.author)}


def _service_states(ctx, refs):
    latest, rows = ctx.store.latest(), []
    for ref in refs or []:
        node_id, _, name = ref.partition("/")
        node = latest.get(node_id) or {}
        service = next((x for x in node.get("services") or [] if x.get("name") == name), None)
        rows.append({"ref": ref, "state": service.get("state") if service else "not reported", "subState": (service or {}).get("subState")})
    return rows


def project_context(ctx, project="", path="", remote="", home="", host="", notes=6, repo_root=""):
    """One project's state for an agent starting work: by id or name, or by the folder and Git remote it works in."""
    projects = ctx.store.projects()
    if project:
        wanted = project.strip().lower()
        match = next((p for p in projects if p["id"] == project or p["name"].lower() == wanted), None)
        if match is None:
            raise OpError(f"no project with id or name {project!r}")
        how, others = "name", []
    elif path or remote:
        match, how, others = find_project(projects, path=path or None, remote=remote or None, home=home or None, host=host or None,
                                          repo_root=repo_root or None)
        if match is None:
            unmapped = [{"id": p["id"], "name": p["name"]} for p in projects if not p.get("workspaces") and p.get("status") != "archived"]
            return {"found": False, "projectsWithoutWorkspaces": unmapped,
                    "hint": "No project lists this folder or Git remote. If the work belongs to one, add the folder or remote to "
                            "its workspaces with project_update (ask the user if unsure which project)."}
    else:
        raise OpError("give a project (id or name), or a path and/or remote to look it up")
    tasks = [t for t in ctx.store.tasks() if t["projectId"] == match["id"]]
    cards = [{k: c.get(k) for k in ("id", "name", "summary", "kind", "node", "endpoint")}
             for c in ctx.catalog.services() if c.get("project") == match["id"] and c.get("status", "active") == "active"]
    count = min(max(int(notes or 6), 1), 30)
    written = ctx.store.activity_of(match["id"], limit=count, kinds=("note", "handoff"))
    handoff = next(iter(ctx.store.activity_of(match["id"], limit=1, kinds=("handoff",))), None)
    changes = ctx.store.activity_of(match["id"], limit=5, kinds=("note", "handoff"), exclude=True)
    context = build_context(match, tasks, written, changes, handoff, _service_states(ctx, match.get("services")), cards, count)
    return {"found": True, "matchedBy": how, **context,
            **({"alsoMatched": [{"id": p["id"], "name": p["name"]} for p in others]} if others else {})}


# ---- coding agents -------------------------------------------------------------

def agent_report(ctx, event, tool, host, session, cwd="", remote="", home="", repo_root="", detail="", stats=None, at=None, seq=None):
    """One state change from an agent's hooks; the session is matched to a project by its folder and remote.

    ``at`` and ``seq`` order the reports of one session, so one that arrives late or twice changes nothing."""
    match = None
    if cwd or remote:
        match, _, _ = find_project(ctx.store.projects(), path=cwd or None, remote=remote or None, home=home or None,
                                   host=host, repo_root=repo_root or None)
    try:
        row = AgentStore(ctx.store).report(event, tool=tool, host=host, session=session, cwd=cwd or "",
                                           project_id=match["id"] if match else None, detail=detail or "", author=ctx.author,
                                           stats=stats, at=at, seq=seq)
    except AgentError as error:
        raise OpError(str(error)) from error
    return {"session": row}


def agents_status(ctx):
    """Every coding agent session the hub has heard from, the ones that need you first."""
    summary = AgentStore(ctx.store).summary()
    names = {p["id"]: p["name"] for p in ctx.store.projects()}
    for session in summary["sessions"]:
        session["project"] = names.get(session["projectId"])
    return summary


# ---- service catalog ---------------------------------------------------------

CARD_HELP = ("A card: id (lowercase-hyphen slug), name, summary (one line), kind (" + ", ".join(KINDS) + "), node "
             "(a registered node id, external or unassigned), endpoint and interface (http(s) URLs, e.g. the MCP endpoint and "
             "an OpenAPI or schema URL), connect (one line, e.g. the `claude mcp add ...` command), health (an http(s), tcp:// or "
             "tls:// URL on a registered node that LabMon checks), requirements and limits (lists of short lines), usage "
             "(Markdown, like a SKILL.md: when to use it, how, examples), owner, project (a project id), tags. Never put a "
             "credential in a card: say where it is kept instead.")


def _health(ctx):
    uptime = ctx.store.check_uptime()
    return {url: {**result, "uptime": uptime.get(url, {})} for url, result in ctx.store.latest_checks().items()}


def _with_health(entry, checks):
    url = entry.get("health")
    return {**entry, "healthResult": checks.get(url) if url else None}


def _matches(entry, query, kind, node, tag):
    if kind and entry.get("kind") != kind or node and entry.get("node") != node or tag and tag not in entry.get("tags", []):
        return False
    if not query:
        return True
    text = " ".join(str(entry.get(k, "")) for k in ("id", "name", "summary", "usage", "owner")) + " " + " ".join(entry.get("tags", []))
    return all(word in text.lower() for word in query.lower().split())


def catalog_list(ctx, query="", kind="", node="", tag=""):
    checks = _health(ctx)
    found = [_with_health(card_summary(e), checks) for e in ctx.catalog.services() if _matches(e, query or "", kind, node, tag)]
    return {"services": found, "pending": len(ctx.catalog.proposals()), "about": TRUST_NOTE,
            "next": "Call service_get with an id for the usage notes."}


def catalog_get(ctx, service_id):
    entry = ctx.catalog.service(service_id)
    if entry.get("status") != "active":
        raise CatalogError("not_found", f"{service_id} was retired on {entry.get('updatedAt', '?')[:10]}", 404)
    return {"service": _with_health(entry, _health(ctx)), "about": TRUST_NOTE}


def catalog_publish(ctx, card, note=""):
    result = ctx.catalog.propose_publish(card, note=note, author=ctx.author, places=ctx.node_ids, check_hosts=ctx.check_hosts,
                                         project_ids=ctx.project_ids())
    return {**result, "review": f"{ctx.base_url()}/index.html#catalog", "approve": f"labmon catalog approve {result['id']}",
            "next": "Give the user the review link and the approve command. The card is not live until they approve it."}


def catalog_retire(ctx, service_id, note):
    result = ctx.catalog.propose_retire(service_id, note=note, author=ctx.author)
    return {**result, "review": f"{ctx.base_url()}/index.html#catalog", "approve": f"labmon catalog approve {result['id']}"}


def catalog_proposals(ctx):
    return {"proposals": ctx.catalog.proposals()}


def catalog_show(ctx, proposal_id):
    return ctx.catalog.proposal(proposal_id)


def catalog_approve(ctx, proposal_id):
    return ctx.catalog.approve(proposal_id, approver=ctx.author, places=ctx.node_ids, check_hosts=ctx.check_hosts,
                               project_ids=ctx.project_ids())


def catalog_discard(ctx, proposal_id):
    return ctx.catalog.discard(proposal_id)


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


# ---- live state, read only (diagnostics for agents and people) -----------------

FRESH_SECONDS = 90


def _age(node, now):
    last = parse_time(node.get("lastSuccess"))
    return round(now - last, 1) if last is not None else None


def _environment_running(environment):
    """Counted as running the way the dashboard counts it (envLevel in ui.js): "running" anywhere in the state, in any
    case (Incus says "Running", Podman "running"), and not stale."""
    from lifecycle import is_running

    return not environment.get("stale") and is_running("environment", str(environment.get("state") or ""))


def nodes_status(ctx):
    """One line per node: reachable or not, key metrics, failed services. From the hub's last poll. A node that may
    sleep (offline_alert in the registry) and is not reporting, with no down alert firing, is "asleep", as on the
    dashboard."""
    latest, now, rows = ctx.store.latest(), time.time(), []
    for config in ctx.nodes:
        node = latest.get(config["id"])
        if node is None:
            rows.append({"id": config["id"], "name": config["name"], "status": "no data yet"})
            continue
        age = _age(node, now)
        status = node.get("status")
        if age is None or age > FRESH_SECONDS:
            status = "offline" if node.get("error") else "stale"
        metrics = node.get("metrics") or {}
        rows.append({"id": node["id"], "name": node.get("name"), "role": node.get("role"), "tags": node.get("tags") or [],
                     "transport": node.get("transport", "tailscale"),
                     "status": status, "error": node.get("error"),
                     "secondsSinceLastSample": age,
                     "cpuPercent": metrics.get("cpuPercent"), "memoryPercent": metrics.get("memoryPercent"),
                     "diskPercent": metrics.get("diskPercent"), "load1": metrics.get("load1"), "cpuCores": metrics.get("cpuCores"),
                     "disks": [{"mount": d.get("mount"), "percent": d.get("percent")} for d in node.get("disks") or []],
                     "uptimeSeconds": metrics.get("uptimeSeconds"), "temperatureC": metrics.get("temperatureC"),
                     "cpuFreqPercent": metrics.get("cpuFreqPercent"), "throttleEventsLastPoll": metrics.get("throttleEvents"),
                     "throttleCountSinceBoot": metrics.get("throttleCount"),
                     "sessions": None if node.get("sessions") is None else len(node["sessions"]),
                     "failedLogins24h": node.get("failedLogins24h"),
                     "failedServices": [s.get("name") for s in node.get("services") or [] if s.get("state") in {"failed", "not-found"}],
                     "servicesStale": node.get("servicesStale"),
                     "environments": {"running": sum(_environment_running(e) for e in node.get("environments") or []),
                                      "total": len(node.get("environments") or [])}})
        offline_alert = config.get("offline_alert", node.get("offlineAlert", True))
        if offline_alert is not True:
            rows[-1]["offlineAlert"] = offline_alert
    if any("offlineAlert" in row for row in rows):
        mark_asleep(rows, [{"key": key} for key in AlertStore(ctx.store).active_keys()])
        for row in rows:
            if row.pop("asleep", False):
                row["status"] = "asleep"
    return {"nodes": rows, "checkedAt": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}


def node_detail(ctx, node_id):
    """Everything the hub knows about one node: metrics, services and environments."""
    node = ctx.store.latest().get(node_id)
    if node is None:
        raise OpError(f"no data for node {node_id}; known nodes: " + ", ".join(ctx.node_ids))
    return {"node": {**node, "secondsSinceLastSample": _age(node, time.time())}}


def node_history(ctx, node_id, range_name="1h"):
    return ctx.store.history(node_id, range_name)


def lifecycle_status(ctx):
    """When each service, container and project was last active, and what is worth archiving."""
    from lifecycle import Lifecycle, sunset_candidates
    latest = ctx.store.latest()
    nodes = Lifecycle(ctx.store).annotate([latest[n] for n in ctx.node_ids if n in latest])
    rules = ctx.config.lifecycle_rules
    projects = [{"id": p["id"], "name": p["name"], "status": p["status"], "node": p["node"], "lastActivityAt": p.get("lastActivityAt")}
                for p in ctx.store.projects()]
    items = [{"node": n["id"], "kind": kind, "name": item["name"], "state": item.get("state"), "stateSince": item.get("stateSince"),
              "stateSinceExact": item.get("stateSinceExact"), "lastRunningAt": item.get("lastRunningAt"), "firstSeen": item.get("firstSeen")}
             for n in nodes for kind, key in (("service", "services"), ("environment", "environments")) for item in n.get(key) or []]
    return {**rules, "projects": projects, "items": items, "candidates": sunset_candidates(nodes, projects, rules, time.time()),
            "note": "Times are what the hub observed: firstSeen is when LabMon started tracking, so an older stateSince is unknown "
                    "when stateSinceExact is false. Archiving a project only changes its status; LabMon never stops a service."}


def checks_status(ctx):
    uptime = ctx.store.check_uptime()
    return {"checks": [{"url": url, **result, "uptime": uptime.get(url, {})} for url, result in sorted(ctx.store.latest_checks().items())]}


def alerts_list(ctx):
    return {"enabled": ctx.config.alerts.enabled, "rules": ctx.config.alerts.rules, "targets": describe_targets(ctx.config.alerts),
            **AlertStore(ctx.store).listing()}


def tailnet_list(ctx):
    binary = tailscale_binary()
    if not binary:
        raise OpError("the tailscale command was not found on this machine")
    addresses = {n["collector_url"].split("//")[1].split(":")[0] for n in ctx.nodes}
    return TailnetDevices(binary, lambda: addresses | {n["url"].split("//")[1].split(".")[0] for n in ctx.nodes}).view()


# ---- owner commands: notifications, backup and export (CLI only) -------------------

def alerts_test(ctx):
    if not ctx.config.alerts.targets:
        raise OpError("no notification targets; add alerts.notify to the config (see docs/operations.md)")
    results = Notifier(ctx.config.alerts.targets).test(ctx.config.hub_node)
    return {"sent": results, "allOk": all(r["ok"] for r in results)}


def alerts_mute(ctx, node=None, match=None, hours=None, note=""):
    try:
        mute = AlertStore(ctx.store).add_mute(node, match, hours, note, author=ctx.author, known_nodes=ctx.node_ids)
    except AlertConfigError as error:
        raise OpError(str(error)) from error
    return {"mute": mute, "note": "The hub applies it at its next poll. Muted alerts still fire and show on the dashboard; "
                                  "they are not sent until the mute ends, and then only if they still hold."}


def alerts_mutes(ctx):
    return {"mutes": AlertStore(ctx.store).mutes()}


def alerts_unmute(ctx, ident):
    if not AlertStore(ctx.store).remove_mute(ident, author=ctx.author):
        raise OpError(f"no mute {ident!r}; it may have ended already (see labmon alerts mutes)")
    return {"removed": ident}


def export(ctx):
    """Projects, tasks, notes, layout history and the catalog as one JSON document (no metrics, no secrets)."""
    with ctx.store.connection() as db:
        versions = [{"version": r[0], "createdAt": r[1], "author": r[2], "note": r[3], "source": r[4], "spec": json.loads(r[5])}
                    for r in db.execute("SELECT id, created_at, author, note, source, document FROM dashboard_versions ORDER BY id")]
    return {"exportedAt": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "projects": ctx.store.projects(),
            "tasks": ctx.store.tasks(), "activity": ctx.store.activity(limit=500), "dashboardVersions": versions,
            "catalog": ctx.catalog.services(include_retired=True)}


def backup(ctx, output=None):
    """A consistent copy of the database plus the config and registry, as a private .tar.gz."""
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    target = Path(output).expanduser() if output else Path.home() / f"labmon-backup-{stamp}.tar.gz"
    if target.exists():
        raise OpError(f"{target} already exists")
    with tempfile.TemporaryDirectory() as temp:
        copy = Path(temp) / "tracker.sqlite3"
        with contextlib.closing(sqlite3.connect(ctx.store.path)) as source, contextlib.closing(sqlite3.connect(copy)) as dest:
            source.backup(dest)  # safe while the hub is writing
        files = {"tracker.sqlite3": copy, "config.json": config_path(ctx.config_file), "nodes.json": ctx.config.registry,
                 "collector-passwords.json": ctx.config.collector_passwords}
        if ctx.config.access.tokens_file:  # hashes only, but restoring them keeps every agent's token working
            files["access-tokens.json"] = ctx.config.access.tokens_file
        old_umask = os.umask(0o077)
        try:
            with tarfile.open(target, "w:gz") as archive:
                for name, path in files.items():
                    if Path(path).exists():
                        archive.add(str(path), arcname=f"labmon-backup-{stamp}/{name}")
                manifest = json.dumps({"createdAt": stamp, "files": [n for n, p in files.items() if Path(p).exists()],
                                       "restore": "see docs/operations.md"}).encode()
                info = tarfile.TarInfo(f"labmon-backup-{stamp}/MANIFEST.json")
                info.size, info.mode = len(manifest), 0o600
                archive.addfile(info, io.BytesIO(manifest))
        finally:
            os.umask(old_umask)
    os.chmod(target, 0o600)
    return {"backup": str(target), "bytes": target.stat().st_size,
            "note": "Contains your config and collector passwords, which are secrets. Keep it private."}


def _token_file(ctx):
    if not ctx.config.access.enabled:
        raise OpError("This hub has no access policy (access.users), so it checks no tokens: anyone who can reach it is "
                      "let in. Add an access policy to the config first.")
    return ctx.config.access.tokens_file


def token_add(ctx, name, role):
    """Make an access token for an agent or script; only its hash is kept. Never an MCP tool."""
    try:
        token = access_tokens.add_token(_token_file(ctx), name, role)
    except access_tokens.TokenError as error:
        raise OpError(str(error)) from error
    return {"name": name, "role": role, "token": token,
            "note": "Shown only now: LabMon keeps just its hash. Send it as the header \"Authorization: Bearer <token>\" to "
                    "/mcp or the API (labmon mcp-config shows agent settings). It works at once; revoke it with "
                    f"labmon token revoke {name}."}


def token_list(ctx):
    try:
        return {"tokens": access_tokens.list_tokens(_token_file(ctx)), "file": _token_file(ctx)}
    except access_tokens.TokenError as error:
        raise OpError(str(error)) from error


def token_revoke(ctx, name):
    try:
        removed = access_tokens.revoke_token(_token_file(ctx), name)
    except access_tokens.TokenError as error:
        raise OpError(str(error)) from error
    if not removed:
        raise OpError(f"no token named {name}")
    return {"revoked": name, "note": "Refused from the next request on; no restart needed."}


def mcp_config(ctx):
    """Ready-to-paste MCP settings for common agents, for this hub."""
    config = ctx.config
    host = config.hub_ssh_target
    over_ssh = {"claude_code": f"claude mcp add labmon -- ssh {host} labmon mcp",
                "codex": f"codex mcp add labmon -- ssh {host} labmon mcp",
                "json": {"mcpServers": {"labmon": {"command": "ssh", "args": [host, "labmon", "mcp"]}}}}
    if host != config.hub_hostname:  # a loopback hub without Tailscale: name this machine, not "localhost"
        over_ssh["note"] = (f"Run these on your own computer; {host} is this hub (use a name or address that reaches it "
                            "from there). On the hub itself the command is just: labmon mcp")
    url = ctx.base_url() + "/mcp"
    if not config.access.enabled:
        over_http = {"note": "Off: add an access policy (access.users) to the config to serve /mcp."}
    else:
        if identifies_callers(config.bind, config.access.tailscale_serve):
            note = ("Uses your Tailscale login, which the access policy must name. A tagged device needs a \"tag:<name>\" "
                    "entry, or an access token (with_token).")
        elif ipaddress.ip_address(config.bind).is_loopback:
            note = (f"Through an SSH tunnel to the hub (ssh -N -L {config.port}:127.0.0.1:{config.port} {host}); the "
                    "\"local\" entry of the access policy gives its role, or an access token gives its own (with_token).")
        else:
            note = "This hub is not on Tailscale, so it cannot tell who is calling: use an access token (with_token)."
        over_http = {"url": url, "claude_code": f"claude mcp add --transport http labmon {url}", "note": note,
                     "with_token": {
                         "make_one": "labmon token add NAME --role read|propose|write (on the hub; prints the token once)",
                         "claude_code": f'claude mcp add --transport http labmon {url} --header "Authorization: Bearer $LABMON_TOKEN"',
                         "codex": f"codex mcp add labmon --url {url} --bearer-token-env-var LABMON_TOKEN",
                         "json": {"mcpServers": {"labmon": {"type": "http", "url": url,
                                                            "headers": {"Authorization": "Bearer ${LABMON_TOKEN}"}}}}}}
    return {"over_ssh": over_ssh, "over_http": over_http,
            "try_these": ["What is the state of my homelab right now? Anything I should look at?",
                          "Why is <node> slow? Check its CPU, memory and history for the last 6 hours.",
                          "Add a 7-day disk chart for <node> to the home page and give me the preview link.",
                          "Which alerts fired this week, and are any still open?",
                          "Is there a service in the homelab for <job>? How do I use it?",
                          "Publish a catalog card for the service you just built.",
                          "Create a project for <idea> on <node> with three starter tasks."]}
