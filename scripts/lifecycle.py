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
# Hourly up/total counts and the unchanged parts of the timeline are kept in memory and written this often (and
# when an hour ends), not every poll: a hub on an SD card would otherwise rewrite thousands of rows every poll.
# A normal stop writes them first (ClusterCollector.stop); a crash loses at most this much of the counts, which only
# shortens the sample behind an uptime percentage.
COUNT_WRITE_SECONDS = 600
UPSERT_OBSERVED = ("INSERT INTO observed VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(kind, node, name) DO UPDATE SET "
                   "state=excluded.state, state_since=excluded.state_since, last_running=excluded.last_running, "
                   "last_seen=excluded.last_seen")
ADD_OBSERVED_HOURLY = ("INSERT INTO observed_hourly VALUES (?,?,?,?,?,?) ON CONFLICT(kind, node, name, hour) DO UPDATE SET "
                       "running=running+excluded.running, total=total+excluded.total")


class HourCounter:
    """Up (or running) and total counts per key and hour, kept in memory and written in batches."""

    def __init__(self, write_seconds=COUNT_WRITE_SECONDS):
        self.write_seconds = write_seconds
        self.counts = {}  # (key, hour) -> [up, total], not yet written
        self.written_at = None
        self.lock = threading.Lock()

    def add(self, key, hour, up):
        with self.lock:
            entry = self.counts.setdefault((key, hour), [0, 0])
            entry[0] += int(up)
            entry[1] += 1

    def take(self, now, hour):
        """The counts to write now, as [(key, hour, up, total)]: all of them once an hour has ended or
        ``write_seconds`` have passed since the last write, otherwise none."""
        with self.lock:
            if self.written_at is None:
                self.written_at = now
            ended = any(h != hour for _, h in self.counts)
            if not self.counts or not (ended or not 0 <= now - self.written_at < self.write_seconds):
                return []
            rows, self.counts, self.written_at = self.counts, {}, now
        return [(key, h, up, total) for (key, h), (up, total) in rows.items()]

    def take_all(self):
        """Every count not yet written, whatever the time (when the hub stops)."""
        with self.lock:
            rows, self.counts = self.counts, {}
        return [(key, h, up, total) for (key, h), (up, total) in rows.items()]

    def put_back(self, rows):
        """Counts whose write failed, to be written with the next batch."""
        with self.lock:
            for key, hour, up, total in rows:
                entry = self.counts.setdefault((key, hour), [0, 0])
                entry[0] += up
                entry[1] += total

    def pending(self, key=None):
        """{hour: (up, total)} not yet written, for one key; or {(key, hour): (up, total)} for all."""
        with self.lock:
            if key is None:
                return {k: tuple(v) for k, v in self.counts.items()}
            return {h: tuple(v) for (k, h), v in self.counts.items() if k == key}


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
        self.hourly = HourCounter()  # observed_hourly counts not yet written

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
        changes, events, every = [], [], []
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
                self.hourly.add(key, hour, running)
                self.cache[key] = entry
                row = (kind, node, name, entry["state"], entry["first"], entry["since"], entry["running"], entry["seen"])
                every.append(row)
                if old is None or old["state"] != state:
                    changes.append(row)  # new things and state changes are written at once
        hourly = self.hourly.take(now, hour)
        if hourly:
            changes = every  # with the counts, the last-seen and last-running times of everything
        prune = hour != getattr(self, "_pruned_hour", None)  # once an hour is enough
        if not (changes or hourly or prune):
            return len(every)
        try:
            with self.tracker.connection(True) as db:
                db.executemany(UPSERT_OBSERVED, changes)
                db.executemany("INSERT INTO observed_events VALUES (?,?,?,?,?)", events)
                db.executemany(ADD_OBSERVED_HOURLY, [(*key, h, up, total) for key, h, up, total in hourly])
                if prune:
                    self._pruned_hour = hour
                    db.execute("DELETE FROM observed_hourly WHERE hour < ?", (hour - KEEP_HOURLY_DAYS * DAY,))
                    db.execute("DELETE FROM observed_events WHERE rowid IN (SELECT rowid FROM (SELECT rowid, ROW_NUMBER() OVER "
                               "(PARTITION BY kind, node, name ORDER BY at DESC) AS n FROM observed_events) WHERE n > ?)", (KEEP_EVENTS,))
        except Exception:
            self.hourly.put_back(hourly)
            raise
        return len(every)

    def flush(self):
        """Write what is kept in memory: the hourly counts and every last-seen and last-running time (when the hub stops)."""
        hourly = self.hourly.take_all()
        with self.lock:
            rows = [(*key, e["state"], e["first"], e["since"], e["running"], e["seen"]) for key, e in self.cache.items()]
        try:
            with self.tracker.connection(True) as db:
                db.executemany(UPSERT_OBSERVED, rows)
                db.executemany(ADD_OBSERVED_HOURLY, [(*key, h, up, total) for key, h, up, total in hourly])
        except Exception:
            self.hourly.put_back(hourly)
            raise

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
            stored = db.execute("SELECT hour, running, total FROM observed_hourly WHERE kind=? AND node=? AND name=? AND hour >= ?",
                                (kind, node, name, now - 30 * DAY)).fetchall()
        merged = {h: [r, t] for h, r, t in stored}
        for h, (r, t) in self.hourly.pending((kind, node, name)).items():  # counted since the last write
            if h >= now - 30 * DAY:
                entry = merged.setdefault(h, [0, 0])
                entry[0] += r
                entry[1] += t
        hours = [(h, r, t) for h, (r, t) in sorted(merged.items())]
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
