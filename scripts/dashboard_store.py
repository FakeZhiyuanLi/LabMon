"""Versioned dashboard specs: proposals, apply, history and rollback.

Every change is a proposal first. A proposal is validated, stored with the
version it was based on, and can be previewed in the browser before anyone
applies it. Applying a proposal whose base is no longer current is refused,
so an agent can never silently overwrite a newer layout. History is
append-only: rollback and reset add a new version instead of deleting one.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import secrets

try:
    from dashboard_spec import SpecError, default_spec, validate
except ImportError:  # pragma: no cover - imported as scripts.dashboard_store
    from scripts.dashboard_spec import SpecError, default_spec, validate

PROPOSAL_ID = re.compile(r"^[a-f0-9]{8}$")
MAX_NOTE = 200
MAX_AUTHOR = 80
HISTORY_LIMIT = 100
MAX_OPEN_PROPOSALS = 50
CLOSED_PROPOSAL_DAYS = 30  # applied or discarded proposals are forgotten after this


class DashboardError(Exception):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def _label(value, limit, field):
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > limit or any(ord(c) < 32 for c in value):
        raise DashboardError("invalid_field", f"{field} must be one line of at most {limit} characters")
    return value.strip()


class DashboardStore:
    """Shares the tracker's SQLite file and per-transaction connections."""

    def __init__(self, tracker_store):
        self.tracker = tracker_store
        with tracker_store.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS dashboard_versions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL, author TEXT NOT NULL,
                    note TEXT NOT NULL, source TEXT NOT NULL, document TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS dashboard_proposals (
                    id TEXT PRIMARY KEY, created_at TEXT NOT NULL, author TEXT NOT NULL, note TEXT NOT NULL,
                    base_version INTEGER NOT NULL, status TEXT NOT NULL, applied_version INTEGER, document TEXT NOT NULL);
            """)

    def _now(self):
        return dt.datetime.fromtimestamp(self.tracker.clock(), dt.timezone.utc).isoformat(timespec="milliseconds")

    @staticmethod
    def _current_row(db):
        return db.execute("SELECT id, created_at, author, note, source, document FROM dashboard_versions ORDER BY id DESC LIMIT 1").fetchone()

    def current(self):
        with self.tracker.connection() as db:
            row = self._current_row(db)
        if row is None:
            return {"version": 0, "isDefault": True, "createdAt": None, "author": "", "note": "Built-in default", "spec": default_spec()}
        return {"version": row[0], "isDefault": False, "createdAt": row[1], "author": row[2], "note": row[3], "spec": json.loads(row[5])}

    def version(self, number):
        if number == 0:
            return {"version": 0, "spec": default_spec(), "note": "Built-in default"}
        with self.tracker.connection() as db:
            row = db.execute("SELECT id, created_at, author, note, document FROM dashboard_versions WHERE id=?", (number,)).fetchone()
        if row is None:
            raise DashboardError("not_found", f"There is no dashboard version {number}", 404)
        return {"version": row[0], "createdAt": row[1], "author": row[2], "note": row[3], "spec": json.loads(row[4])}

    def history(self, limit=HISTORY_LIMIT):
        with self.tracker.connection() as db:
            rows = db.execute("SELECT id, created_at, author, note, source FROM dashboard_versions ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [{"version": r[0], "createdAt": r[1], "author": r[2], "note": r[3], "source": r[4]} for r in rows]

    def propose(self, spec, *, note="", author="", known_nodes=None, known_items=None, check_hosts=None):
        """Validate and store a proposal; raises SpecError with every problem."""
        note, author = _label(note, MAX_NOTE, "note"), _label(author, MAX_AUTHOR, "author")
        warnings = validate(spec, known_nodes, known_items, check_hosts)
        ident = secrets.token_hex(4)
        with self.tracker.connection(True) as db:
            cutoff = dt.datetime.fromtimestamp(self.tracker.clock() - CLOSED_PROPOSAL_DAYS * 86400, dt.timezone.utc).isoformat(timespec="milliseconds")
            db.execute("DELETE FROM dashboard_proposals WHERE status != 'open' AND created_at < ?", (cutoff,))
            if db.execute("SELECT COUNT(*) FROM dashboard_proposals WHERE status='open'").fetchone()[0] >= MAX_OPEN_PROPOSALS:
                raise DashboardError("too_many_proposals", f"There are already {MAX_OPEN_PROPOSALS} open proposals. "
                                     "Apply or discard some (labmon dashboard discard ID) before proposing again.", 429)
            row = self._current_row(db)
            base = row[0] if row else 0
            db.execute("INSERT INTO dashboard_proposals VALUES (?,?,?,?,?,?,?,?)",
                       (ident, self._now(), author or "unknown", note, base, "open", None, json.dumps(spec)))
        return {"id": ident, "baseVersion": base, "warnings": warnings}

    def proposal(self, ident):
        if not isinstance(ident, str) or not PROPOSAL_ID.fullmatch(ident):
            raise DashboardError("not_found", "Proposal ids are 8 hex characters", 404)
        with self.tracker.connection() as db:
            row = db.execute("SELECT id, created_at, author, note, base_version, status, applied_version, document FROM dashboard_proposals WHERE id=?", (ident,)).fetchone()
        if row is None:
            raise DashboardError("not_found", f"There is no proposal {ident}", 404)
        return {"id": row[0], "createdAt": row[1], "author": row[2], "note": row[3], "baseVersion": row[4],
                "status": row[5], "appliedVersion": row[6], "spec": json.loads(row[7])}

    def _commit(self, db, spec, *, author, note, source):
        cur = db.execute("INSERT INTO dashboard_versions(created_at, author, note, source, document) VALUES (?,?,?,?,?)",
                         (self._now(), author, note, source, json.dumps(spec)))
        self.tracker._activity(db, None, "dashboard", f"Dashboard v{cur.lastrowid}: {note or source}")
        return cur.lastrowid

    def apply(self, ident):
        proposal = self.proposal(ident)
        if proposal["status"] != "open":
            raise DashboardError("not_open", f"Proposal {ident} is already {proposal['status']}", 409)
        validate(proposal["spec"])  # the catalog may have changed since it was proposed
        with self.tracker.connection(True) as db:
            row = self._current_row(db)
            current = row[0] if row else 0
            if current != proposal["baseVersion"]:
                raise DashboardError("stale_proposal", f"Proposal {ident} was based on version {proposal['baseVersion']}, "
                                     f"but the dashboard is now at version {current}. Propose again from the current spec.", 409)
            version = self._commit(db, proposal["spec"], author=proposal["author"], note=proposal["note"], source=f"proposal {ident}")
            db.execute("UPDATE dashboard_proposals SET status='applied', applied_version=? WHERE id=?", (version, ident))
        return {"version": version, "proposal": ident}

    def discard(self, ident):
        proposal = self.proposal(ident)
        if proposal["status"] != "open":
            raise DashboardError("not_open", f"Proposal {ident} is already {proposal['status']}", 409)
        with self.tracker.connection(True) as db:
            db.execute("UPDATE dashboard_proposals SET status='discarded' WHERE id=?", (ident,))
        return {"proposal": ident, "status": "discarded"}

    def rollback(self, number, *, author=""):
        target = self.version(number)
        try:
            validate(target["spec"])
        except SpecError as error:
            raise DashboardError("invalid_version", f"Version {number} no longer validates: {error}") from error
        with self.tracker.connection(True) as db:
            note = "Reset to the built-in default" if number == 0 else f"Rollback to version {number}"
            version = self._commit(db, target["spec"], author=_label(author, MAX_AUTHOR, "author") or "unknown", note=note, source=f"rollback {number}")
        return {"version": version, "restored": number}
