"""What each coding agent is doing right now, reported by its own hooks.

Claude Code and Codex run a small reporter (integrations/hooks/labmon_agent_state.py) at the
moments that matter: a session starts, the user sends a prompt, the agent uses a tool, asks for
permission or asks a question, finishes its turn, or ends. The hub keeps one row per session with
its current state, so a page left open on a monitor shows which agents need you.

States, as reported: idle (ready for a prompt), working, needs-you (a permission prompt or a
question), finished (its turn ended; you have not looked yet) and ended. Shown on top of that:
quiet (working, but nothing heard for a while) and seen (finished, and you marked it).

Only the state and one short line (the question, the permission asked for, or the first line of the
agent's last message) reach the hub; never the conversation. Standard library only.
"""
from __future__ import annotations

import datetime as dt
import re

EVENTS = {
    "session_start": "idle",
    "prompt": "working",
    "tool": "working",
    "permission": "needs-you",
    "question": "needs-you",
    "stop": "finished",
    "session_end": "ended",
}
TOOLS = ("claude", "codex", "other")
QUIET_SECONDS = 20 * 60         # working with no event for this long: probably stuck or thinking hard
ENDED_SHOWN_SECONDS = 2 * 3600  # ended sessions stay listed this long
SILENT_DROP_SECONDS = 24 * 3600 # a session not heard from in a day is gone (closed without an end hook)
KEEP_SECONDS = 3 * 86400        # rows are deleted after this
MAX_SESSIONS = 200
SAFE_ID = re.compile(r"^[A-Za-z0-9._:@-]{1,128}$")
SAFE_HOST = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


class AgentError(ValueError):
    pass


def _iso(value):
    return dt.datetime.fromtimestamp(value, dt.timezone.utc).isoformat(timespec="seconds")


def _line(value, limit):
    """One line of plain text, at most ``limit`` characters."""
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


class AgentStore:
    """Agent sessions in the tracker's SQLite file."""

    def __init__(self, tracker, clock=None):
        self.tracker = tracker
        self.clock = clock or tracker.clock
        with tracker.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS agent_sessions (
                    id TEXT PRIMARY KEY, tool TEXT NOT NULL, host TEXT NOT NULL, session TEXT NOT NULL,
                    cwd TEXT, project_id TEXT, state TEXT NOT NULL, detail TEXT, state_since REAL NOT NULL,
                    updated_at REAL NOT NULL, started_at REAL NOT NULL, author TEXT, seen INTEGER NOT NULL DEFAULT 0);
                CREATE INDEX IF NOT EXISTS agent_sessions_updated_idx ON agent_sessions(updated_at);
            """)

    def report(self, event, *, tool, host, session, cwd="", project_id=None, detail="", author=None):
        """Record one hook event. Returns the session as shown."""
        if event not in EVENTS:
            raise AgentError(f"event must be one of {', '.join(EVENTS)}")
        if tool not in TOOLS:
            raise AgentError(f"tool must be one of {', '.join(TOOLS)}")
        if not isinstance(session, str) or not SAFE_ID.fullmatch(session):
            raise AgentError("session must be the agent's session id (letters, digits, . _ : @ -; at most 128)")
        if not isinstance(host, str) or not SAFE_HOST.fullmatch(host):
            raise AgentError("host must be the machine's short name")
        now = self.clock()
        ident = f"{host}:{tool}:{session}"
        state = EVENTS[event]
        detail = _line(detail, 200) if state in ("needs-you", "finished") else ""
        with self.tracker.connection(True) as db:
            row = db.execute("SELECT state, detail, state_since, started_at, cwd, project_id FROM agent_sessions WHERE id=?", (ident,)).fetchone()
            if row is None:
                count = db.execute("SELECT COUNT(*) FROM agent_sessions").fetchone()[0]
                if count >= MAX_SESSIONS:
                    db.execute("DELETE FROM agent_sessions WHERE id IN (SELECT id FROM agent_sessions ORDER BY updated_at LIMIT ?)",
                               (count - MAX_SESSIONS + 1,))
                db.execute("INSERT INTO agent_sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,0)",
                           (ident, tool, host, session, _line(cwd, 500) or None, project_id, state, detail or None, now, now, now,
                            _line(author, 120) or None))
            else:
                old_state, old_detail = row[0], row[1]
                if event == "tool" and old_state == "working":
                    db.execute("UPDATE agent_sessions SET updated_at=? WHERE id=?", (now, ident))
                else:
                    changed = state != old_state or (detail or None) != old_detail
                    db.execute("UPDATE agent_sessions SET state=?, detail=?, state_since=?, updated_at=?, cwd=COALESCE(?, cwd), "
                               "project_id=COALESCE(?, project_id), seen=CASE WHEN ? THEN 0 ELSE seen END WHERE id=?",
                               (state, detail or None, now if changed else row[2], now, _line(cwd, 500) or None, project_id, changed, ident))
            db.execute("DELETE FROM agent_sessions WHERE updated_at < ?", (now - KEEP_SECONDS,))
        return next((s for s in self.sessions(include_ended=True) if s["id"] == ident), None)

    def mark_seen(self, ident):
        """The owner looked at a finished session: it stays listed, as seen, until the agent does something new."""
        with self.tracker.connection(True) as db:
            if db.execute("UPDATE agent_sessions SET seen=1 WHERE id=?", (ident,)).rowcount == 0:
                raise AgentError("no such agent session")
        return {"id": ident, "seen": True}

    def sessions(self, include_ended=False):
        """Every session worth showing, most urgent first."""
        now = self.clock()
        with self.tracker.connection() as db:
            rows = db.execute("SELECT id, tool, host, session, cwd, project_id, state, detail, state_since, updated_at, started_at, author, seen "
                              "FROM agent_sessions ORDER BY updated_at DESC").fetchall()
        out = []
        for row in rows:
            state, updated = row[6], row[9]
            if now - updated > SILENT_DROP_SECONDS and state != "ended":
                state = "gone"
            if state in ("ended", "gone") and not include_ended and now - updated > ENDED_SHOWN_SECONDS:
                continue
            shown = state
            if state == "working" and now - updated > QUIET_SECONDS:
                shown = "quiet"
            elif state == "finished" and row[12]:
                shown = "seen"
            out.append({
                "id": row[0], "tool": row[1], "host": row[2], "session": row[3], "cwd": row[4], "projectId": row[5],
                "state": shown, "reported": state, "detail": row[7], "since": _iso(row[8]), "sinceSeconds": round(now - row[8]),
                "updatedAt": _iso(updated), "startedAt": _iso(row[10]), "author": row[11],
            })
        order = {"needs-you": 0, "finished": 1, "quiet": 2, "working": 3, "seen": 4, "idle": 5, "ended": 6, "gone": 7}
        out.sort(key=lambda s: (order.get(s["state"], 9), -s["sinceSeconds"] if s["state"] in ("needs-you", "finished") else s["sinceSeconds"]))
        return out

    def summary(self):
        sessions = self.sessions()
        counts = {}
        for s in sessions:
            counts[s["state"]] = counts.get(s["state"], 0) + 1
        return {"sessions": sessions, "counts": counts, "needsYou": counts.get("needs-you", 0), "finished": counts.get("finished", 0)}
