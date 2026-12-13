"""Durable project planning and a registry-driven, read-only node collector.

Only this module's sanitized node model is returned to browsers. Raw Glances
responses, command output and application files are never stored. The busiest
processes (names only, from LabMon's own reader) are kept in memory for the
process view and never written to disk.
"""
from __future__ import annotations

import concurrent.futures
import contextlib
import copy
import dataclasses
import datetime as dt
import functools
import http.client
import json
import math
import os
from pathlib import Path
import re
import socket
import sqlite3
import sys
import threading
import time
import weakref
from urllib.parse import unquote, urlsplit
import uuid

try:
    from alerts import AlertConfig, AlertConfigError, AlertEngine, describe_targets, mark_asleep
    from catalog_store import CatalogStore, summary as catalog_summary
    from hub_settings import SettingsError, SettingsService
    from lifecycle import HourCounter, Lifecycle, project_activity, sunset_candidates
    from dashboard_spec import SpecError, describe as describe_widgets
    from dashboard_store import DashboardError, DashboardStore
    from health_checks import CheckRunner, check_hosts, spec_checks, spec_tls
    from node_inventory import AMP_NAME as ENVIRONMENTS_AMP, config_failed, failed_sources, keep_failed, mark_stale, parse_environments, with_kind
    from node_registry import is_monitored, load_registry
    from project_context import WorkspaceError, checked_workspaces
    from agent_sessions import AgentError, AgentStore
    from ssh_collector import DEFAULT_KEY as DEFAULT_SSH_KEY, HostKeyChanged, ReaderMissing, SshReader
except ImportError:  # pragma: no cover - imported as scripts.tracker_backend
    from scripts.alerts import AlertConfig, AlertConfigError, AlertEngine, describe_targets, mark_asleep
    from scripts.catalog_store import CatalogStore, summary as catalog_summary
    from scripts.hub_settings import SettingsError, SettingsService
    from scripts.lifecycle import HourCounter, Lifecycle, project_activity, sunset_candidates
    from scripts.dashboard_spec import SpecError, describe as describe_widgets
    from scripts.dashboard_store import DashboardError, DashboardStore
    from scripts.health_checks import CheckRunner, check_hosts, spec_checks, spec_tls
    from scripts.node_inventory import AMP_NAME as ENVIRONMENTS_AMP, config_failed, failed_sources, keep_failed, mark_stale, parse_environments, with_kind
    from scripts.node_registry import is_monitored, load_registry
    from scripts.project_context import WorkspaceError, checked_workspaces
    from scripts.agent_sessions import AgentError, AgentStore
    from scripts.ssh_collector import DEFAULT_KEY as DEFAULT_SSH_KEY, HostKeyChanged, ReaderMissing, SshReader


POLL_SECONDS = 15
STALE_SECONDS = 90
# Glances refreshes several sources on a five-second cadence. Allow one normal
# update window for /all. Glances sends no headers until its refresh is done, so
# a busy collector can be silent on /all and still answer each plugin at once:
# when /all fails (silent, an error or bad data) each plugin is asked instead,
# one after another, until one of them is silent too (a hung collector).
COLLECTOR_DEADLINE_SECONDS = 6
# All the time one node may take in a poll, including the per-plugin fallback.
# Each node is read on its own schedule, so a slow node delays only itself.
NODE_DEADLINE_SECONDS = 10
# Nodes read at the same time, by one pool that lives as long as the hub: memory stays flat however many
# nodes there are or hang. A node waiting for a reader is not queued twice.
MAX_NODE_READS = 32
# A node's stored snapshot (read by `labmon` and the MCP tools) is rewritten when its status, error, services
# or environments change, and otherwise at most this often, instead of every poll.
LATEST_WRITE_SECONDS = 60
# ...or sooner when the stored one would otherwise be STALE_SECONDS old before the next read is stored: this
# much is allowed for a late read and store.
LATEST_MARGIN_SECONDS = 15
# Points are stored as soon as no read is running, or this long after the first one is ready, so a slow node
# does not hold back the others' points.
STORE_DELAY_SECONDS = 2
# At shutdown, how long to wait for a round of health checks to finish before the counts are written (a round
# can outlast a node read; launchd allows 20 s for a stop, systemd 90 s).
STOP_WAIT_SECONDS = 15
# Points kept in memory while the database cannot be written, per node.
MAX_PENDING_POLLS = 20
MAX_RESPONSE = 2 * 1024 * 1024
HISTORY_RETENTION_SECONDS = 86400
HISTORY_MAX_POINTS = 6000
DEFAULT_HISTORY_DAYS = 90  # hourly averages kept for long chart ranges
HOUR = 3600
RANGE_SECONDS = {"1h": 3600, "6h": 6 * 3600, "24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400, "90d": 90 * 86400}
MAX_CHART_POINTS = 720
HISTORY_KEYS = ("cpuPercent", "memoryPercent", "diskPercent", "networkRxBytesPerSec", "networkTxBytesPerSec",
                "temperatureC", "cpuFreqPercent", "throttleEvents", "throttledSeconds", "gpuPercent", "gpuMemoryPercent",
                "gpuTemperatureC")
SUMMED_KEYS = {"throttleEvents", "throttledSeconds"}  # hourly rollups add these up instead of averaging
PROJECT_STATUSES = {"planned", "active", "review", "blocked", "paused", "done", "archived"}
NOTE_KINDS = ("note", "handoff")
TASK_STATUSES = {"todo", "in_progress", "review", "done"}
PRIORITIES = {"low", "medium", "high", "urgent"}
PLUGIN_NAMES = ("cpu", "mem", "fs", "network", "load", "uptime", "sensors", "amps")
NON_NODE_PLACES = {"external", "unassigned"}
METRIC_KEYS = (
    "cpuPercent", "memoryUsedBytes", "memoryTotalBytes", "memoryPercent",
    "diskUsedBytes", "diskTotalBytes", "diskPercent", "networkRxBytesPerSec",
    "networkTxBytesPerSec", "load1", "uptimeSeconds", "temperatureC",
    "componentPowerWatts", "powerWatts", "cpuCores",
    "cpuFreqMhz", "cpuMaxFreqMhz", "cpuFreqPercent", "cpuSpeedLimitPercent", "throttleCount", "throttleMs",
    "throttleEvents", "throttledSeconds", "undervoltageNow", "undervoltageSinceBoot", "throttledNow", "throttledSinceBoot",
    "gpuPercent", "gpuMemoryPercent", "gpuTemperatureC", "gpuPowerWatts",
)
FACTS_AMP = "Facts"
STORAGE_AMP = "Storage"
MAX_GPUS = 8
POOL_HEALTH = {"ok", "degraded", "failed", "unknown"}
SMART_RESULTS = {"passed", "failed", "unknown"}


def build_node_config(document, tailnet_domain, collector_port):
    """Collector settings for every monitored node of a validated registry.

    Tailscale peers are never adopted implicitly; only registry records are
    collected. The recorded Tailscale IPv4 is used for the connection so a DNS
    change cannot redirect the collector.
    """
    result = []
    for node in document["nodes"]:
        if not is_monitored(node):
            continue
        if node.get("transport") == "ssh":
            port = node.get("ssh_port", 22)
            result.append({
                "id": node["id"],
                "name": str(node.get("name") or node["hostname"]),
                "role": str(node.get("role") or "Node"),
                "tags": list(node.get("tags") or []),
                "runtime": str(node.get("runtime") or "host"),
                "transport": "ssh",
                "ssh_target": node["ssh_target"],
                "ssh_port": port,
                "ssh_host_key": node["ssh_host_key"],
                "url": f"ssh://{node['ssh_target']}" + (f":{port}" if port != 22 else ""),
                "power_scope": node.get("power_scope"),
                "offline_alert": node.get("offline_alert", True),
            })
            continue
        host = f"{node['hostname']}.{tailnet_domain}" if tailnet_domain else node["hostname"]
        address = node.get("tailscale_ipv4") or host
        result.append({
            "id": node["id"],
            "name": str(node.get("name") or node["hostname"]),
            "role": str(node.get("role") or "Node"),
            "tags": list(node.get("tags") or []),
            "runtime": str(node.get("runtime") or "host"),
            "url": f"http://{host}:{collector_port}/api/4/all",
            "collector_url": f"http://{address}:{collector_port}/api/4/all",
            "power_scope": node.get("power_scope"),
            "offline_alert": node.get("offline_alert", True),
        })
    return tuple(result)


def load_node_config(registry_path, tailnet_domain, collector_port=61208):
    """Load the registry; a missing file means no nodes yet, a bad file fails closed."""
    path = Path(registry_path).expanduser()
    if not path.exists():
        return ()
    return build_node_config(load_registry(path), tailnet_domain, collector_port)


class RegistryWatcher:
    """Notices when the registry file changes, so enroll/retire need no restart."""

    def __init__(self, path, tailnet_domain, collector_port=61208):
        self.path = Path(path).expanduser()
        self.tailnet_domain, self.collector_port = tailnet_domain, collector_port
        self.stamp = self._stamp()
        self.last_error = None

    def _stamp(self):
        try:
            stat = self.path.stat()
            return (stat.st_mtime_ns, stat.st_size)
        except FileNotFoundError:
            return None

    def changed(self):
        """The new node config if the file changed and is valid; None otherwise."""
        stamp = self._stamp()
        if stamp == self.stamp:
            return None
        self.stamp = stamp  # a bad file is reported once, not on every poll
        try:
            config = load_node_config(self.path, self.tailnet_domain, self.collector_port)
            self.last_error = None
            return config
        except Exception as error:  # keep collecting the last good registry
            self.last_error = f"change ignored, file is invalid: {error}"
            print(f"labmon: registry change ignored, file is invalid: {error}", file=sys.stderr, flush=True)
            return None


def iso(timestamp=None):
    return dt.datetime.fromtimestamp(time.time() if timestamp is None else timestamp, dt.timezone.utc).isoformat(timespec="milliseconds")


def parse_time(value):
    try:
        result = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if result.tzinfo is None:
            return None
        return result.timestamp()
    except (ValueError, TypeError, OverflowError):
        return None


def number(value, minimum=0, maximum=None):
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    if not math.isfinite(result) or result < minimum or (maximum is not None and result > maximum):
        return None
    return int(result) if result.is_integer() else result


def clean_text(value, limit=200):
    if not isinstance(value, str):
        return ""
    return "".join(c for c in value[:limit] if c >= " " or c in "\n\t")


class APIError(Exception):
    def __init__(self, status, code, message, current=None, problems=None):
        super().__init__(message)
        self.status, self.code, self.message, self.current, self.problems = status, code, message, current, problems

    def payload(self):
        value = {"error": {"code": self.code, "message": self.message}, "message": self.message}
        if self.current is not None:
            value["current"] = self.current
        if self.problems:
            value["problems"] = self.problems
        return value


def bounded_text(value, field, maximum, required=False):
    if not isinstance(value, str) or len(value) > maximum or any(ord(c) < 32 and c not in "\n\t" for c in value):
        raise APIError(400, "invalid_field", f"{field} must be text of at most {maximum} characters")
    value = value.strip()
    if required and not value:
        raise APIError(400, "invalid_field", f"{field} is required")
    return value


def check_date(value):
    if value == "":
        return value
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise APIError(400, "invalid_field", "dueDate must be YYYY-MM-DD or empty")
    try:
        dt.date.fromisoformat(value)
    except ValueError:
        raise APIError(400, "invalid_field", "dueDate is not a calendar date")
    return value


def checked_links(value):
    if not isinstance(value, list) or len(value) > 12:
        raise APIError(400, "invalid_field", "links must contain at most 12 links")
    result = []
    for link in value:
        if not isinstance(link, dict) or set(link) - {"label", "url"}:
            raise APIError(400, "invalid_field", "Each link needs a label and URL")
        label = bounded_text(link.get("label", "Link"), "link label", 100, True)
        url = bounded_text(link.get("url"), "link URL", 1000, True)
        try:
            parsed = urlsplit(url)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
                raise ValueError()
            parsed.port
        except ValueError:
            raise APIError(400, "invalid_field", "Links must be HTTP(S) URLs without credentials")
        result.append({"label": label, "url": url})
    return result


def _choice(data, field, allowed, message):
    if not isinstance(data[field], str) or data[field] not in allowed:
        raise APIError(400, "invalid_field", message)
    return data[field]


def validate_fields(data, kind, creating=False, places=frozenset(NON_NODE_PLACES)):
    if not isinstance(data, dict):
        raise APIError(400, "invalid_json", "Expected a JSON object")
    text_limits = {"name": 120, "description": 4000, "owner": 120, "nextAction": 500} if kind == "project" else {"title": 200, "description": 4000, "owner": 120, "projectId": 80}
    allowed = set(text_limits) | {"status", "priority", "dueDate", "revision"}
    if kind == "project":
        allowed |= {"node", "progress", "links", "services", "workspaces"}
    if set(data) - allowed:
        raise APIError(400, "unknown_field", "Request contains unsupported fields")
    out = {field: bounded_text(data[field], field, limit, field in {"name", "title", "projectId"}) for field, limit in text_limits.items() if field in data}
    required = "name" if kind == "project" else "title"
    if creating and required not in out:
        raise APIError(400, "invalid_field", f"{required} is required")
    if creating and kind == "task" and "projectId" not in out:
        raise APIError(400, "invalid_field", "projectId is required")
    if "status" in data:
        out["status"] = _choice(data, "status", PROJECT_STATUSES if kind == "project" else TASK_STATUSES, "Invalid status")
    if "priority" in data:
        out["priority"] = _choice(data, "priority", PRIORITIES, "Invalid priority")
    if "dueDate" in data:
        out["dueDate"] = check_date(data["dueDate"])
    if "node" in data:
        out["node"] = _choice(data, "node", places, "Unknown project node")
    if "progress" in data:
        p = data["progress"]
        if p is not None and (isinstance(p, bool) or not isinstance(p, (int, float)) or not math.isfinite(p) or not 0 <= p <= 100):
            raise APIError(400, "invalid_field", "progress must be null or between 0 and 100")
        out["progress"] = p
    if "links" in data:
        out["links"] = checked_links(data["links"])
    if "services" in data:
        out["services"] = checked_services(data["services"], places)
    if "workspaces" in data:
        try:
            out["workspaces"] = checked_workspaces(data["workspaces"])
        except WorkspaceError as error:
            raise APIError(400, "invalid_field", str(error))
    return out


SERVICE_REF = re.compile(r"^([a-z][a-z0-9-]{0,62})/([^\x00-\x1f/][^\x00-\x1f]{0,119})$")


def checked_services(value, places):
    """Services a project depends on, as "node/service" references to registered nodes."""
    if not isinstance(value, list) or len(value) > 20 or len(set(map(str, value))) != len(value):
        raise APIError(400, "invalid_field", "services must be at most 20 distinct node/service references")
    for ref in value:
        match = SERVICE_REF.fullmatch(ref) if isinstance(ref, str) else None
        if not match or match[1] not in places or match[1] in NON_NODE_PLACES:
            raise APIError(400, "invalid_field", f"{ref!r} is not a node/service reference to a registered node")
    return list(value)


class TrackerStore:
    """Connections are per transaction so HTTP and collector threads are isolated.

    One more connection stays open for the store's life. SQLite deletes the write-ahead log, after copying it into
    the database, whenever its last connection closes; with a connection per transaction that happened several
    times a poll, and rewrote the same pages again and again (gigabytes a day, which wears out a Pi's SD card).
    synchronous=NORMAL is the setting SQLite recommends with WAL: the database stays consistent after a power cut,
    which can only lose the last few transactions."""
    def __init__(self, state_dir, clock=time.time, node_ids=(), history_days=DEFAULT_HISTORY_DAYS):
        self.history_days = history_days
        self.state_dir = Path(state_dir).expanduser()
        self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = self.state_dir / "tracker.sqlite3"
        self.clock = clock
        self.node_ids = frozenset(node_ids)
        self.places = self.node_ids | NON_NODE_PLACES
        self.check_counts = HourCounter()  # check_hourly counts not yet written
        self.checks_written = None  # url -> (what was stored, when); None until the first write replaces the table
        keeper = sqlite3.connect(self.path, timeout=5, isolation_level=None, check_same_thread=False)
        keeper.execute("PRAGMA journal_mode=WAL")
        keeper.execute("SELECT count(*) FROM sqlite_master").fetchone()  # opens the log and keeps it open
        self._keeper = keeper
        weakref.finalize(self, keeper.close)
        with self.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS projects (id TEXT PRIMARY KEY, document TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS tasks (id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), document TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS activity (id INTEGER PRIMARY KEY AUTOINCREMENT, project_id TEXT, kind TEXT NOT NULL, text TEXT NOT NULL, created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS history (node TEXT NOT NULL, at REAL NOT NULL, document TEXT NOT NULL, PRIMARY KEY(node,at));
                CREATE INDEX IF NOT EXISTS tasks_project_idx ON tasks(project_id);
                CREATE INDEX IF NOT EXISTS history_time_idx ON history(at);
                CREATE TABLE IF NOT EXISTS history_hourly (node TEXT NOT NULL, at REAL NOT NULL, document TEXT NOT NULL, PRIMARY KEY(node,at));
                CREATE INDEX IF NOT EXISTS history_hourly_time_idx ON history_hourly(at);
                CREATE TABLE IF NOT EXISTS node_latest (node TEXT PRIMARY KEY, at REAL NOT NULL, document TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS check_latest (url TEXT PRIMARY KEY, document TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS check_hourly (url TEXT NOT NULL, hour REAL NOT NULL, up INTEGER NOT NULL, total INTEGER NOT NULL,
                    PRIMARY KEY(url,hour));
            """)
            # Notes record who wrote them (an agent's client name or a Tailscale login); older databases gain the column.
            if "author" not in {row[1] for row in db.execute("PRAGMA table_info(activity)")}:
                db.execute("ALTER TABLE activity ADD COLUMN author TEXT")
            db.execute("CREATE INDEX IF NOT EXISTS activity_project_idx ON activity(project_id, id)")
        for path in (self.path, Path(f"{self.path}-wal"), Path(f"{self.path}-shm")):
            if path.exists():  # the log now stays on disk, so it gets the database's own permissions
                os.chmod(path, 0o600)

    @contextlib.contextmanager
    def connection(self, write=False):
        db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        try:
            db.execute("PRAGMA synchronous=NORMAL")
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA busy_timeout=5000")
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            if write:
                db.commit()
        except Exception:
            if write:
                db.rollback()
            raise
        finally:
            db.close()

    def _project(self, data, ident=None):
        now = iso(self.clock())
        return {"id": ident or uuid.uuid4().hex, "name": "", "node": "unassigned", "description": "", "status": "planned", "priority": "medium", "owner": "", "dueDate": "", "progress": None, "nextAction": "", "links": [], "revision": 1, "createdAt": now, "updatedAt": now, **data}

    def _activity(self, db, project, kind, text, author=None):
        now = iso(self.clock())
        author = clean_text(author, 120) if author else None
        cur = db.execute("INSERT INTO activity(project_id,kind,text,created_at,author) VALUES (?,?,?,?,?)", (project, kind, text, now, author))
        row = {"id": str(cur.lastrowid), "projectId": project, "kind": kind, "text": text, "createdAt": now}
        return {**row, "author": author} if author else row

    @staticmethod
    def _read(db, table, ident):
        row = db.execute(f"SELECT document FROM {table} WHERE id=?", (ident,)).fetchone()
        if row is None:
            raise APIError(404, "not_found", "Record not found")
        return json.loads(row[0])

    def projects(self):
        with self.connection() as db:
            projects = [json.loads(row[0]) for row in db.execute("SELECT document FROM projects ORDER BY rowid")]
            tasks = [json.loads(row[0]) for row in db.execute("SELECT document FROM tasks")]
        with self.connection() as db:
            noted = dict(db.execute("SELECT project_id, MAX(created_at) FROM activity WHERE project_id IS NOT NULL GROUP BY project_id"))
        last = project_activity(projects, tasks, noted)
        by_project = {}
        for task in tasks:
            by_project.setdefault(task["projectId"], []).append(task)
        for project in projects:
            matches = by_project.get(project["id"], [])
            done = sum(task["status"] == "done" for task in matches)
            project["taskCount"] = len(matches)
            project["completedTaskCount"] = done
            project["taskProgress"] = round(done * 100 / len(matches)) if matches else None
            project["lastActivityAt"] = last.get(project["id"])
        return projects

    def tasks(self):
        with self.connection() as db:
            return [json.loads(row[0]) for row in db.execute("SELECT document FROM tasks ORDER BY rowid")]

    @staticmethod
    def _activity_row(row):
        out = {"id": str(row[0]), "projectId": row[1], "kind": row[2], "text": row[3], "createdAt": row[4]}
        return {**out, "author": row[5]} if row[5] else out

    def activity(self, limit=200, notes_per_project=10):
        """The newest activity, plus each project's newest notes and handoffs even when they are older, so a
        project's page never loses them to a burst of alerts or task changes."""
        with self.connection() as db:
            rows = {row[0]: row for row in db.execute("SELECT id,project_id,kind,text,created_at,author FROM activity ORDER BY id DESC LIMIT ?", (min(max(limit, 1), 500),))}
            if notes_per_project:
                for row in db.execute(
                        "SELECT id,project_id,kind,text,created_at,author FROM (SELECT *, ROW_NUMBER() OVER (PARTITION BY project_id ORDER BY id DESC) AS n "
                        "FROM activity WHERE project_id IS NOT NULL AND kind IN ('note','handoff')) WHERE n <= ?", (notes_per_project,)):
                    rows.setdefault(row[0], row)
            return [self._activity_row(rows[key]) for key in sorted(rows, reverse=True)]

    def activity_of(self, project_id, limit=50, kinds=None, exclude=False):
        """One project's activity, newest first: only ``kinds`` (or everything but them, with exclude)."""
        where, params = "project_id=?", [project_id]
        if kinds:
            where += f" AND kind {'NOT ' if exclude else ''}IN ({','.join('?' * len(kinds))})"
            params += list(kinds)
        with self.connection() as db:
            return [self._activity_row(row) for row in db.execute(
                f"SELECT id,project_id,kind,text,created_at,author FROM activity WHERE {where} ORDER BY id DESC LIMIT ?",
                (*params, min(max(limit, 1), 500)))]

    def create_project(self, data, author=None):
        fields = validate_fields(data, "project", True, self.places)
        project = self._project(fields)
        with self.connection(True) as db:
            db.execute("INSERT INTO projects VALUES (?,?)", (project["id"], json.dumps(project)))
            text = "Created project: " + project["name"] + _by(author) + _link_changes([], project.get("links", []))
            self._activity(db, project["id"], "project", text)
        return project

    def update(self, kind, ident, data, author=None):
        fields = validate_fields(data, kind, places=self.places)
        revision = data.get("revision")
        if type(revision) is not int or revision < 1:
            raise APIError(400, "revision_required", "A positive integer revision is required")
        table = "projects" if kind == "project" else "tasks"
        with self.connection(True) as db:
            current = self._read(db, table, ident)
            if current["revision"] != revision:
                raise APIError(409, "revision_conflict", "This record changed on another device. Reload it before saving.", current)
            if kind == "task" and "projectId" in fields:
                self._read(db, "projects", fields["projectId"])
            updated = {**current, **fields, "revision": revision + 1, "updatedAt": iso(self.clock())}
            if kind == "project":
                db.execute("UPDATE projects SET document=? WHERE id=?", (json.dumps(updated), ident))
            else:
                db.execute("UPDATE tasks SET document=?,project_id=? WHERE id=?", (json.dumps(updated), updated["projectId"], ident))
            label = updated["name"] if kind == "project" else updated["title"]
            # Record who changed what, and every link that was added or removed: a link swapped for a
            # look-alike by a misled agent should be visible in the activity feed.
            changes = _link_changes(current.get("links", []), updated.get("links", [])) if kind == "project" else ""
            self._activity(db, updated["id"] if kind == "project" else updated["projectId"], kind, "Updated " + kind + ": " + label + _by(author) + changes)
        return updated

    def create_task(self, data, author=None):
        fields = validate_fields(data, "task", True, self.places)
        now = iso(self.clock())
        task = {"id": uuid.uuid4().hex, "projectId": "", "title": "", "description": "", "status": "todo", "priority": "medium", "owner": "", "dueDate": "", "revision": 1, "createdAt": now, "updatedAt": now, **fields}
        with self.connection(True) as db:
            self._read(db, "projects", task["projectId"])
            db.execute("INSERT INTO tasks VALUES (?,?,?)", (task["id"], task["projectId"], json.dumps(task)))
            self._activity(db, task["projectId"], "task", "Created task: " + task["title"] + _by(author))
        return task

    def delete_task(self, ident, revision, author=None):
        if type(revision) is not int or revision < 1:
            raise APIError(400, "revision_required", "A positive integer revision is required")
        with self.connection(True) as db:
            task = self._read(db, "tasks", ident)
            if task["revision"] != revision:
                raise APIError(409, "revision_conflict", "This task changed on another device. Reload it before deleting.", task)
            db.execute("DELETE FROM tasks WHERE id=?", (ident,))
            self._activity(db, task["projectId"], "task", "Deleted task: " + task["title"] + _by(author))

    def add_note(self, data, author=None):
        """A note, or a handoff: an end-of-session summary that the next agent on this project reads first."""
        if not isinstance(data, dict) or set(data) - {"projectId", "text", "kind"}:
            raise APIError(400, "invalid_field", "Notes need projectId and text (and optionally kind)")
        project = bounded_text(data.get("projectId"), "projectId", 80, True)
        text = bounded_text(data.get("text"), "text", 4000, True)
        kind = data.get("kind", "note")
        if kind not in NOTE_KINDS:
            raise APIError(400, "invalid_field", "kind must be note or handoff")
        with self.connection(True) as db:
            self._read(db, "projects", project)
            return self._activity(db, project, kind, text, author)

    def save_history(self, node, metrics, timestamp):
        self.save_history_many([(node, metrics, timestamp)])

    def save_history_many(self, samples, latest=()):
        """Store one poll in one transaction: every node's point and its latest snapshot.

        Also prunes the 24-hour table, rolls finished hours into hourly averages
        for the long ranges, and drops hourly rows older than ``history_days``.
        """
        if not samples and not latest:
            return
        rows = []
        for node, metrics, timestamp in samples:
            point = {key: metrics.get(key) for key in HISTORY_KEYS}
            point["at"] = iso(timestamp)
            rows.append((node, timestamp, json.dumps(point)))
        newest = max([timestamp for _, _, timestamp in samples] + [at for _, at, _ in latest])
        with self.connection(True) as db:
            db.executemany("INSERT OR REPLACE INTO history VALUES (?,?,?)", rows)
            db.executemany("INSERT OR REPLACE INTO node_latest VALUES (?,?,?)",
                           [(node, at, json.dumps(document)) for node, at, document in latest])
            db.execute("DELETE FROM history WHERE at < ?", (newest - HISTORY_RETENTION_SECONDS,))
            db.execute("DELETE FROM history_hourly WHERE at < ?", (newest - self.history_days * 86400,))
            for node in {node for node, _, _ in samples}:
                # The point cap only matters with polls faster than retention / cap. Find the oldest point
                # to keep through the (node, at) key and delete below it, instead of a NOT IN scan.
                cutoff = db.execute("SELECT at FROM history WHERE node=? ORDER BY at DESC LIMIT 1 OFFSET ?", (node, HISTORY_MAX_POINTS - 1)).fetchone()
                if cutoff:
                    db.execute("DELETE FROM history WHERE node=? AND at < ?", (node, cutoff[0]))
                self._roll_up(db, node, newest)

    @staticmethod
    def _roll_up(db, node, now):
        """Average each finished hour of raw points into history_hourly (at most the last day's hours)."""
        this_hour = math.floor(now / HOUR) * HOUR
        last = db.execute("SELECT MAX(at) FROM history_hourly WHERE node=?", (node,)).fetchone()[0]
        start = last + HOUR if last is not None else None
        if start is None:
            first = db.execute("SELECT MIN(at) FROM history WHERE node=?", (node,)).fetchone()[0]
            start = math.floor(first / HOUR) * HOUR if first is not None else this_hour
        start = max(start, this_hour - 25 * HOUR)
        for hour in range(int(start), int(this_hour), HOUR):
            points = [json.loads(row[0]) for row in db.execute("SELECT document FROM history WHERE node=? AND at>=? AND at<?", (node, hour, hour + HOUR))]
            if not points:
                continue
            average = {"at": iso(hour)}
            for key in HISTORY_KEYS:
                values = [p[key] for p in points if isinstance(p.get(key), (int, float))]
                if key in SUMMED_KEYS:
                    average[key] = round(sum(values), 2) if values else None
                else:
                    average[key] = round(sum(values) / len(values), 2) if values else None
            db.execute("INSERT OR REPLACE INTO history_hourly VALUES (?,?,?)", (node, hour, json.dumps(average)))

    def history(self, node, range_name):
        if node not in self.node_ids or range_name not in RANGE_SECONDS:
            raise APIError(400, "invalid_range", "Choose a known node and range " + ", ".join(RANGE_SECONDS))
        span = RANGE_SECONDS[range_name]
        table = "history" if span <= HISTORY_RETENTION_SECONDS else "history_hourly"
        since = self.clock() - span
        with self.connection() as db:
            count = db.execute(f"SELECT COUNT(*) FROM {table} WHERE node=? AND at>=?", (node, since)).fetchone()[0]
            if count <= MAX_CHART_POINTS:
                query, params = f"SELECT document FROM {table} WHERE node=? AND at>=? ORDER BY at", (node, since)
            else:
                # One point per time bucket, chosen in SQL: only about MAX_CHART_POINTS rows are decoded.
                query = f"SELECT document, MAX(at) AS last FROM {table} WHERE node=? AND at>=? GROUP BY CAST(at / ? AS INTEGER) ORDER BY last"
                params = (node, since, span / MAX_CHART_POINTS)
            points = [json.loads(row[0]) for row in db.execute(query, params)]
        return {"node": node, "range": range_name, "points": points, "retentionHours": HISTORY_RETENTION_SECONDS // 3600,
                "retentionDays": self.history_days, "hourly": table == "history_hourly"}

    def latest(self):
        """The last stored snapshot of every registered node (written by the hub each poll)."""
        with self.connection() as db:
            rows = db.execute("SELECT node, at, document FROM node_latest").fetchall()
        return {node: {**json.loads(document), "storedAt": iso(at)} for node, at, document in rows if node in self.node_ids}

    # ---- health check results --------------------------------------------------

    def record_checks(self, results, now):
        """Keep the latest result of each check and count up/total per hour for uptime.

        A result is stored when it changes (status, code, error, certificate days) and otherwise once a minute;
        the hourly counts are kept in memory and written in batches (lifecycle.HourCounter)."""
        hour = math.floor(now / HOUR) * HOUR
        for url, r in results.items():
            if r.get("status") in {"up", "down"}:
                self.check_counts.add(url, hour, r["status"] == "up")
        written = self.checks_written
        changed, keys = [], {}
        for url, r in results.items():
            keys[url] = key = (r.get("status"), r.get("httpStatus"), r.get("error"), r.get("certificateDaysLeft"))
            if written is None or url not in written or written[url][0] != key or not 0 <= now - written[url][1] < LATEST_WRITE_SECONDS:
                changed.append(url)
        gone = [] if written is None else [url for url in written if url not in results]
        counts = self.check_counts.take(now, hour)
        if written is not None and not (changed or gone or counts):
            return
        try:
            with self.connection(True) as db:
                if written is None:
                    db.execute("DELETE FROM check_latest")
                db.executemany("DELETE FROM check_latest WHERE url=?", [(url,) for url in gone])
                db.executemany("INSERT OR REPLACE INTO check_latest VALUES (?,?)", [(url, json.dumps(results[url])) for url in changed])
                db.executemany("INSERT INTO check_hourly VALUES (?,?,?,?) ON CONFLICT(url,hour) DO UPDATE SET up=up+excluded.up, "
                               "total=total+excluded.total", counts)
                if counts:
                    db.execute("DELETE FROM check_hourly WHERE hour < ?", (now - self.history_days * 86400,))
        except Exception:
            self.check_counts.put_back(counts)
            raise
        kept = {} if written is None else {url: entry for url, entry in written.items() if url in results}
        kept.update({url: (keys[url], now) for url in changed})
        self.checks_written = kept

    def flush_counts(self):
        """Write the hourly check counts kept in memory, whatever the time (when the hub stops)."""
        counts = self.check_counts.take_all()
        if not counts:
            return
        try:
            with self.connection(True) as db:
                db.executemany("INSERT INTO check_hourly VALUES (?,?,?,?) ON CONFLICT(url,hour) DO UPDATE SET up=up+excluded.up, "
                               "total=total+excluded.total", counts)
        except Exception:
            self.check_counts.put_back(counts)
            raise

    def check_uptime(self, now=None):
        """{url: {"24h": percent, "7d": percent, "30d": percent}} from the hourly counts, with those not yet written."""
        now = self.clock() if now is None else now
        result = {}
        pending = self.check_counts.pending()
        with self.connection() as db:
            for window, seconds in (("24h", 86400), ("7d", 7 * 86400), ("30d", 30 * 86400)):
                since = math.floor((now - seconds) / HOUR) * HOUR
                sums = {url: [up, total] for url, up, total in
                        db.execute("SELECT url, SUM(up), SUM(total) FROM check_hourly WHERE hour >= ? GROUP BY url", (since,))}
                for (url, hour), (up, total) in pending.items():
                    if hour >= since:
                        entry = sums.setdefault(url, [0, 0])
                        entry[0] += up
                        entry[1] += total
                for url, (up, total) in sums.items():
                    result.setdefault(url, {})[window] = round(up * 100 / total, 2) if total else None
        return result

    def latest_checks(self):
        with self.connection() as db:
            return {url: json.loads(document) for url, document in db.execute("SELECT url, document FROM check_latest")}


def _by(author):
    return f" (by {clean_text(author, 120)})" if author else ""


def _link_changes(old, new):
    before, after = {link["url"] for link in old}, {link["url"] for link in new}
    added, removed = sorted(after - before), sorted(before - after)
    parts = [f"added link {url[:120]}" for url in added] + [f"removed link {url[:120]}" for url in removed]
    return ("; " + "; ".join(parts)) if parts else ""


class CollectorUnreachable(OSError):
    """The node did not accept a connection, so the per-plugin fallback would fail too."""


class CollectorRefused(PermissionError):
    """The collector wants a password the hub does not have (or a different one)."""


class CollectorSilent(TimeoutError):
    """The node accepted the connection but sent nothing before the deadline.

    On /all this can be a collector that is slow to refresh, so the plugins are still asked; a plugin that is
    silent too means the collector is hung, and no more are asked."""


def fetch_fixed_json(url, allowed_urls, deadline_seconds=COLLECTOR_DEADLINE_SECONDS, authorization=None):
    """Fixed destinations only, no proxy/redirects, size and wall deadline caps."""
    if url not in set(allowed_urls):
        raise ValueError("Unknown collector destination")
    parsed = urlsplit(url)
    deadline = time.monotonic() + deadline_seconds
    connection = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=deadline_seconds)
    try:
        try:
            connection.connect()
        except OSError as error:
            raise CollectorUnreachable("Collector connection failed") from error
        headers = {"Accept": "application/json", "Connection": "close"}
        if authorization:
            headers["Authorization"] = authorization
        try:
            connection.request("GET", parsed.path, headers=headers)
            response = connection.getresponse()
        except (TimeoutError, socket.timeout) as error:  # socket.timeout is not a TimeoutError before Python 3.10
            raise CollectorSilent("Collector sent nothing") from error
        if response.status == 401:
            raise CollectorRefused("Collector refused the password" if authorization else "Collector needs a password")
        if response.status != 200:
            raise ValueError("Collector returned HTTP " + str(response.status))
        if response.getheader("Content-Encoding", "identity") not in {"", "identity"}:
            raise ValueError("Unsupported collector encoding")
        chunks, size = [], 0
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Collector deadline exceeded")
            # HTTPResponse owns the socket after Connection: close detaches it.
            if response.fp and response.fp.raw:
                response.fp.raw._sock.settimeout(remaining)
            chunk = response.read1(min(65536, MAX_RESPONSE + 1 - size))
            if not chunk:
                break
            size += len(chunk)
            if size > MAX_RESPONSE:
                raise ValueError("Collector response too large")
            chunks.append(chunk)
        return json.loads(b"".join(chunks))
    finally:
        connection.close()


def collector_allowlist(node_config):
    """Every URL the collector may request: each node's aggregate and plugin paths."""
    endpoints = {endpoint for config in node_config for endpoint in (config["url"], config.get("collector_url")) if endpoint}
    return frozenset(endpoints | {endpoint.rsplit("/", 1)[0] + "/" + plugin for endpoint in endpoints for plugin in PLUGIN_NAMES})


def fetch_glances(url, node_config, passwords=None):
    """Fetch one collector URL that belongs to the registry allow-list."""
    allowed = collector_allowlist(node_config)
    if url not in allowed or not url.endswith("/all"):
        raise ValueError("Unknown collector destination")
    node = next((n for n in node_config if url in (n.get("url"), n.get("collector_url"))), None)
    authorization = passwords.header(node["id"]) if passwords is not None and node else None
    auth = {"authorization": authorization} if authorization else {}
    started = time.monotonic()
    try:
        result = fetch_fixed_json(url, allowed, deadline_seconds=COLLECTOR_DEADLINE_SECONDS, **auth)
        if not isinstance(result, dict) or not isinstance(result.get("cpu"), dict) or not isinstance(result.get("mem"), dict):
            raise ValueError("Missing core collector data")
        result["_sourceMode"] = "all"
        return result
    except (CollectorUnreachable, CollectorRefused):
        raise  # a node that is down or locked: asking for each plugin would fail the same way
    except Exception as error:
        # A blocked or slow /all route must not make a reachable node appear offline. Glances sends no
        # headers until its refresh is done, so a busy collector is silent on /all but answers each plugin.
        # Fixed plugin paths, one after another on this node's reader (no more threads), within what is
        # left of the node's deadline. The core plugins come first. A plugin that is silent too means the
        # collector is hung: no more are asked, so a hung node costs at most the node's deadline.
        stop = started + NODE_DEADLINE_SECONDS
        if stop - time.monotonic() < 1:
            if isinstance(error, CollectorSilent):
                raise
            raise TimeoutError("Collector deadline exceeded") from error
        base = url.rsplit("/", 1)[0]
        result, missing, hung = {}, [], False
        for plugin in PLUGIN_NAMES:
            budget = min(COLLECTOR_DEADLINE_SECONDS, stop - time.monotonic())
            try:
                if hung or budget <= 0:
                    raise TimeoutError("Collector deadline exceeded")
                result[plugin] = fetch_fixed_json(base + "/" + plugin, allowed, deadline_seconds=budget, **auth)
            except CollectorSilent:
                hung = True
                missing.append(plugin)
            except Exception:
                missing.append(plugin)
        if not isinstance(result.get("cpu"), dict) and not isinstance(result.get("mem"), dict):
            if hung or isinstance(error, CollectorSilent):
                raise CollectorSilent("Collector sent nothing") from error
            raise TimeoutError("Core collectors unavailable") from error
        result["_sourceMode"], result["_missingSources"] = "plugins", missing
        return result


def uptime_seconds(value):
    if not isinstance(value, str):
        return None
    found = re.fullmatch(r"(?:(\d+) days?,\s*)?(\d+):(\d{2}):(\d{2})", value.strip())
    if not found:
        return None
    days, hours, minutes, seconds = (int(v or 0) for v in found.groups())
    if minutes >= 60 or seconds >= 60:
        return None
    return days * 86400 + hours * 3600 + minutes * 60 + seconds


def amp_entries(raw, name, now):
    amps = raw.get("amps", [])
    if not isinstance(amps, list):
        return [], None, True
    result = next((entry.get("result", "") for entry in amps if isinstance(entry, dict) and entry.get("name") == name), "")
    if not isinstance(result, str):
        return [], None, True
    rows = [line.split("|") for line in result[:65536].splitlines()[:201]]
    checked = next((row[1] for row in rows if len(row) == 2 and row[0] == "checked_at"), None)
    checked_ts = parse_time(checked)
    stale = checked_ts is None or now - checked_ts > STALE_SECONDS or checked_ts > now + 30
    return rows, checked, stale


def _dicts(value):
    return [entry for entry in value if isinstance(entry, dict)] if isinstance(value, list) else []


def _network_metrics(raw, metrics):
    network = _dicts(raw.get("network"))
    physical = [entry for entry in network if re.match(r"^(en|eth|wl)[a-zA-Z0-9_.:-]*$", str(entry.get("interface_name", "")))]
    selected = physical or [entry for entry in network if entry.get("interface_name") == "tailscale0"]
    metrics["networkInterface"] = " + ".join(clean_text(entry.get("interface_name"), 60) for entry in selected) or None
    metrics["networkScope"] = "physical interfaces" if physical else "Tailscale interface" if selected else None
    for output, source in (("networkRxBytesPerSec", "bytes_recv_rate_per_sec"), ("networkTxBytesPerSec", "bytes_sent_rate_per_sec")):
        values = [number(entry.get(source)) if (number(entry.get("time_since_update")) or 0) <= STALE_SECONDS else None for entry in selected]
        metrics[output] = sum(values) if values and all(value is not None for value in values) else None


def _sensor_and_power_metrics(raw, metrics):
    temperatures = [entry for entry in _dicts(raw.get("sensors")) if entry.get("unit") in {"C", "°C"} and number(entry.get("value"), maximum=150) is not None]
    preferred = next((entry for entry in temperatures if entry.get("label") in {"CPU", "Package id 0", "Tctl"}), temperatures[0] if temperatures else {})
    metrics["temperatureC"] = number(preferred.get("value"), maximum=150)
    metrics["temperatureLabel"] = clean_text(preferred.get("label"), 80) or None
    # An optional "Power" AMP reports scalar component watts; never label it wall power.
    power = next((entry.get("result") for entry in _dicts(raw.get("amps")) if entry.get("name") == "Power"), None)
    if isinstance(power, str) and re.fullmatch(r"\s*\d+(?:\.\d+)?\s*", power):
        metrics["componentPowerWatts"] = number(power.strip(), maximum=3000)
    metrics["powerWatts"] = metrics["componentPowerWatts"]
    metrics["componentPowerLabel"] = metrics["powerLabel"] = "Component power (not wall draw)"


def _int(value):
    try:
        return int(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


# Where the owner's data lives when "/" is only the system: macOS keeps "/" as a small sealed snapshot and
# everything else on the Data volume; Synology, QNAP and Unraid keep data on their own volumes.
DATA_MOUNTS = ("/System/Volumes/Data", "/volume1", "/share/CACHEDEV1_DATA", "/mnt/user")


def main_disk(filesystems):
    by_mount = {entry.get("mount", entry.get("mnt_point")): entry for entry in filesystems}
    for mount in (*DATA_MOUNTS, "/"):
        if mount in by_mount:
            return by_mount[mount]
    return {}


# File systems that never hold the owner's data, should a collector send them; and the kernel's, snap's and
# containers' own mounts.
NOT_DATA_TYPES = {"tmpfs", "devtmpfs", "ramfs", "overlay", "overlayfs", "aufs", "squashfs", "iso9660", "udf", "proc", "sysfs",
                  "cgroup", "cgroup2", "devpts", "mqueue", "debugfs", "tracefs", "securityfs", "pstore", "bpf", "configfs",
                  "fusectl", "efivarfs", "binfmt_misc", "hugetlbfs", "autofs", "nsfs", "devfs", "nfs", "nfs4", "cifs", "smb3",
                  "smbfs", "9p", "fuse.sshfs", "fuse.lxcfs", "fuse.snapfuse", "fuse.gvfsd-fuse", "fuse.portal"}
SYSTEM_MOUNTS = ("/proc", "/sys", "/dev", "/run", "/snap", "/var/snap")
CONTAINER_MOUNTS = ("/var/lib/docker/", "/var/lib/containers/", "/var/lib/kubelet/", "/var/lib/lxd/", "/var/lib/incus/",
                    "/var/lib/rancher/", "/var/lib/snapd/")
# An Incus or LXD storage pool's root is a file system of its own (often a loop file) and is watched.
STORAGE_POOL = re.compile(r"^(/var/lib/(incus|lxd)|/var/snap/lxd/common/lxd)/storage-pools/[^/]+$")
# macOS: the system's own APFS volumes, the recovery volume and Xcode's simulator runtimes (disk images).
MAC_SYSTEM_MOUNTS = ("/System/Volumes/", "/Library/Developer/CoreSimulator/")
MAC_DATA_VOLUME = "/System/Volumes/Data"
MAX_DISKS = 32


def _not_data(mount, options):
    """True for a mount that never holds the owner's data, or that cannot fill up."""
    if STORAGE_POOL.match(mount):
        return False
    if mount == MAC_DATA_VOLUME:
        return False
    if "dontbrowse" in options or "nobrowse" in options:  # macOS hides it from Finder: a system volume or a backup
        return True
    return (mount == "/Volumes/Recovery" or mount.startswith(MAC_SYSTEM_MOUNTS) or "/.zfs/" in mount
            or mount.startswith(CONTAINER_MOUNTS) or any(mount == path or mount.startswith(path + "/") for path in SYSTEM_MOUNTS))


def _disk(mount, device, kind, used, total, percent=None):
    if percent is None:
        percent = min(100, round(used * 100 / total, 1)) if total else None
    return {"mount": mount, "device": device, "fsType": kind, "usedBytes": used, "totalBytes": total, "percent": percent}


def filesystems(entries):
    """Every file system of the node that holds data, each once, the main disk first.

    Bind mounts and btrfs subvolumes repeat one file system and are listed once. A ZFS pool's datasets share the
    pool's free space, so they become one entry: the datasets' data plus the free space (snapshots are not counted
    unless the node's reader sends the pool's own figures).

    Read-only file systems (Glances' ``options``) cannot fill up and are left out, as Glances leaves them out of its
    own alerts; a read-only "/" stays only when it is the main disk, marked ``readOnly`` so it does not alert.
    """
    def rank(entry):
        return (entry["mount"] not in ("/", *DATA_MOUNTS), len(entry["mount"]), entry["mount"])
    cleaned = []
    for entry in entries:
        mount = "".join(c for c in clean_text(entry.get("mnt_point"), 120) if c >= " ")
        kind = clean_text(entry.get("fs_type"), 40).lower()
        device = "".join(c for c in clean_text(entry.get("device_name"), 120) if c >= " ")
        options = set(clean_text(entry.get("options"), 400).split(","))
        used, total = number(entry.get("used")), number(entry.get("size"))
        read_only = "ro" in options or "read-only" in options
        if (not mount or not total or used is None or kind in NOT_DATA_TYPES or _not_data(mount, options)
                or (read_only and mount != "/")):
            continue
        cleaned.append({"mount": mount, "device": device, "fsType": kind, "used": used, "total": total,
                        "percent": number(entry.get("percent"), maximum=100), "readOnly": read_only})
    found, seen, pools = [], set(), {}
    for entry in sorted(cleaned, key=rank):
        if entry["fsType"] == "zfs":
            datasets = pools.setdefault(entry["device"].split("/")[0] or entry["mount"], {})
            datasets.setdefault(entry["device"] or entry["mount"], entry)
            continue
        # A /dev device is one file system; other sources (mergerfs, shfs) can share a name, so the size is added. Use
        # changes between the readings of two mounts, so it counts only where there is no device to tell them apart.
        device = entry["device"]
        same = device if device.startswith("/dev/") else (device, entry["fsType"], entry["total"]) + (() if device else (entry["used"],))
        if same not in seen:
            seen.add(same)
            disk = _disk(entry["mount"], device, entry["fsType"], entry["used"], entry["total"], entry["percent"])
            if entry["readOnly"]:
                disk["readOnly"] = True
            found.append(disk)
    for pool, datasets in pools.items():
        first = next(iter(datasets.values()))  # the pool's shortest mount point
        used = sum(entry["used"] for entry in datasets.values())
        free = max(max(0, entry["total"] - entry["used"]) for entry in datasets.values())
        found.append(_disk(first["mount"], pool, "zfs", used, used + free))
    found.sort(key=rank)
    main = main_disk(found)
    rest = [entry for entry in found if entry is not main and not entry.get("readOnly")]  # a read-only "/" only as the main disk
    if len(rest) >= MAX_DISKS:
        # Keep the fullest, by whole percent and then by mount, so the set does not change with every small movement.
        keep = {id(entry) for entry in sorted(rest, key=lambda e: (-int(e["percent"] or 0), e["mount"]))[:MAX_DISKS - 1]}
        rest = [entry for entry in rest if id(entry) in keep]
    return ([main] if main else []) + rest


PROCESSES_AMP = "Processes"
MAX_PROCESSES = 200


# Process names must never carry arguments (they often hold passwords and tokens). The node's reader drops them;
# the hub drops them again for readers that predate that, cutting at the first word that looks like an argument.
PROCESS_ARGUMENT = re.compile(r"^(?:-|\S*=|\S*://|\S*@|/)")


def process_name(name):
    words = clean_text(name, 200).split()
    for index, word in enumerate(words[1:], 1):
        if PROCESS_ARGUMENT.match(word):
            words = words[:index]
            break
    return " ".join(words)[:64]


def parse_processes(raw, now):
    """The "Processes" AMP: the busiest processes by CPU and memory (program names only, never arguments)."""
    rows, checked, stale = amp_entries(raw, PROCESSES_AMP, now)
    if checked is None:
        return None
    total = next((_int(row[1]) for row in rows if row[0] == "total" and len(row) == 2), None)
    items = []
    for row in rows:
        if row[0] != "proc" or len(row) != 9 or len(items) >= MAX_PROCESSES:
            continue
        items.append({"pid": _int(row[1]), "name": process_name(row[2]), "user": clean_text(row[3], 32),
                      "cpuPercent": number(row[4], maximum=100000), "memoryPercent": number(row[5], maximum=100),
                      "memoryBytes": number(row[6]), "threads": _int(row[7]) or None, "state": clean_text(row[8], 4)})
    return {"checkedAt": checked, "stale": stale, "total": total, "items": items}


def pi_flags(bits):
    """Raspberry Pi ``get_throttled`` bits: 0 under-voltage, 1 frequency capped, 2 throttled, 3 soft temperature limit;
    the same four plus 16 mean "has happened since boot"."""
    return {"undervoltageNow": bool(bits & 0x1), "undervoltageSinceBoot": bool(bits & 0x10000),
            "throttledNow": bool(bits & 0xE), "throttledSinceBoot": bool(bits & 0xE0000)}


def parse_facts(raw, now):
    """The "Facts" AMP: throttle counters, CPU clocks, GPUs and (opt-in) sessions and logins."""
    rows, checked, stale = amp_entries(raw, FACTS_AMP, now)
    facts = {"metrics": {}, "sessions": None, "logins": None, "failedLogins24h": None, "gpus": None, "factsCheckedAt": checked,
             "factsStale": stale}
    if stale:
        return facts
    metrics = facts["metrics"]
    sessions, logins, gpus = [], [], []
    for row in rows:
        kind = row[0]
        if kind == "throttle" and len(row) >= 3:
            metrics["throttleCount"] = _int(row[1])
            metrics["throttleMs"] = _int(row[3]) if len(row) > 3 else None
            facts["throttleSource"] = clean_text(row[2], 20)
        elif kind == "freq" and len(row) == 3:
            current, maximum = _int(row[1]), _int(row[2])
            if current and maximum:
                metrics.update(cpuFreqMhz=current, cpuMaxFreqMhz=maximum, cpuFreqPercent=round(min(100, current * 100 / maximum), 1))
        elif kind == "speedlimit" and len(row) == 2:
            metrics["cpuSpeedLimitPercent"] = number(row[1], maximum=100)
        elif kind == "temp" and len(row) == 3 and number(row[1], minimum=-20, maximum=150) is not None:
            metrics.update(temperatureC=number(row[1], minimum=-20, maximum=150), temperatureLabel=clean_text(row[2], 40) or "CPU")
        elif kind == "pi" and len(row) == 2 and _int(row[1]) is not None:
            metrics.update(pi_flags(_int(row[1])))
        elif kind == "session" and len(row) == 5:
            sessions.append({"user": clean_text(row[1], 64), "from": clean_text(row[2], 120), "since": clean_text(row[3], 40), "terminal": clean_text(row[4], 32)})
        elif kind == "login" and len(row) == 4:
            logins.append({"user": clean_text(row[1], 64), "from": clean_text(row[2], 120), "when": clean_text(row[3], 60)})
        elif kind == "failed" and len(row) == 2:
            facts["failedLogins24h"] = _int(row[1])
        elif kind == "gpu" and len(row) == 8 and len(gpus) < MAX_GPUS:
            gpus.append({"id": clean_text(row[1], 20), "name": clean_text(row[2], 80), "percent": number(row[3], maximum=100),
                         "memoryUsedBytes": number(row[4]), "memoryTotalBytes": number(row[5]) or None,
                         "temperatureC": number(row[6], minimum=-20, maximum=150), "powerWatts": number(row[7], maximum=3000)})
    # Lists appear only when the node reports them, so "none logged in" differs from "not shared".
    if any(row[0] == "session" for row in rows) or any(row[0] == "sessions" for row in rows):
        facts["sessions"] = sessions[:50]
    if logins:
        facts["logins"] = logins[:10]
    if gpus:
        facts["gpus"] = gpus
        metrics.update(gpu_metrics(gpus))
    return facts


def gpu_metrics(gpus):
    """The node's GPU figures for history and alerts: the busiest and hottest GPU, and memory and power over all."""
    def values(key):
        return [gpu[key] for gpu in gpus if gpu[key] is not None]
    sized = [gpu for gpu in gpus if gpu["memoryUsedBytes"] is not None and gpu["memoryTotalBytes"]]
    return {"gpuPercent": max(values("percent"), default=None), "gpuTemperatureC": max(values("temperatureC"), default=None),
            "gpuPowerWatts": round(sum(values("powerWatts")), 1) if values("powerWatts") else None,
            "gpuMemoryPercent": round(min(100, sum(g["memoryUsedBytes"] for g in sized) * 100 / sum(g["memoryTotalBytes"] for g in sized)), 1)
            if sized else None}


def parse_storage(raw, now):
    """The "Storage" AMP: pool and RAID health, drive temperatures and SMART; None when the node has no storage reader."""
    rows, checked, stale = amp_entries(raw, STORAGE_AMP, now)
    if checked is None:
        return None
    pools, drives = [], []
    for row in rows:
        if row[0] == "pool" and len(row) == 5 and row[1] in {"zfs", "md"} and len(pools) < 32:
            pools.append({"kind": row[1], "name": clean_text(row[2], 80), "health": row[3] if row[3] in POOL_HEALTH else "unknown",
                          "detail": clean_text(row[4], 120)})
        elif row[0] == "drive" and len(row) == 5 and len(drives) < 32:
            drives.append({"device": clean_text(row[1], 20), "model": clean_text(row[2], 60),
                           "smart": row[3] if row[3] in SMART_RESULTS else None,
                           "temperatureC": number(row[4], minimum=-20, maximum=150)})
    return {"checkedAt": checked, "stale": stale, "pools": pools, "drives": drives}


def sanitize_glances(raw, now):
    """Build explicit safe fields; never forward a Glances object wholesale."""
    if not isinstance(raw, dict):
        raise ValueError("Invalid collector response")
    metrics = dict.fromkeys(METRIC_KEYS)
    cpu = raw.get("cpu") if isinstance(raw.get("cpu"), dict) else {}
    mem = raw.get("mem") if isinstance(raw.get("mem"), dict) else {}
    load = raw.get("load") if isinstance(raw.get("load"), dict) else {}
    interval = number(cpu.get("time_since_update"))
    metrics["cpuPercent"] = number(cpu.get("total"), maximum=100) if interval is None or interval <= STALE_SECONDS else None
    metrics["sampleIntervalSeconds"] = interval
    metrics["cpuCores"] = number(cpu.get("cpucore"))
    metrics["memoryUsedBytes"] = number(mem.get("used"))
    metrics["memoryTotalBytes"] = number(mem.get("total"))
    metrics["memoryPercent"] = number(mem.get("percent"), maximum=100)
    metrics["load1"] = number(load.get("min1"))
    metrics["uptimeSeconds"] = uptime_seconds(raw.get("uptime"))
    disks = filesystems(_dicts(raw.get("fs")))
    root = main_disk(disks)
    metrics["diskUsedBytes"] = root.get("usedBytes")
    metrics["diskTotalBytes"] = root.get("totalBytes")
    metrics["diskPercent"] = root.get("percent")
    metrics["diskMount"] = root.get("mount")
    _network_metrics(raw, metrics)
    _sensor_and_power_metrics(raw, metrics)
    rows, checked, stale = amp_entries(raw, "Services", now)
    services = [{"name": clean_text(row[0], 120), "state": "unknown" if stale else clean_text(row[1], 60), "subState": "stale sample" if stale else clean_text(row[2], 120), "checkedAt": checked, "stale": stale} for row in rows if len(row) == 3 and row[0] != "checked_at"]
    if stale:
        metrics["componentPowerWatts"] = metrics["powerWatts"] = None
    env_rows, env_checked, env_stale = amp_entries(raw, ENVIRONMENTS_AMP, now)
    environments, capacity = parse_environments(env_rows, env_checked, env_stale)
    facts = parse_facts(raw, now)
    metrics.update(facts.pop("metrics"))
    return {**facts, "metrics": metrics, "disks": disks, "storage": parse_storage(raw, now), "services": services, "servicesCheckedAt": checked, "servicesStale": stale,
            "environments": environments, "environmentsFailed": [] if env_stale else failed_sources(env_rows),
            "environmentsError": "config" if not env_stale and config_failed(env_rows) else None,
            "environmentsCheckedAt": env_checked, "environmentsStale": env_stale, "capacity": capacity, "sampleIntervalSeconds": interval, "partial": bool(raw.get("_missingSources")), "missingSources": [name for name in raw.get("_missingSources", []) if name in PLUGIN_NAMES], "sourceMode": raw.get("_sourceMode", "all")}


class ClusterCollector:
    def __init__(self, store, fetcher, clock=time.time, poll_seconds=POLL_SECONDS, node_config=(), ssh_reader=None):
        self.store, self.fetcher, self.clock, self.poll_seconds = store, fetcher, clock, poll_seconds
        self.ssh_reader = ssh_reader  # reads "transport": "ssh" nodes
        self.node_config = tuple(node_config)
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.thread = None
        self.before_cycle = None  # called at the start of each poll, e.g. to reload the registry
        # Called every poll interval on a thread of its own (health checks, then alerts), so slow nodes never
        # delay checks and slow checks never delay nodes. It starts once the first poll is stored.
        self.after_cycle = None
        self.samples = {config["id"]: self._new_sample(config) for config in self.node_config}
        # {"finishedAt", "seconds", "slowest", "error"} for LabMon's own health page: when the last poll was stored,
        # and the slowest node read since the one before (seconds, node id).
        self.last_cycle = None
        self.processes = {}  # node id -> the latest process list; memory only, never in the snapshot or the database
        self.pool = None  # the node readers, created on first use (MAX_NODE_READS threads at most)
        self.due = {}  # node id -> time.monotonic() when its next read is due
        self.reading = set()  # node ids being read, or waiting for a reader
        self.read_started = {}  # node id -> time.monotonic() when its running read began
        self.pending = []  # (node, metrics, at) read since the last store
        self.pending_since = None  # time.monotonic() when the first of them was ready
        self.store_error = None  # the error type of the last failed store, until one succeeds
        self.after_stop = None  # called once the collector has stopped, e.g. to write counts kept in memory
        self.slowest = (None, 0.0)  # (node id, seconds) of the slowest read since the last store
        self.latest_written = {}  # node id -> (clock time, signature, lastSuccess) of its stored snapshot
        self.wake = threading.Event()  # a read finished: look for nodes that are due
        self.first_poll = threading.Event()
        self.side_thread = None

    @staticmethod
    def _new_sample(config):
        return {"id": config["id"], "name": config["name"], "role": config["role"], "tags": list(config.get("tags") or []), "transport": config.get("transport", "tailscale"), "status": "loading", "checkedAt": None, "lastSuccess": None, "latencyMs": None, "error": None, "metrics": dict.fromkeys(METRIC_KEYS), "disks": [], "services": [], "source": {"url": config["url"], "lastCheckedAt": None}, "servicesStale": True, "environments": [], "environmentsStale": True, "capacity": None}

    def replace_nodes(self, node_config):
        """Switch to a new node list; nodes that stay keep their last sample."""
        with self.lock:
            self.node_config = tuple(node_config)
            old = self.samples
            self.samples = {
                config["id"]: {**old[config["id"]], "name": config["name"], "role": config["role"], "tags": list(config.get("tags") or []),
                               "transport": config.get("transport", "tailscale")}
                if config["id"] in old else self._new_sample(config)
                for config in self.node_config
            }
            self.due = {ident: due for ident, due in self.due.items() if ident in self.samples}

    def _collect(self, config):
        started = time.monotonic()
        now = self.clock()
        try:
            if config.get("transport") == "ssh":
                if self.ssh_reader is None:
                    raise OSError("No SSH reader configured")
                raw = self.ssh_reader(config)
            else:
                raw = self.fetcher(config.get("collector_url", config["url"]))
            sanitized = sanitize_glances(raw, now)
            processes = parse_processes(raw, now)
            if processes is not None:
                with self.lock:
                    self.processes[config["id"]] = processes
            with self.lock:
                previous = (self.samples.get(config["id"]) or {}).get("metrics") or {}
            for count_key, delta_key, scale in (("throttleCount", "throttleEvents", 1), ("throttleMs", "throttledSeconds", 1000)):
                before, after = previous.get(count_key), sanitized["metrics"].get(count_key)
                if isinstance(before, int) and isinstance(after, int):
                    # Counters restart at boot: a smaller value means the new count is all new.
                    sanitized["metrics"][delta_key] = round((after - before if after >= before else after) / scale, 3)
            sanitized["environments"] = with_kind(sanitized["environments"], config.get("runtime"))
            failed = sanitized.pop("environmentsFailed", [])
            if failed or sanitized["environmentsError"]:
                with self.lock:
                    before = (self.samples.get(config["id"]) or {}).get("environments")
                # Invalid settings on the node: keep what was last seen, marked stale, and say why.
                sanitized["environments"] = mark_stale(before or []) if sanitized["environmentsError"] else keep_failed(sanitized["environments"], before, failed)
            scope = config.get("power_scope") or config["name"] + " component power"
            sanitized["metrics"]["componentPowerLabel"] = sanitized["metrics"]["powerLabel"] = scope + " (not wall draw)"
            with self.lock:
                sample = {**self.samples[config["id"]], **sanitized, "status": "online", "checkedAt": iso(now), "lastSuccess": iso(now), "latencyMs": round((time.monotonic() - started) * 1000, 1), "error": None, "source": {"url": config["url"], "lastCheckedAt": iso(now)}}
                self.samples[config["id"]] = sample
            return config["id"], sample["metrics"], now
        except Exception as error:
            # Error types only: library messages may contain destinations/headers.
            category = ("host_key_changed" if isinstance(error, HostKeyChanged) else "password_refused" if isinstance(error, CollectorRefused)
                        else "reader_missing" if isinstance(error, ReaderMissing) else "timeout" if isinstance(error, (TimeoutError, socket.timeout))
                        else "unreachable" if isinstance(error, OSError) else "invalid_response")
            with self.lock:
                old = self.samples.get(config["id"])
                if old is None:  # the node left the registry while it was read
                    return None
                self.samples[config["id"]] = {**old, "status": "stale" if old["lastSuccess"] else "offline", "checkedAt": iso(now), "error": category, "source": {"url": config["url"], "lastCheckedAt": iso(now)}}
            return config["id"], {}, now

    def _executor(self):
        with self.lock:
            if self.pool is None:
                self.pool = concurrent.futures.ThreadPoolExecutor(max_workers=MAX_NODE_READS, thread_name_prefix="cluster-node")
            return self.pool

    def _read(self, config):
        """Read one node and keep its point for the next store; its next read is due one interval after this one began."""
        started = time.monotonic()
        with self.lock:
            self.read_started[config["id"]] = started
        try:
            point = self._collect(config)
        except Exception:  # _collect records failures itself; this only guards the scheduler
            point = None
        seconds = time.monotonic() - started
        with self.lock:
            self.reading.discard(config["id"])
            self.read_started.pop(config["id"], None)
            if config["id"] in self.samples:
                self.due[config["id"]] = started + self.poll_seconds
                if point is not None:
                    self.pending.append(point)
                    if self.pending_since is None:
                        self.pending_since = time.monotonic()
                if seconds >= self.slowest[1]:
                    self.slowest = (config["id"], seconds)
        self.wake.set()
        return point

    def _dispatch(self):
        """Start a read of every node that is due and not being read; return the seconds until the next one is due."""
        now = time.monotonic()
        with self.lock:
            ready = [config for config in self.node_config if config["id"] not in self.reading and self.due.get(config["id"], 0) <= now]
            self.reading.update(config["id"] for config in ready)
            waiting = [self.due.get(config["id"], 0) for config in self.node_config if config["id"] not in self.reading]
        for config in ready:
            self._executor().submit(self._read, config)
        return min(waiting) - now if waiting else self.poll_seconds

    def _store_ready(self):
        """Store the points read so far once no read is running, or STORE_DELAY_SECONDS after the first was ready,
        so each point is stored soon after its read; return the seconds until that is due."""
        with self.lock:
            since, busy = self.pending_since, bool(self.reading)
        if since is None:
            return self.poll_seconds
        left = since + STORE_DELAY_SECONDS - time.monotonic() if busy else 0
        if left > 0:
            return left
        try:
            self.store_pending()
            self.store_error = None
        except Exception as failure:  # the points wait for the next read or the next interval
            self.store_error = type(failure).__name__
        return self.poll_seconds

    def late_nodes(self):
        """Nodes whose read is more than one interval overdue: a hung reader, or more slow nodes than readers.

        A read that is running is late only if it began late or has run more than an interval past its deadline,
        so a node whose reads take longer than the interval is not counted here (Settings names it separately)."""
        now = time.monotonic()
        with self.lock:
            late = []
            for ident, due in self.due.items():
                began = self.read_started.get(ident)
                overdue = now - due if began is None else max(began - due, now - began - NODE_DEADLINE_SECONDS)
                if overdue > self.poll_seconds:
                    late.append(ident)
            return sorted(late)

    def store_pending(self):
        """Store the points read since the last store, in one transaction, with the snapshots that are due.

        The snapshot is stored too, so `labmon` and MCP tools can read live state without the hub's memory. A node's
        snapshot is rewritten when what it says changes, and otherwise every LATEST_WRITE_SECONDS (sooner with slow polls)."""
        with self.lock:
            points, self.pending, self.pending_since = self.pending, [], None
        now, latest, signatures = self.clock(), [], {}
        for node in self.snapshot():
            storage = node.get("storage") or {}
            signature = json.dumps([node.get("status"), node.get("error"), node.get("servicesStale"), node.get("environmentsStale"),
                                    node.get("environmentsError"), node.get("tags"),
                                    [(s.get("name"), s.get("state"), s.get("subState")) for s in node.get("services") or []],
                                    [(e.get("name"), e.get("state")) for e in node.get("environments") or []],
                                    [(p.get("name"), p.get("health")) for p in storage.get("pools") or []],
                                    [(d.get("device"), d.get("smart")) for d in storage.get("drives") or []]])
            success = parse_time(node.get("lastSuccess"))
            written = self.latest_written.get(node["id"])
            # `labmon` and the MCP tools call a node stale when its stored lastSuccess is STALE_SECONDS old: rewrite a
            # newer reading before the stored one could get that old by the next store.
            aging = (written is not None and success is not None and success > (written[2] or 0)
                     and now - (written[2] or 0) + self.poll_seconds + LATEST_MARGIN_SECONDS >= STALE_SECONDS)
            if written is None or written[1] != signature or not 0 <= now - written[0] < LATEST_WRITE_SECONDS or aging:
                latest.append((node["id"], now, node))
                signatures[node["id"]] = (now, signature, success)
        try:
            self.store.save_history_many(points, latest)
        except Exception:
            with self.lock:  # try again with the next store, keeping at most MAX_PENDING_POLLS polls' worth
                self.pending[:0] = points[-MAX_PENDING_POLLS * max(1, len(self.node_config)):]
            raise
        self.latest_written.update(signatures)

    def collect_once(self):
        """Read every node now, wait for all of them and store the poll (the first poll, and tests)."""
        if not self.node_config:
            return
        configs = self.node_config
        with self.lock:
            self.reading.update(config["id"] for config in configs)
        list(self._executor().map(self._read, configs))
        self.store_pending()

    def _cycle(self, first):
        started, error = time.monotonic(), None
        try:
            if self.before_cycle:
                self.before_cycle()
            if first:
                self.collect_once()  # every node at once, so the first poll is stored whole
            else:
                self.store_pending()  # anything left, and snapshots that went stale with time
            self.store_error = None
        except Exception as failure:
            error = type(failure).__name__  # A transient storage issue must not kill the HTTP service.
        error = error or self.store_error
        with self.lock:
            (slowest, seconds), self.slowest = self.slowest, (None, 0.0)
        self.last_cycle = {"finishedAt": self.clock(), "seconds": round(seconds, 2), "slowest": slowest, "error": error}
        return started

    def _run(self):
        """Each node is read when it is due, one interval after its last read began; a slow node delays only
        itself. Points are stored soon after their reads finish, and once more every interval."""
        first = True
        while not self.stop_event.is_set():
            started = self._cycle(first)
            first = False
            self.first_poll.set()
            while not self.stop_event.is_set():
                self.wake.clear()
                left = started + self.poll_seconds - time.monotonic()
                if left <= 0:
                    break
                self.wake.wait(max(0.05, min(left, self._dispatch(), self._store_ready())))

    def _run_after_cycle(self):
        self.first_poll.wait()
        while not self.stop_event.is_set():
            started = time.monotonic()
            try:
                self.after_cycle()
            except Exception as failure:  # e.g. storage; the next interval tries again
                print(f"labmon: health checks failed: {type(failure).__name__}", file=sys.stderr, flush=True)
            self.stop_event.wait(max(1, self.poll_seconds - (time.monotonic() - started)))

    def start(self):
        if self.thread is None:
            self.thread = threading.Thread(target=self._run, daemon=True, name="cluster-collector")
            self.thread.start()
            if self.after_cycle:
                self.side_thread = threading.Thread(target=self._run_after_cycle, daemon=True, name="health-checks")
                self.side_thread.start()

    def stop(self):
        self.stop_event.set()
        self.wake.set()
        self.first_poll.set()
        deadline = time.monotonic() + STOP_WAIT_SECONDS
        if self.thread is not None:
            self.thread.join(timeout=5)
        if self.side_thread is not None:
            # A round of checks that is still running records its results and counts when it ends: wait for it, so
            # those are in memory before they are written below.
            self.side_thread.join(timeout=max(0.1, deadline - time.monotonic()))
            if self.side_thread.is_alive():
                print("labmon: health checks were still running at shutdown; their results are not saved",
                      file=sys.stderr, flush=True)
        if self.pool is not None:
            self.pool.shutdown(wait=False, cancel_futures=True)
        if self.thread is not None:  # write what is kept in memory, so a restart loses nothing
            for step in (self.store_pending, self.after_stop):
                try:
                    if step:
                        step()
                except Exception as failure:
                    print(f"labmon: saving at shutdown failed: {type(failure).__name__}", file=sys.stderr, flush=True)

    def snapshot(self):
        now = self.clock()
        with self.lock:
            nodes = copy.deepcopy(list(self.samples.values()))
        waits = {config["id"]: config.get("offline_alert", True) for config in self.node_config}
        for node in nodes:
            if waits.get(node["id"], True) is not True:
                node["offlineAlert"] = waits[node["id"]]  # the registry's offline_alert: this node may sleep
            last_success = parse_time(node["lastSuccess"])
            node["sampleAgeSeconds"] = round(max(0, now - last_success), 1) if last_success is not None else None
            if last_success is not None and now - last_success > STALE_SECONDS:
                node["status"] = "offline" if node["error"] else "stale"
                node["metrics"] = {**node["metrics"], **dict.fromkeys(METRIC_KEYS)}
                node["disks"] = []
            # Service freshness is independent of the metrics collector.
            checked = parse_time(node.get("servicesCheckedAt"))
            stale = checked is None or now - checked > STALE_SECONDS or checked > now + 30
            node["servicesStale"] = stale
            if stale:
                node["services"] = [{**entry, "state": "unknown", "stale": True, "subState": "stale sample"} for entry in node["services"]]
            checked = parse_time(node.get("environmentsCheckedAt"))
            node["environmentsStale"] = checked is None or now - checked > STALE_SECONDS or checked > now + 30
            if node["environmentsStale"]:
                node["environments"] = mark_stale(node.get("environments", []))
        return nodes


class TrackerApp:
    def __init__(self, state_dir, node_config=(), fetcher=None, clock=time.time, poll_seconds=POLL_SECONDS, hub_node=None, watcher=None,
                 tailnet_domain="", extra_check_hosts=(), prober=None, history_days=DEFAULT_HISTORY_DAYS,
                 alerts=None, tailnet=None, notifier=None, ssh_reader=None, ssh_key=None, lifecycle=None, collector_passwords=None):
        self.clock = clock
        self.poll_seconds = poll_seconds
        self.node_config = tuple(node_config)
        self.collector_source = hub_node or "hub"
        self.store = TrackerStore(state_dir, clock, node_ids=(node["id"] for node in self.node_config), history_days=history_days)
        self.uptime = {}
        self.after_poll = []  # extra steps after checks, e.g. alerts
        self.tailnet = tailnet  # TailnetDevices, or None when tailscale is not available
        self.alert_config = alerts or AlertConfig()
        self.alerts = AlertEngine(self.alert_config, self.store, notifier, hub=self.collector_source)
        self.after_poll.append(self.run_alerts)
        self.dashboard = DashboardStore(self.store)
        self.catalog = CatalogStore(self.store)
        self.agents = AgentStore(self.store)
        self.lifecycle = Lifecycle(self.store, clock)
        self.lifecycle_rules = dict(lifecycle or {"quiet_days": 30, "sunset_days": 90})
        self.after_poll.append(self.record_lifecycle)
        self.default_fetcher = fetcher is None
        self.collector_passwords = collector_passwords  # a CollectorPasswords, or None to send no password
        fetcher = fetcher or functools.partial(fetch_glances, node_config=self.node_config, passwords=self.collector_passwords)
        self.ssh_reader = ssh_reader or SshReader(state_dir, ssh_key or DEFAULT_SSH_KEY)
        if hasattr(self.ssh_reader, "update"):
            self.ssh_reader.update(self.node_config)
        self.collector = ClusterCollector(self.store, fetcher, clock, poll_seconds, node_config=self.node_config, ssh_reader=self.ssh_reader)
        self.watcher = watcher
        self.collector.before_cycle = self.reload_nodes if watcher else None
        self.tailnet_domain, self.extra_check_hosts = tailnet_domain, tuple(extra_check_hosts)
        self.checks = CheckRunner(self._check_hosts(), **({"prober": prober} if prober else {}), clock=clock)
        self.collector.after_cycle = self.run_checks
        self.collector.after_stop = self.flush
        self.settings = None  # a SettingsService when the hub runs from a config file

    def apply_settings(self, config):
        """Use new editable settings at once (poll interval, history, check hosts, alert rules)."""
        self.poll_seconds = self.collector.poll_seconds = config.poll_seconds
        self.store.history_days = config.history_days
        self.extra_check_hosts = tuple(config.check_hosts)
        self.checks.allowed_hosts = self._check_hosts()
        alerts = dataclasses.replace(self.alert_config, enabled=config.alerts.enabled, rules=dict(config.alerts.rules),
                                     repeat_hours=config.alerts.repeat_hours)
        self.alert_config = self.alerts.config = alerts
        self.lifecycle_rules = config.lifecycle_rules

    def record_activity(self, text):
        with self.store.connection(True) as db:
            self.store._activity(db, None, "settings", clean_text(text, 2000))

    def settings_call(self, call, *args, **kwargs):
        if self.settings is None:
            raise APIError(404, "settings_unavailable", "This hub runs without a config file, so its settings cannot be shown")
        try:
            return getattr(self.settings, call)(*args, **kwargs)
        except SettingsError as error:
            raise APIError(error.status, error.code, error.message, error.current)

    def _check_hosts(self):
        return check_hosts(self.node_config, self.tailnet_domain, self.extra_check_hosts)

    def run_checks(self):
        """Probe the live layout's check targets, then run the other after-poll steps (every poll interval, on its own thread)."""
        # The layout's checks, then the health URL of every service in the catalog.
        spec = self.dashboard.current()["spec"]
        checks = spec_checks(spec)
        for url, expect in self.catalog.health_checks().items():
            checks.setdefault(url, expect)
        results = self.checks.run(checks, spec_tls(spec))
        now = self.clock()
        self.store.record_checks(results, now)
        self.uptime = self.store.check_uptime(now)
        for step in self.after_poll:
            try:
                step()
            except Exception as error:  # one failing step must not stop collection
                print(f"labmon: {getattr(step, '__name__', 'after-poll step')} failed: {type(error).__name__}", file=sys.stderr, flush=True)
        return results

    def record_lifecycle(self):
        return self.lifecycle.record(self.collector.snapshot(), self.clock())

    def flush(self):
        """Write the uptime counts and times kept in memory (when the hub stops). Each is written even when the
        other fails (the database busy, say)."""
        for name, step in (("check counts", self.store.flush_counts), ("service times", self.lifecycle.flush)):
            try:
                step()
            except Exception as failure:
                print(f"labmon: saving {name} at shutdown failed: {type(failure).__name__}", file=sys.stderr, flush=True)

    def nodes_view(self):
        """The snapshot with each service's and container's first-seen, state-since and last-running times."""
        return self.lifecycle.annotate(self.collector.snapshot())

    def lifecycle_view(self, nodes, projects):
        return {**self.lifecycle_rules, "candidates": sunset_candidates(nodes, projects, self.lifecycle_rules, self.clock())}

    def process_view(self, node_id):
        """GET /api/processes/<node>: the node's busiest processes from its latest reading."""
        if node_id not in {n["id"] for n in self.node_config}:
            raise APIError(404, "not_found", "No such node")
        with self.collector.lock:
            found = copy.deepcopy(self.collector.processes.get(node_id))
        if found is None:
            return {"node": node_id, "available": False, "items": [],
                    "hint": "This node does not report processes yet. Add LabMon's read_processes.py to its Glances config as [amp_processes] "
                            "(see docs/operations.md); SSH nodes report them after their readers are updated."}
        checked = parse_time(found["checkedAt"])
        return {"node": node_id, "available": True, **found, "stale": found["stale"] or checked is None or self.clock() - checked > STALE_SECONDS}

    def item_history(self, kind, node_id, name):
        """GET /api/history/<service|environment>/<node>/<name>: the record behind the detail panel."""
        if kind not in ("service", "environment"):
            raise APIError(404, "not_found", "Only services and environments have a history")
        node = next((n for n in self.collector.snapshot() if n["id"] == node_id), None)
        if node is None:
            raise APIError(404, "not_found", "No such node")
        current = next((x for x in node.get("services" if kind == "service" else "environments") or [] if x["name"] == name), None)
        record = self.lifecycle.history(kind, node_id, name)
        if current is None and not record["events"]:
            raise APIError(404, "not_found", f"{node_id} does not report {name}")
        ref = f"{node_id}/{name}"
        projects = [{"id": p["id"], "name": p["name"], "status": p["status"]} for p in self.store.projects()
                    if ref in (p.get("services") or []) or (kind == "environment" and p.get("node") == node_id and name.endswith(p["id"]))]
        prefix = f"node:{node_id}:service:{name}" if kind == "service" else None
        with self.store.connection() as db:
            rows = db.execute("SELECT severity, text, first_seen, fired_at, resolved_at FROM alerts WHERE key=? "
                              "ORDER BY COALESCE(resolved_at, fired_at, first_seen) DESC LIMIT 20", (prefix,)).fetchall() if prefix else []
        alerts = [{"severity": r[0], "text": r[1], "since": iso(r[2]) if r[2] else None, "firedAt": iso(r[3]) if r[3] else None,
                   "resolvedAt": iso(r[4]) if r[4] else None} for r in rows]
        return {**record, "current": current, "nodeName": node.get("name") or node_id, "nodeStatus": node.get("status"),
                "projects": projects, "alerts": alerts, "lifecycle": self.lifecycle_rules}

    def run_alerts(self):
        devices = self.tailnet.devices() if self.tailnet else []
        projects = {p["id"]: p["name"] for p in self.store.projects()}
        return self.alerts.step(self.collector.snapshot(), self.checks_view(), devices, self.clock(),
                                agents=self.agents.sessions(), projects=projects)

    def alerts_view(self):
        return {"enabled": self.alert_config.enabled, "targets": describe_targets(self.alert_config), **self.alerts.store.listing()}

    def add_mute(self, body, author=None):
        """POST /api/alerts/mutes: keep a node's (or a key pattern's) alert messages back for some hours."""
        if not isinstance(body, dict) or set(body) - {"node", "match", "hours", "note"}:
            raise APIError(400, "invalid_field", "Send node and/or match, hours and an optional note")
        try:
            return self.alerts.store.add_mute(body.get("node"), body.get("match"), body.get("hours"), body.get("note"),
                                              author=author, known_nodes=self.store.node_ids)
        except AlertConfigError as error:
            raise APIError(400, "invalid_field", str(error))

    def checks_view(self):
        return {url: {**result, "uptime": self.uptime.get(url, {})} for url, result in self.checks.results().items()}

    def catalog_view(self, full=True):
        """Catalog cards with their latest health check, and the proposals waiting for the owner."""
        checks = self.checks_view()
        services = [{**(entry if full else catalog_summary(entry)), "healthResult": checks.get(entry.get("health")) if entry.get("health") else None}
                    for entry in self.catalog.services()]
        proposals = self.catalog.proposals()
        if full:
            return {"services": services, "proposals": proposals}
        return {"services": services, "pending": len(proposals)}

    def reload_nodes(self):
        """Apply a changed registry (called by the collector before each poll)."""
        node_config = self.watcher.changed() if self.watcher else None
        if node_config is not None:
            self.apply_node_config(node_config)
        return node_config is not None

    def apply_node_config(self, node_config):
        self.node_config = tuple(node_config)
        ids = frozenset(node["id"] for node in self.node_config)
        self.store.node_ids, self.store.places = ids, ids | NON_NODE_PLACES
        if self.default_fetcher:  # the fetcher's allow-list follows the registry
            self.collector.fetcher = functools.partial(fetch_glances, node_config=self.node_config, passwords=self.collector_passwords)
        if hasattr(self.ssh_reader, "update"):
            self.ssh_reader.update(self.node_config)  # pin the new registry's host keys before the next poll
        self.collector.replace_nodes(self.node_config)
        self.checks.allowed_hosts = self._check_hosts()

    def overview(self):
        nodes = self.nodes_view()
        projects = self.store.projects()
        alerts = self.alerts.store.listing(limit=10)
        mark_asleep(nodes, alerts["firing"])
        return {
            "generatedAt": iso(self.clock()), "nodes": nodes,
            "links": [{"source": self.collector_source, "target": node["id"], "kind": "collector", "status": node["status"], "latencyMs": node["latencyMs"], "checkedAt": node["checkedAt"]} for node in nodes],
            "projects": projects, "tasks": self.store.tasks(), "activity": self.store.activity(),
            "lifecycle": self.lifecycle_view(nodes, projects),
            "sources": [{"node": node["id"], "url": node["source"]["url"], "status": node["status"], "checkedAt": node["checkedAt"], "lastSuccess": node["lastSuccess"], "servicesCheckedAt": node.get("servicesCheckedAt")} for node in nodes],
            "pollSeconds": self.poll_seconds, "staleAfterSeconds": STALE_SECONDS,
            "dashboard": self.dashboard.current(),
            "checks": self.checks_view(),
            "catalog": self.catalog_view(full=False),
            "hub": self.settings.summary() if self.settings else None,
            "alerts": alerts,
            "tailnet": self.tailnet.view(refresh=False) if self.tailnet else None,
            "agents": self.agents.summary(),
        }

    def dashboard_view(self, query):
        """The applied layout, or a proposal for preview. HTTP can propose a layout but never apply one."""
        ident = query.get("proposal", [""])[0]
        try:
            if not ident:
                return self.dashboard.current()
            proposal = self.dashboard.proposal(ident)
            return {**proposal, "preview": True, "version": proposal["baseVersion"]}
        except DashboardError as error:
            raise APIError(error.status, error.code, error.message)

    def propose_layout(self, body, author=None):
        """A layout proposal from the browser's layout editor. Applying it stays a step on the hub."""
        if not isinstance(body, dict) or set(body) - {"spec", "note", "baseVersion"}:
            raise APIError(400, "invalid_field", "Send spec, note and baseVersion")
        current = self.dashboard.current()["version"]
        if body.get("baseVersion") != current:
            raise APIError(409, "stale_proposal", f"The layout changed on the hub (now version {current}). Start over from the live layout.")
        try:
            result = self.dashboard.propose(body.get("spec"), note=body.get("note") or "", author=author or "browser",
                                            known_nodes=self.store.node_ids, known_items=[p["id"] for p in self.store.projects()],
                                            check_hosts=self._check_hosts())
        except SpecError as error:
            raise APIError(400, "invalid_spec", "The layout has problems", problems=error.problems)
        except DashboardError as error:
            raise APIError(error.status, error.code, error.message)
        return {**result, "preview": f"/index.html?proposal={result['id']}", "apply": f"labmon dashboard apply {result['id']}",
                "warnings": [{"path": w["path"], "message": w["message"]} for w in result["warnings"]]}

    def route(self, method, path, query, body=None, author=None):
        if method == "GET":
            if path == "/api/overview":
                return 200, self.overview()
            if path == "/api/projects":
                return 200, {"projects": self.store.projects()}
            if path == "/api/tasks":
                return 200, {"tasks": self.store.tasks()}
            if path == "/api/activity":
                return 200, {"activity": self.store.activity()}
            if path == "/api/agents":
                return 200, self.agents.summary(self.agents.window(query.get("window", [""])[0]))
            if path == "/api/dashboard":
                return 200, self.dashboard_view(query)
            if path == "/api/dashboard/catalog":
                return 200, {**describe_widgets(), "checkHosts": sorted(self._check_hosts())}
            if path == "/api/history":
                return 200, self.store.history(query.get("node", [""])[0], query.get("range", ["1h"])[0])
            if path == "/api/alerts":
                return 200, self.alerts_view()
            if path == "/api/catalog":
                return 200, self.catalog_view()
            if path == "/api/tailnet":
                if not self.tailnet:
                    raise APIError(404, "tailnet_unavailable", "The tailscale command was not found on the hub")
                return 200, self.tailnet.view(refresh=False)
        if method == "POST":
            if path == "/api/projects":
                return 201, {"project": self.store.create_project(body, author=author)}
            if path == "/api/tasks":
                return 201, {"task": self.store.create_task(body, author=author)}
            if path == "/api/notes":
                return 201, {"note": self.store.add_note(body, author=author)}
            if path == "/api/agents/seen":
                try:
                    return 200, self.agents.mark_seen(str((body or {}).get("id", "")))
                except AgentError as error:
                    raise APIError(404, "not_found", str(error))
            if path == "/api/dashboard/proposals":
                return 201, self.propose_layout(body, author=author)
            if path == "/api/settings/test-notification":
                return 200, self.settings_call("test_notification")
            if path == "/api/alerts/mutes":
                return 201, {"mute": self.add_mute(body, author=author)}
        if method == "DELETE":
            found = re.fullmatch(r"/api/alerts/mutes/([a-f0-9]{1,32})", path)
            if found:
                if not self.alerts.store.remove_mute(found[1], author=author):
                    raise APIError(404, "not_found", "No such mute; it may have ended already")
                return 200, {"ok": True}
        if method == "PATCH" and path == "/api/settings":
            return 200, self.settings_call("update", body, author=author)
        if method == "GET":
            found = re.fullmatch(r"/api/history/(service|environment)/([a-z][a-z0-9-]{0,62})/([^/]{1,200})", path)
            if found:
                return 200, self.item_history(found[1], found[2], unquote(found[3]))
            found = re.fullmatch(r"/api/agents/session/([^/]{1,300})", path)
            if found:
                try:
                    return 200, self.agents.history(unquote(found[1]))
                except AgentError as error:
                    raise APIError(404, "not_found", str(error))
            found = re.fullmatch(r"/api/processes/([a-z][a-z0-9-]{0,62})", path)
            if found:
                return 200, self.process_view(found[1])
        match = re.fullmatch(r"/api/(projects|tasks)/([a-zA-Z0-9_-]{1,80})", path)
        if match and method == "PATCH":
            kind = "project" if match[1] == "projects" else "task"
            return 200, {kind: self.store.update(kind, match[2], body, author=author)}
        if match and match[1] == "tasks" and method == "DELETE":
            try:
                revision = int(query.get("revision", [""])[0])
            except (ValueError, TypeError):
                raise APIError(400, "revision_required", "Task deletion requires its revision")
            self.store.delete_task(match[2], revision, author=author)
            return 200, {"ok": True}
        raise APIError(404, "not_found", "API route not found")
