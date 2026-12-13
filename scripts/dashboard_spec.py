"""The declarative dashboard spec: widget catalog, validation and default layout.

A dashboard is data, never code. Agents and people edit the same JSON spec;
the browser renders it with a fixed catalog of widgets that read the hub's
existing data. Every string is escaped by the renderer, links must be
http(s), and anything outside the catalog is rejected here.

Spec shape (schema 1)::

    {"schema": 1, "title": "LabMon",
     "nav": ["home", "nodes", "services", "projects", "tasks", "activity"],
     "pages": [{"id": "home", "title": "Home", "widgets": [{"type": "summary"}, ...]}]}

``nav`` lists page ids in order: built-in pages (nodes, services, catalog,
projects, tasks, activity, tailnet, settings) or ids of ``pages`` defined in the spec. The first nav entry
is the landing page.
"""
from __future__ import annotations

import copy
import re
from urllib.parse import urlsplit

MAX_CHECKS_PER_WIDGET = 20
MAX_CHECKS_PER_LAYOUT = 100  # distinct check URLs across all widgets; the hub runs no more (health_checks.py)
FINGERPRINT = re.compile(r"(?i)sha256:(?:[0-9a-fA-F]{2}:?){31}[0-9a-fA-F]{2}")  # a certificate's SHA-256, with or without colons

SCHEMA = 1
BUILTIN_PAGES = {
    "nodes": "Node list with live metrics and history for each node",
    "services": "Every listed service on every node, with filters",
    "projects": "Project tracker: list and project detail pages",
    "tasks": "Task board across projects",
    "activity": "Changes, notes and alerts feed",
    "agents": "Coding agents on every machine and what they need from you: waiting, working, finished (with a wall view)",
    "tailnet": "Every device on the tailnet: online state, last seen, key expiry, tags and exit nodes",
    "catalog": "Service catalog: what runs in the homelab, how to use it, its health, and cards waiting for approval",
    "settings": "LabMon itself: its health, the settings that can be changed in the browser, and setup details",
}
METRICS = {
    "cpuPercent": "CPU use (%)",
    "memoryPercent": "Memory use (%)",
    "diskPercent": "Main disk use (%)",
    "networkRxBytesPerSec": "Network in (bytes/s)",
    "networkTxBytesPerSec": "Network out (bytes/s)",
    "temperatureC": "CPU temperature (°C)",
    "cpuFreqPercent": "CPU clock as % of its maximum",
    "throttleEvents": "Thermal throttle events per poll (summed per hour for 7d and longer)",
}
RANGES = ("1h", "6h", "24h", "7d", "30d", "90d")
PROJECT_STATUSES = ("planned", "active", "review", "blocked", "paused", "done", "archived")
TASK_STATUSES = ("todo", "in_progress", "review", "done")
SERVICE_STATUSES = ("all", "problem", "ok", "idle")
WIDTHS = ("full", "half")

MAX_PAGES = 20
MAX_WIDGETS = 30
MAX_TITLE = 80
MAX_TEXT = 2000
MAX_LIST = 50
MAX_LINKS = 20
PAGE_ID = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
NODE_ID = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
ITEM_ID = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
TAG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}$")  # the registry's node tags (node_registry.TAG_RE)
MAX_TAGS = 16


def _opt(kind, description, **rules):
    return {"type": kind, "description": description, **rules}


LIMIT = _opt("int", "Maximum rows to show", minimum=1, maximum=MAX_LIST)
NODES = _opt("node-list", "Node ids to include; omit for all nodes")
TAGS = _opt("tag-list", "Only nodes with at least one of these tags (the registry's `tags` list); omit for any tags")
ROLE = _opt("string", "Only nodes whose role contains this text (any case)")

# Each widget: what it shows and the options it accepts. Every widget also
# accepts "title" (text) and "width" ("full" or "half"; half widgets sit in
# pairs side by side).
CATALOG = {
    "summary": {"description": "Headline: overall health, nodes online, services running, live projects", "options": {}},
    "attention": {"description": "Everything that needs a look: unreachable nodes, failed services, full disks, blocked projects, overdue tasks",
                  "options": {"limit": LIMIT}},
    "node-grid": {"description": "A card per node with CPU, memory and disk bars and its service count, problems first. "
                                 "The nodes, tags and role options narrow it down (a node must match each one given), and "
                                 "a filter box appears when it shows more than 8 nodes",
                  "options": {"nodes": NODES, "tags": TAGS, "role": ROLE}},
    "node-table": {"description": "A table of nodes with status, CPU, memory, disk, network, services and uptime", "options": {"nodes": NODES}},
    "cluster-totals": {"description": "Totals across nodes: online count, CPU, memory, disk, network, services", "options": {"nodes": NODES}},
    "metric-chart": {"description": "One metric of one node: current value and a history chart",
                     "options": {"node": _opt("node", "Node id", required=True),
                                 "metric": _opt("enum", "Metric to chart", values=tuple(METRICS), required=True),
                                 "range": _opt("enum", "History window (default 1h)", values=RANGES)}},
    "service-list": {"description": "Services on the chosen nodes, problems first",
                     "options": {"nodes": NODES, "status": _opt("enum", "Which services (default all)", values=SERVICE_STATUSES), "limit": LIMIT}},
    "project-links": {"description": "Quick links of projects that are not done", "options": {}},
    "project-list": {"description": "Projects with status, place and progress",
                     "options": {"status": _opt("enum-list", "Project statuses to include", values=PROJECT_STATUSES),
                                 "nodes": NODES, "limit": LIMIT}},
    "task-list": {"description": "Open tasks, most urgent first",
                  "options": {"status": _opt("enum-list", "Task statuses to include (default: not done)", values=TASK_STATUSES),
                              "project": _opt("item", "Only tasks of this project id"), "limit": LIMIT}},
    "recent-activity": {"description": "Latest changes and notes",
                        "options": {"project": _opt("item", "Only this project id"), "limit": LIMIT}},
    "links": {"description": "A group of bookmark links (http/https only)",
              "options": {"items": _opt("links", "Links: [{label, url}]", required=True)}},
    "text": {"description": "A plain-text note (no HTML or Markdown rendering)",
             "options": {"body": _opt("text", "The note text", required=True)}},
    "environment-list": {"description": "Containers and VMs the nodes report (Incus, Podman, Docker) with state, memory and links",
                         "options": {"nodes": NODES, "state": _opt("enum", "Which ones (default all)", values=("all", "running", "stopped")),
                                     "limit": LIMIT}},
    "http-check": {"description": "Health checks the hub runs every poll: up/down, response time, uptime over 24 hours, 7 and "
                                  "30 days, and certificate days left. url is http(s)://... (a GET), tcp://host:port (the port "
                                  "accepts connections) or tls://host:port (a verified TLS handshake). For a self-signed "
                                  "certificate (a NAS or Proxmox web UI), set verify: false on an https or tls check, or pin "
                                  "the certificate with fingerprint: \"sha256:<64 hex digits>\"; the days left are still "
                                  "shown. Targets must be "
                                  "registered nodes or hosts listed in the hub's check_hosts (see describe). A widget holds at most "
                                  f"{MAX_CHECKS_PER_WIDGET} checks and a layout at most {MAX_CHECKS_PER_LAYOUT} distinct "
                                  "check URLs; a layout with more is rejected.",
                   "options": {"checks": _opt("checks", "Checks: [{label, url, expect?, verify?, fingerprint?}]; expect is the "
                                                        "HTTP status that means up (default: any 2xx or 3xx; http(s) only); "
                                                        "verify: false accepts any certificate and fingerprint accepts only "
                                                        "the one with that SHA-256 (https and tls only)", required=True)}},
    "alert-list": {"description": "Alert mutes in effect, alerts that are firing or waiting to fire (muted ones marked), "
                                  "then recently resolved ones",
                   "options": {"limit": LIMIT}},
    "tailnet-devices": {"description": "Devices on the tailnet with online state, last seen and Tailscale key expiry",
                        "options": {"limit": LIMIT}},
}
COMMON_OPTIONS = {
    "title": _opt("string", "Heading shown above the widget"),
    "width": _opt("enum", "Layout width (default full)", values=WIDTHS),
}

DEFAULT_SPEC = {
    "schema": SCHEMA,
    "title": "LabMon",
    "nav": ["home", "agents", "nodes", "services", "catalog", "projects", "tasks", "activity", "tailnet", "settings"],
    "pages": [{
        "id": "home",
        "title": "Home",
        "widgets": [
            {"type": "summary"},
            {"type": "cluster-totals"},
            {"type": "attention", "width": "half"},
            {"type": "alert-list", "title": "Alerts", "width": "half", "limit": 6},
            {"type": "node-grid", "title": "Nodes"},
            {"type": "project-links", "title": "Open", "width": "half"},
            {"type": "recent-activity", "title": "Recent activity", "width": "half", "limit": 6},
        ],
    }],
}


class SpecError(ValueError):
    """The spec has errors; ``problems`` lists each one with its path."""

    def __init__(self, problems):
        super().__init__("; ".join(f"{p['path']}: {p['message']}" for p in problems))
        self.problems = problems


def default_spec():
    return copy.deepcopy(DEFAULT_SPEC)


def _clean_text(value, limit):
    return isinstance(value, str) and value.strip() != "" and len(value) <= limit and not any(
        ord(c) < 32 and c not in "\n\t" for c in value)


def _safe_url(value):
    if not isinstance(value, str) or len(value) > 1000:
        return False
    try:
        parsed = urlsplit(value)
        return parsed.scheme in {"http", "https"} and bool(parsed.hostname) and not parsed.username and not parsed.password
    except ValueError:
        return False


def _check_url(value):
    """http(s) URLs as links are, or tcp:// and tls:// with a host and port and nothing else."""
    if _safe_url(value):
        return True
    if not isinstance(value, str) or len(value) > 300:
        return False
    try:
        parsed = urlsplit(value)
        return (parsed.scheme in {"tcp", "tls"} and bool(parsed.hostname) and parsed.port is not None and not parsed.username
                and not parsed.password and parsed.path in {"", "/"} and not parsed.query and not parsed.fragment)
    except ValueError:
        return False


class _Checker:
    def __init__(self, known_nodes=None, known_items=None, check_hosts=None):
        self.errors, self.warnings = [], []
        self.check_hosts = set(check_hosts) if check_hosts is not None else None
        self.known_nodes = set(known_nodes) if known_nodes is not None else None
        self.known_items = set(known_items) if known_items is not None else None

    def error(self, path, message):
        self.errors.append({"path": path, "message": message})

    def warn(self, path, message):
        self.warnings.append({"path": path, "message": message})

    def node_ref(self, path, value):
        if not isinstance(value, str) or not NODE_ID.fullmatch(value):
            return self.error(path, "must be a node id")
        if self.known_nodes is not None and value not in self.known_nodes:
            self.warn(path, f"node {value!r} is not in the registry; the widget will show it as missing")

    def option(self, path, rule, value):
        kind = rule["type"]
        if kind in {"string", "text"}:
            limit = MAX_TEXT if kind == "text" else MAX_TITLE
            if not _clean_text(value, limit):
                self.error(path, f"must be 1-{limit} characters of plain text")
        elif kind == "int":
            if type(value) is not int or not rule["minimum"] <= value <= rule["maximum"]:
                self.error(path, f"must be an integer from {rule['minimum']} to {rule['maximum']}")
        elif kind == "enum":
            if value not in rule["values"]:
                self.error(path, "must be one of " + ", ".join(rule["values"]))
        elif kind == "enum-list":
            if not isinstance(value, list) or not value or any(v not in rule["values"] for v in value) or len(set(value)) != len(value):
                self.error(path, "must be a non-empty list of distinct values from " + ", ".join(rule["values"]))
        elif kind == "node":
            self.node_ref(path, value)
        elif kind == "node-list":
            if not isinstance(value, list) or not value or len(value) > MAX_LIST:
                return self.error(path, f"must be a list of 1-{MAX_LIST} node ids")
            for index, item in enumerate(value):
                self.node_ref(f"{path}[{index}]", item)
        elif kind == "tag-list":
            if (not isinstance(value, list) or not 1 <= len(value) <= MAX_TAGS or len(set(map(str, value))) != len(value)
                    or not all(isinstance(tag, str) and TAG_RE.fullmatch(tag) for tag in value)):
                self.error(path, f"must be a list of 1-{MAX_TAGS} distinct tags (lowercase letters, digits, dots, dashes, underscores)")
        elif kind == "item":
            if not isinstance(value, str) or not ITEM_ID.fullmatch(value):
                self.error(path, "must be a project id")
            elif self.known_items is not None and value not in self.known_items:
                self.warn(path, f"project {value!r} does not exist")
        elif kind == "links":
            self.links(path, value)
        elif kind == "checks":
            self.checks(path, value)

    def checks(self, path, value):
        if not isinstance(value, list) or not 1 <= len(value) <= MAX_CHECKS_PER_WIDGET:
            return self.error(path, f"must be a list of 1-{MAX_CHECKS_PER_WIDGET} checks")
        for index, check in enumerate(value):
            where = f"{path}[{index}]"
            if not isinstance(check, dict) or set(check) - {"label", "url", "expect", "verify", "fingerprint"}:
                self.error(where, "must be an object with label, url and optional expect, verify and fingerprint")
                continue
            if not _clean_text(check.get("label"), MAX_TITLE):
                self.error(where + ".label", f"must be 1-{MAX_TITLE} characters of plain text")
            url = check.get("url")
            if not _check_url(url):
                self.error(where + ".url", "must be http(s)://host/... without credentials, or tcp://host:port or tls://host:port")
            elif self.check_hosts is not None and (urlsplit(url).hostname or "").lower() not in self.check_hosts:
                self.error(where + ".url", "host is not a registered node or in the hub's check_hosts")
            expect = check.get("expect")
            if expect is not None and _check_url(url) and urlsplit(url).scheme in {"tcp", "tls"}:
                self.error(where + ".expect", "applies only to http(s) checks")
            elif expect is not None and (type(expect) is not int or not 100 <= expect <= 599):
                self.error(where + ".expect", "must be an HTTP status code from 100 to 599")
            secure = _check_url(url) and urlsplit(url).scheme in {"https", "tls"}
            for name in ("verify", "fingerprint"):
                if name in check and _check_url(url) and not secure:
                    self.error(f"{where}.{name}", "applies only to https:// and tls:// checks")
            if "verify" in check and type(check["verify"]) is not bool:
                self.error(where + ".verify", "must be true or false")
            if "fingerprint" in check and not (isinstance(check["fingerprint"], str) and FINGERPRINT.fullmatch(check["fingerprint"])):
                self.error(where + ".fingerprint", "must be sha256: followed by the certificate's 64 hex digits (colons allowed)")

    def links(self, path, value):
        if not isinstance(value, list) or not 1 <= len(value) <= MAX_LINKS:
            return self.error(path, f"must be a list of 1-{MAX_LINKS} links")
        for index, link in enumerate(value):
            where = f"{path}[{index}]"
            if not isinstance(link, dict) or set(link) - {"label", "url"}:
                self.error(where, "must be an object with label and url")
                continue
            if not _clean_text(link.get("label"), MAX_TITLE):
                self.error(where + ".label", f"must be 1-{MAX_TITLE} characters of plain text")
            if not _safe_url(link.get("url")):
                self.error(where + ".url", "must be an http(s) URL without credentials")

    def widget(self, path, widget):
        if not isinstance(widget, dict):
            return self.error(path, "must be an object")
        kind = widget.get("type")
        if kind not in CATALOG:
            return self.error(path + ".type", "must be one of " + ", ".join(CATALOG))
        rules = {**COMMON_OPTIONS, **CATALOG[kind]["options"]}
        for key in sorted(set(widget) - set(rules) - {"type"}):
            self.error(f"{path}.{key}", f"is not an option of {kind}")
        for key, rule in rules.items():
            if key in widget:
                self.option(f"{path}.{key}", rule, widget[key])
            elif rule.get("required"):
                self.error(f"{path}.{key}", f"is required for {kind}")

    def page(self, path, page, seen):
        if not isinstance(page, dict):
            return self.error(path, "must be an object")
        for key in sorted(set(page) - {"id", "title", "widgets"}):
            self.error(f"{path}.{key}", "is not a page field (id, title, widgets)")
        ident = page.get("id")
        if not isinstance(ident, str) or not PAGE_ID.fullmatch(ident):
            self.error(path + ".id", "must be lowercase letters, digits and dashes, starting with a letter")
        elif ident in BUILTIN_PAGES:
            self.error(path + ".id", f"{ident!r} is a built-in page; choose another id")
        elif ident in seen:
            self.error(path + ".id", f"duplicate page id {ident!r}")
        else:
            seen.add(ident)
        if not _clean_text(page.get("title"), MAX_TITLE):
            self.error(path + ".title", f"must be 1-{MAX_TITLE} characters of plain text")
        widgets = page.get("widgets")
        if not isinstance(widgets, list) or len(widgets) > MAX_WIDGETS:
            return self.error(path + ".widgets", f"must be a list of at most {MAX_WIDGETS} widgets")
        for index, widget in enumerate(widgets):
            self.widget(f"{path}.widgets[{index}]", widget)

    def spec(self, spec):
        if not isinstance(spec, dict):
            return self.error("$", "the spec must be a JSON object")
        for key in sorted(set(spec) - {"schema", "title", "nav", "pages"}):
            self.error(key, "is not a spec field (schema, title, nav, pages)")
        if spec.get("schema") != SCHEMA:
            self.error("schema", f"must be {SCHEMA}")
        if not _clean_text(spec.get("title"), 40):
            self.error("title", "must be 1-40 characters of plain text")
        pages = spec.get("pages")
        seen = set()
        if not isinstance(pages, list) or len(pages) > MAX_PAGES:
            self.error("pages", f"must be a list of at most {MAX_PAGES} pages")
        else:
            for index, page in enumerate(pages):
                self.page(f"pages[{index}]", page, seen)
            urls = layout_check_urls(spec)
            if len(urls) > MAX_CHECKS_PER_LAYOUT:
                self.error("pages", f"the layout has {len(urls)} distinct health check URLs; the hub runs at most "
                                    f"{MAX_CHECKS_PER_LAYOUT} per layout, so remove {len(urls) - MAX_CHECKS_PER_LAYOUT}")
        nav = spec.get("nav")
        if not isinstance(nav, list) or not 1 <= len(nav) <= MAX_PAGES + len(BUILTIN_PAGES):
            return self.error("nav", "must list at least one page id")
        if len(set(map(str, nav))) != len(nav):
            self.error("nav", "must not repeat a page")
        for index, ident in enumerate(nav):
            if ident not in BUILTIN_PAGES and ident not in seen:
                self.error(f"nav[{index}]", f"{ident!r} is neither a built-in page nor a page in this spec")
        for ident in sorted(seen - set(nav)):
            self.warn("nav", f"page {ident!r} is not in the nav; it is reachable only by link (#{ident})")


def layout_check_urls(spec):
    """The distinct check URLs of every http-check widget, in layout order (each counts once)."""
    urls = {}
    pages = spec.get("pages") if isinstance(spec, dict) else None
    for page in pages if isinstance(pages, list) else ():
        widgets = page.get("widgets") if isinstance(page, dict) else None
        for widget in widgets if isinstance(widgets, list) else ():
            checks = widget.get("checks") if isinstance(widget, dict) and widget.get("type") == "http-check" else None
            for check in checks if isinstance(checks, list) else ():
                if isinstance(check, dict) and isinstance(check.get("url"), str):
                    urls.setdefault(check["url"], None)
    return list(urls)


def validate(spec, known_nodes=None, known_items=None, check_hosts=None):
    """Return the list of warnings; raise SpecError listing every error.

    ``known_nodes`` and ``known_items`` turn references to missing nodes or
    projects into warnings: they still render, as "not found".
    """
    checker = _Checker(known_nodes, known_items, check_hosts)
    checker.spec(spec)
    if checker.errors:
        raise SpecError(checker.errors)
    return checker.warnings


def describe():
    """Everything an agent needs to write a valid spec, as plain data."""
    return {
        "schema": SCHEMA,
        "builtin_pages": BUILTIN_PAGES,
        "widgets": CATALOG,
        "common_widget_options": COMMON_OPTIONS,
        "metrics": METRICS,
        "limits": {"pages": MAX_PAGES, "widgets_per_page": MAX_WIDGETS, "title_chars": MAX_TITLE,
                   "text_chars": MAX_TEXT, "links_per_widget": MAX_LINKS, "list_rows": MAX_LIST,
                   "checks_per_widget": MAX_CHECKS_PER_WIDGET, "checks_per_layout": MAX_CHECKS_PER_LAYOUT},
        "default_spec": default_spec(),
    }
