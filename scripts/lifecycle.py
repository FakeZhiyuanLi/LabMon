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
HOUR = 3600
KEEP_EVENTS = 200  # state changes kept per service or container
KEEP_HOURLY_DAYS = 90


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
                CREATE TABLE IF NOT EXISTS observed_events (
                    kind TEXT NOT NULL, node TEXT NOT NULL, name TEXT NOT NULL, state TEXT NOT NULL, at REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS observed_events_item ON observed_events(kind, node, name, at);
                CREATE TABLE IF NOT EXISTS observed_hourly (
                    kind TEXT NOT NULL, node TEXT NOT NULL, name TEXT NOT NULL, hour REAL NOT NULL, running INTEGER NOT NULL,
                    total INTEGER NOT NULL, PRIMARY KEY(kind, node, name, hour));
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
        changes, events, hourly = [], [], []
        hour = now - now % HOUR
        with self.lock:
            for kind, node, name, state in seen:
                key = (kind, node, name)
                old = self.cache.get(key)
                running = is_running(kind, state)
                if old is None:
                    entry = {"state": state, "first": now, "since": now, "running": now if running else None, "seen": now}
                    events.append((kind, node, name, state, now))
                else:
                    entry = {**old, "seen": now}
                    if old["state"] != state:
                        entry.update(state=state, since=now)
                        events.append((kind, node, name, state, now))
                    if running:
                        entry["running"] = now
                hourly.append((kind, node, name, hour, 1 if running else 0))
                self.cache[key] = entry
                changes.append((kind, node, name, entry["state"], entry["first"], entry["since"], entry["running"], entry["seen"]))
        with self.tracker.connection(True) as db:
            db.executemany("INSERT INTO observed VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(kind, node, name) DO UPDATE SET "
                           "state=excluded.state, state_since=excluded.state_since, last_running=excluded.last_running, "
                           "last_seen=excluded.last_seen", changes)
            db.executemany("INSERT INTO observed_events VALUES (?,?,?,?,?)", events)
            db.executemany("INSERT INTO observed_hourly VALUES (?,?,?,?,?,1) ON CONFLICT(kind, node, name, hour) DO UPDATE SET "
                           "running=running+excluded.running, total=total+1", hourly)
            if hour != getattr(self, "_pruned_hour", None):  # once an hour is enough
                self._pruned_hour = hour
                db.execute("DELETE FROM observed_hourly WHERE hour < ?", (hour - KEEP_HOURLY_DAYS * DAY,))
                db.execute("DELETE FROM observed_events WHERE rowid IN (SELECT rowid FROM (SELECT rowid, ROW_NUMBER() OVER "
                           "(PARTITION BY kind, node, name ORDER BY at DESC) AS n FROM observed_events) WHERE n > ?)", (KEEP_EVENTS,))
        return len(changes)

    def times(self, kind, node, name):
        entry = self.cache.get((kind, node, name))
        if not entry:
            return {}
        return {"firstSeen": _iso(entry["first"]), "stateSince": _iso(entry["since"]), "stateSinceExact": entry["since"] > entry["first"],
                "lastRunningAt": _iso(entry["running"]), "lastSeen": _iso(entry["seen"])}

    def history(self, kind, node, name, now=None):
        """One service's or container's record: its times, state changes, uptime and the last 7 days hour by hour."""
        now = self.clock() if now is None else now
        with self.tracker.connection() as db:
            events = db.execute("SELECT state, at FROM observed_events WHERE kind=? AND node=? AND name=? ORDER BY at DESC LIMIT 100",
                                (kind, node, name)).fetchall()
            hours = db.execute("SELECT hour, running, total FROM observed_hourly WHERE kind=? AND node=? AND name=? AND hour >= ? ORDER BY hour",
                               (kind, node, name, now - 30 * DAY)).fetchall()
        uptime = {}
        for label, seconds in (("24h", DAY), ("7d", 7 * DAY), ("30d", 30 * DAY)):
            window = [(r, t) for h, r, t in hours if h >= now - seconds]
            total = sum(t for _, t in window)
            uptime[label] = round(sum(r for r, _ in window) * 100 / total, 1) if total else None
        return {"kind": kind, "node": node, "name": name, **self.times(kind, node, name),
                "events": [{"state": state, "at": _iso(at), "running": is_running(kind, state)} for state, at in events],
                "uptime": uptime,
                "hours": [{"at": _iso(h), "ratio": round(r / t, 3) if t else None} for h, r, t in hours if h >= now - 7 * DAY]}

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
