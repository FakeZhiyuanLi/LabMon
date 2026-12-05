"""What each coding agent is doing right now, reported by its own hooks.

Claude Code and Codex run a small reporter (integrations/hooks/labmon_agent_state.py) at the
moments that matter: a session starts, the user sends a prompt, the agent uses a tool, asks for
permission or asks a question, finishes its turn, or ends. The hub keeps one row per session with
its current state, a few numbers, and the history of its state changes, so a page left open on a
monitor shows which agents need you and what each has been doing.

States, as reported: idle (ready for a prompt), working, needs-you (a permission prompt or a
question), finished (its turn ended) and ended. Shown on top of that: quiet (working, but nothing
heard for a while), seen (finished, and marked seen) and gone (not heard from for a day).

Only the state, one short line (the question, the permission asked for, or the first line of the
agent's last message) and a few numbers reach the hub (model, branch, changed files, context size,
tokens, tool calls); never the conversation. Standard library only.
"""
from __future__ import annotations

import datetime as dt
import json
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
MAX_EVENTS = 400                # state changes kept per session
TIMELINE_SECONDS = 3600         # the activity strip covers the last hour
SAFE_ID = re.compile(r"^[A-Za-z0-9._:@-]{1,128}$")
SAFE_HOST = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
# Numbers and short labels a reporter may send; anything else is dropped.
STAT_TEXT = {"model": 64, "effort": 16, "branch": 120, "lastTool": 64}
STAT_NUMBERS = {"tools": 10**7, "changedFiles": 10**6, "contextTokens": 10**8, "contextWindow": 10**8, "tokensUsed": 10**11}


class AgentError(ValueError):
    pass


def _iso(value):
    return dt.datetime.fromtimestamp(value, dt.timezone.utc).isoformat(timespec="seconds")


def _line(value, limit):
    """One line of plain text, at most ``limit`` characters."""
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def checked_stats(value):
    if not value:
        return {}
    if not isinstance(value, dict):
        raise AgentError("stats must be an object")
    out = {}
    for key, raw in value.items():
        if key in STAT_TEXT and isinstance(raw, str) and raw.strip():
            out[key] = _line(raw, STAT_TEXT[key])
        elif key in STAT_NUMBERS and isinstance(raw, (int, float)) and not isinstance(raw, bool) and 0 <= raw <= STAT_NUMBERS[key]:
            out[key] = int(raw)
    return out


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
                CREATE TABLE IF NOT EXISTS agent_events (session_id TEXT NOT NULL, state TEXT NOT NULL, at REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS agent_events_session_idx ON agent_events(session_id, at);
            """)
            have = {row[1] for row in db.execute("PRAGMA table_info(agent_sessions)")}
            for column, kind in (("stats", "TEXT"), ("turns", "INTEGER NOT NULL DEFAULT 0"), ("turn_started", "REAL"), ("last_turn_seconds", "REAL")):
                if column not in have:
                    db.execute(f"ALTER TABLE agent_sessions ADD COLUMN {column} {kind}")

    def report(self, event, *, tool, host, session, cwd="", project_id=None, detail="", author=None, stats=None):
        """Record one hook event. Returns the session as shown."""
        if event not in EVENTS:
            raise AgentError(f"event must be one of {', '.join(EVENTS)}")
        if tool not in TOOLS:
            raise AgentError(f"tool must be one of {', '.join(TOOLS)}")
        if not isinstance(session, str) or not SAFE_ID.fullmatch(session):
            raise AgentError("session must be the agent's session id (letters, digits, . _ : @ -; at most 128)")
        if not isinstance(host, str) or not SAFE_HOST.fullmatch(host):
            raise AgentError("host must be the machine's short name")
        stats = checked_stats(stats)
        now = self.clock()
        ident = f"{host}:{tool}:{session}"
        state = EVENTS[event]
        detail = _line(detail, 200) if state in ("needs-you", "finished") else ""
        with self.tracker.connection(True) as db:
            row = db.execute("SELECT state, detail, state_since, stats, turns, turn_started FROM agent_sessions WHERE id=?", (ident,)).fetchone()
            if row is None:
                count = db.execute("SELECT COUNT(*) FROM agent_sessions").fetchone()[0]
                if count >= MAX_SESSIONS:
                    db.execute("DELETE FROM agent_sessions WHERE id IN (SELECT id FROM agent_sessions ORDER BY updated_at LIMIT ?)",
                               (count - MAX_SESSIONS + 1,))
                turns = 1 if event == "prompt" else 0
                db.execute("INSERT INTO agent_sessions (id, tool, host, session, cwd, project_id, state, detail, state_since, updated_at, "
                           "started_at, author, seen, stats, turns, turn_started) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,0,?,?,?)",
                           (ident, tool, host, session, _line(cwd, 500) or None, project_id, state, detail or None, now, now, now,
                            _line(author, 120) or None, json.dumps(stats) if stats else None, turns, now if event == "prompt" else None))
                db.execute("INSERT INTO agent_events VALUES (?,?,?)", (ident, state, now))
            else:
                old_state, old_detail, since, old_stats, turns, turn_started = row
                merged = {**(json.loads(old_stats) if old_stats else {}), **stats}
                changed = state != old_state or (detail or None) != old_detail
                if event == "tool" and old_state == "working":
                    changed = False
                if changed:
                    db.execute("INSERT INTO agent_events VALUES (?,?,?)", (ident, state, now))
                last_turn = None
                if event == "prompt":
                    turns, turn_started = turns + 1, now
                elif event == "stop" and turn_started:
                    last_turn = now - turn_started
                db.execute("UPDATE agent_sessions SET state=?, detail=?, state_since=?, updated_at=?, cwd=COALESCE(?, cwd), "
                           "project_id=COALESCE(?, project_id), seen=CASE WHEN ? THEN 0 ELSE seen END, stats=?, turns=?, turn_started=?, "
                           "last_turn_seconds=COALESCE(?, last_turn_seconds) WHERE id=?",
                           (state if changed or event != "tool" else old_state, (detail or None) if changed else old_detail,
                            now if changed else since, now, _line(cwd, 500) or None, project_id, changed,
                            json.dumps(merged) if merged else None, turns, turn_started, last_turn, ident))
            db.execute("DELETE FROM agent_events WHERE session_id=? AND rowid NOT IN "
                       "(SELECT rowid FROM agent_events WHERE session_id=? ORDER BY at DESC LIMIT ?)", (ident, ident, MAX_EVENTS))
            db.execute("DELETE FROM agent_sessions WHERE updated_at < ?", (now - KEEP_SECONDS,))
            db.execute("DELETE FROM agent_events WHERE at < ?", (now - KEEP_SECONDS,))
        return next((s for s in self.sessions(include_ended=True) if s["id"] == ident), None)

    def mark_seen(self, ident):
        """A finished session marked seen: it stays listed, as seen, until the agent does something new."""
        with self.tracker.connection(True) as db:
            if db.execute("UPDATE agent_sessions SET seen=1 WHERE id=?", (ident,)).rowcount == 0:
                raise AgentError("no such agent session")
        return {"id": ident, "seen": True}

    def _timelines(self, db, ids, now):
        """For each session, its states over the last hour as [state, seconds ago it began, seconds ago it ended]."""
        start = now - TIMELINE_SECONDS
        out = {}
        for ident in ids:
            before = db.execute("SELECT state FROM agent_events WHERE session_id=? AND at < ? ORDER BY at DESC LIMIT 1", (ident, start)).fetchone()
            events = db.execute("SELECT state, at FROM agent_events WHERE session_id=? AND at >= ? ORDER BY at", (ident, start)).fetchall()
            marks = ([(before[0], start)] if before else []) + list(events)
            segments = []
            for index, (state, at) in enumerate(marks):
                last = index + 1 == len(marks)
                end = now if last else marks[index + 1][1]
                if end > at or last:  # the current state shows even if it began a moment ago
                    segments.append([state, round(now - at), round(now - end)])
            out[ident] = segments
        return out

    def sessions(self, include_ended=False):
        """Every session worth showing, most urgent first."""
        now = self.clock()
        with self.tracker.connection() as db:
            rows = db.execute("SELECT id, tool, host, session, cwd, project_id, state, detail, state_since, updated_at, started_at, author, seen, "
                              "stats, turns, turn_started, last_turn_seconds FROM agent_sessions ORDER BY updated_at DESC").fetchall()
            keep = []
            for row in rows:
                state = "gone" if now - row[9] > SILENT_DROP_SECONDS and row[6] != "ended" else row[6]
                if state in ("ended", "gone") and not include_ended and now - row[9] > ENDED_SHOWN_SECONDS:
                    continue
                keep.append((row, state))
            timelines = self._timelines(db, [row[0] for row, _ in keep], now)
        out = []
        for row, state in keep:
            updated = row[9]
            shown = state
            if state == "working" and now - updated > QUIET_SECONDS:
                shown = "quiet"
            elif state == "finished" and row[12]:
                shown = "seen"
            in_turn = row[15] and state in ("working", "needs-you")
            out.append({
                "id": row[0], "tool": row[1], "host": row[2], "session": row[3], "cwd": row[4], "projectId": row[5],
                "state": shown, "reported": state, "detail": row[7], "since": _iso(row[8]), "sinceSeconds": round(now - row[8]),
                "updatedAt": _iso(updated), "lastEventSeconds": round(now - updated), "startedAt": _iso(row[10]),
                "ageSeconds": round(now - row[10]), "author": row[11], "stats": json.loads(row[13]) if row[13] else {},
                "turns": row[14] or 0, "turnSeconds": round(now - row[15]) if in_turn else None,
                "lastTurnSeconds": round(row[16]) if row[16] is not None else None, "timeline": timelines.get(row[0], []),
            })
        order = {"needs-you": 0, "finished": 1, "quiet": 2, "working": 3, "seen": 4, "idle": 5, "ended": 6, "gone": 7}
        out.sort(key=lambda s: (order.get(s["state"], 9), -s["sinceSeconds"] if s["state"] in ("needs-you", "finished") else s["sinceSeconds"]))
        return out

    def summary(self):
        sessions = self.sessions()
        counts = {}
        for s in sessions:
            counts[s["state"]] = counts.get(s["state"], 0) + 1
        working = [s for s in sessions if s["state"] in ("working", "quiet")]
        waiting = [s for s in sessions if s["state"] == "needs-you"]
        return {
            "sessions": sessions, "counts": counts, "needsYou": counts.get("needs-you", 0), "finished": counts.get("finished", 0),
            "machines": len({s["host"] for s in sessions if s["state"] not in ("ended", "gone")}),
            "workingMachines": len({s["host"] for s in working}),
            "longestWaitSeconds": max((s["sinceSeconds"] for s in waiting), default=None),
            "turns": sum(s["turns"] for s in sessions), "toolCalls": sum(int(s["stats"].get("tools") or 0) for s in sessions),
            "timelineSeconds": TIMELINE_SECONDS,
        }
