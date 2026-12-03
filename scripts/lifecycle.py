"""How long things have been as they are: the timeline behind "is this still used?".

After every poll the hub records, for each service and each container or VM
it can see, when it first saw it, when its state last changed and when it
was last running. Projects get their last activity from the tracker (task,
note and record changes). With the config's ``lifecycle`` thresholds this
marks things that have gone quiet and those worth archiving (sunsetting).

Only what the hub observes is known: the first time LabMon saw something is
a lower bound, so ``stateSinceExact`` says whether a "since" time is a real
change or just when tracking began. Nothing here changes a node.
"""
from __future__ import annotations

import datetime as dt
import re
import threading

DEFAULT_QUIET_DAYS = 30
DEFAULT_SUNSET_DAYS = 90
RUNNING_SERVICE_STATES = {"active", "running", "online", "activating", "reloading"}
DAY = 86400


def _iso(timestamp):
    return dt.datetime.fromtimestamp(timestamp, dt.timezone.utc).isoformat(timespec="seconds") if timestamp else None


def service_state(service):
    """A coarse state that ignores harmless sub-state flapping (a timer between runs stays "active")."""
    return (service.get("state") or "unknown").lower()


def is_running(kind, state):
    if kind == "service":
        return state in RUNNING_SERVICE_STATES
    return bool(re.search(r"running", state or "", re.I))


class Lifecycle:
    """Shares the tracker's SQLite file. ``record`` runs after each poll; ``annotate`` adds the times to a snapshot."""

    def __init__(self, tracker_store, clock=None):
        self.tracker = tracker_store
        self.clock = clock or tracker_store.clock
        self.lock = threading.Lock()
        with tracker_store.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS observed (
                    kind TEXT NOT NULL, node TEXT NOT NULL, name TEXT NOT NULL, state TEXT NOT NULL,
                    first_seen REAL NOT NULL, state_since REAL NOT NULL, last_running REAL, last_seen REAL NOT NULL,
                    PRIMARY KEY(kind, node, name));
            """)
            rows = db.execute("SELECT kind, node, name, state, first_seen, state_since, last_running, last_seen FROM observed").fetchall()
        self.cache = {(r[0], r[1], r[2]): {"state": r[3], "first": r[4], "since": r[5], "running": r[6], "seen": r[7]} for r in rows}

    def record(self, nodes, now=None):
        """Update the timeline from one poll's snapshot. Stale or unreachable readings change nothing."""
        now = self.clock() if now is None else now
        seen = []
        for node in nodes:
            if node.get("status") != "online":
                continue
            if not node.get("servicesStale"):
                for service in node.get("services") or []:
                    if not service.get("stale") and service.get("subState") != "readiness":
                        seen.append(("service", node["id"], service["name"], service_state(service)))
            if not node.get("environmentsStale"):
                for env in node.get("environments") or []:
                    if not env.get("stale"):
                        seen.append(("environment", node["id"], env["name"], (env.get("state") or "unknown").lower()))
        if not seen:
            return 0
        changes = []
        with self.lock:
            for kind, node, name, state in seen:
                key = (kind, node, name)
                old = self.cache.get(key)
                running = is_running(kind, state)
                if old is None:
                    entry = {"state": state, "first": now, "since": now, "running": now if running else None, "seen": now}
                else:
                    entry = {**old, "seen": now}
                    if old["state"] != state:
                        entry.update(state=state, since=now)
                    if running:
                        entry["running"] = now
                self.cache[key] = entry
                changes.append((kind, node, name, entry["state"], entry["first"], entry["since"], entry["running"], entry["seen"]))
        with self.tracker.connection(True) as db:
            db.executemany("INSERT INTO observed VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(kind, node, name) DO UPDATE SET "
                           "state=excluded.state, state_since=excluded.state_since, last_running=excluded.last_running, "
                           "last_seen=excluded.last_seen", changes)
        return len(changes)

    def times(self, kind, node, name):
        entry = self.cache.get((kind, node, name))
        if not entry:
            return {}
        return {"firstSeen": _iso(entry["first"]), "stateSince": _iso(entry["since"]), "stateSinceExact": entry["since"] > entry["first"],
                "lastRunningAt": _iso(entry["running"]), "lastSeen": _iso(entry["seen"])}

    def annotate(self, nodes):
        """Add the times to each service and environment of a snapshot (in place) and return it."""
        with self.lock:
            for node in nodes:
                for service in node.get("services") or []:
                    service.update(self.times("service", node["id"], service["name"]))
                for env in node.get("environments") or []:
                    env.update(self.times("environment", node["id"], env["name"]))
        return nodes


def project_activity(projects, tasks, activity_times):
    """Each project's last activity: its own changes, its tasks, and its notes and feed entries."""
    latest = {}
    for project in projects:
        latest[project["id"]] = project.get("updatedAt") or project.get("createdAt")
    for task in tasks:
        stamp = task.get("updatedAt") or task.get("createdAt")
        if task.get("projectId") in latest and stamp and stamp > (latest[task["projectId"]] or ""):
            latest[task["projectId"]] = stamp
    for project_id, stamp in activity_times.items():
        if project_id in latest and stamp and stamp > (latest[project_id] or ""):
            latest[project_id] = stamp
    return latest


def age_days(stamp, now):
    try:
        return (now - dt.datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).timestamp()) / DAY
    except (TypeError, ValueError):
        return None


def sunset_candidates(nodes, projects, rules, now):
    """Things quiet for at least the sunset threshold: projects with no activity, containers and services not running."""
    sunset = rules.get("sunset_days") or DEFAULT_SUNSET_DAYS
    found = []
    for project in projects:
        if project.get("status") in ("archived", "done"):
            continue
        days = age_days(project.get("lastActivityAt"), now)
        if days is not None and days >= sunset:
            found.append({"kind": "project", "id": project["id"], "name": project["name"], "node": project.get("node"),
                          "days": int(days), "reason": f"no activity for {int(days)} days"})
    for node in nodes:
        for kind, items in (("environment", node.get("environments") or []), ("service", node.get("services") or [])):
            for item in items:
                if is_running(kind, item.get("state")) or item.get("stale"):
                    continue
                last = item.get("lastRunningAt")
                days = age_days(last, now) if last else age_days(item.get("firstSeen"), now)
                if days is not None and days >= sunset:
                    reason = f"not running for {int(days)} days" if last else f"never seen running in {int(days)} days"
                    found.append({"kind": kind, "id": f"{node['id']}/{item['name']}", "name": item["name"], "node": node["id"],
                                  "days": int(days), "reason": reason})
    return sorted(found, key=lambda c: -c["days"])
