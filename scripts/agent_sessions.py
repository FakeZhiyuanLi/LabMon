"""What each coding agent is doing right now, reported by its own hooks.

Claude Code and Codex run a small reporter (integrations/hooks/labmon_agent_state.py) at the
moments that matter: a session starts, the user sends a prompt, the agent uses a tool, asks for
permission or asks a question, finishes its turn, or ends. The hub keeps one row per session with
its current state, a few numbers, and the history of its state changes, so a page left open on a
monitor shows which agents need you and what each has been doing.

States, as reported: idle (ready for a prompt), working, needs-you (a permission prompt or a
question), finished (its turn ended), background (its turn ended, but a command it started in the
background still runs; it reports finished, or works again, when that ends) and ended. Shown on top of that: quiet (working, but nothing
heard for a while), seen (finished, and marked seen) and gone (not heard from for a day).

Only the state, one short line (the question, the permission asked for, or the first line of the
agent's last message) and a few numbers reach the hub (model, branch, changed files, context size,
tokens, tool calls); never the conversation. Standard library only.

A hook sends from a background process and sends again when the hub was unreachable, so reports
can arrive late or twice. Newer hooks number each report (``seq``, per session) and give the time
of the event on their own clock (``at``); a report older than the last one applied, by both, is
ignored. Reports without them (older hooks) are applied as they come.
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
    "background": "background",
    "session_end": "ended",
}
TOOLS = ("claude", "codex", "other")
QUIET_SECONDS = 20 * 60         # working with no event for this long: probably stuck or thinking hard
ENDED_SHOWN_SECONDS = 2 * 3600  # ended sessions stay listed this long
SILENT_DROP_SECONDS = 24 * 3600 # a session not heard from in a day is gone (closed without an end hook)
KEEP_SECONDS = 3 * 86400        # rows are deleted after this
MAX_SESSIONS = 200
MAX_EVENTS = 400                # state changes kept per session
TIMELINE_SECONDS = 3600         # the activity strip covers the last hour, unless a window is chosen
WINDOWS = (3600, 6 * 3600, 12 * 3600, 86400, 3 * 86400)  # windows the page may ask for; three days is all that is kept
MAX_TOOL_NAMES = 12             # distinct tools remembered per stretch of work
SAFE_ID = re.compile(r"^[A-Za-z0-9._:@-]{1,128}$")
SAFE_HOST = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
# Numbers and short labels a reporter may send; anything else is dropped.
STAT_TEXT = {"model": 64, "effort": 16, "branch": 120, "lastTool": 64}
STAT_NUMBERS = {"backgroundTasks": 1000, "tools": 10**7, "changedFiles": 10**6, "contextTokens": 10**8, "contextWindow": 10**8, "tokensUsed": 10**11}
MAX_SEQ = 2**53
MAX_AT = 10**11  # seconds since 1970: far beyond any real clock
# A report's own time counts as at most this far past the hub's clock, so one report from a machine whose clock is
# far ahead cannot make the session ignore every later report until the row expires.
AT_AHEAD_SECONDS = 300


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


def checked_order(at, seq):
    """The report's own time and number, or None for each one an older hook did not send."""
    if at is not None and (isinstance(at, bool) or not isinstance(at, (int, float)) or not 0 < at < MAX_AT):
        raise AgentError("at must be the event's time, in seconds since 1970")
    if seq is not None and (isinstance(seq, bool) or not isinstance(seq, int) or not 0 <= seq <= MAX_SEQ):
        raise AgentError("seq must be a whole number from 0 up")
    return (float(at) if at is not None else None), seq


def _older(at, seq, last_at, last_seq):
    """True when a report is not newer than the last one applied, by its time and by its number.

    Either one being newer is enough: the number starts again when the hook's cache is cleared, and a
    machine's clock can step back a little."""
    compared = newer = False
    for value, last in ((at, last_at), (seq, last_seq)):
        if value is not None and last is not None:
            compared = True
            newer = newer or value > last
    return compared and not newer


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
            for column, kind in (("stats", "TEXT"), ("turns", "INTEGER NOT NULL DEFAULT 0"), ("turn_started", "REAL"), ("last_turn_seconds", "REAL"),
                                 ("last_at", "REAL"), ("last_seq", "INTEGER")):
                if column not in have:
                    db.execute(f"ALTER TABLE agent_sessions ADD COLUMN {column} {kind}")
            # Each state change keeps what it was about: the turn, the line shown, the tool count when it began and the tools seen.
            have = {row[1] for row in db.execute("PRAGMA table_info(agent_events)")}
            for column, kind in (("detail", "TEXT"), ("turn", "INTEGER"), ("tools", "INTEGER"), ("tool_names", "TEXT")):
                if column not in have:
                    db.execute(f"ALTER TABLE agent_events ADD COLUMN {column} {kind}")

    def report(self, event, *, tool, host, session, cwd="", project_id=None, detail="", author=None, stats=None, at=None, seq=None):
        """Record one hook event. Returns the session as shown.

        ``at`` and ``seq`` (optional) are the event's time on the reporting machine and its number in the
        session; a report older than the last one applied is ignored."""
        if event not in EVENTS:
            raise AgentError(f"event must be one of {', '.join(EVENTS)}")
        if tool not in TOOLS:
            raise AgentError(f"tool must be one of {', '.join(TOOLS)}")
        if not isinstance(session, str) or not SAFE_ID.fullmatch(session):
            raise AgentError("session must be the agent's session id (letters, digits, . _ : @ -; at most 128)")
        if not isinstance(host, str) or not SAFE_HOST.fullmatch(host):
            raise AgentError("host must be the machine's short name")
        stats = checked_stats(stats)
        at, seq = checked_order(at, seq)
        now = self.clock()
        if at is not None:
            at = min(at, now + AT_AHEAD_SECONDS)
        ident = f"{host}:{tool}:{session}"
        state = EVENTS[event]
        detail = _line(detail, 200) if state in ("needs-you", "finished", "background") else ""
        with self.tracker.connection(True) as db:
            row = db.execute("SELECT state, detail, state_since, stats, turns, turn_started, last_at, last_seq FROM agent_sessions WHERE id=?",
                             (ident,)).fetchone()
            if row is None:
                count = db.execute("SELECT COUNT(*) FROM agent_sessions").fetchone()[0]
                if count >= MAX_SESSIONS:
                    db.execute("DELETE FROM agent_sessions WHERE id IN (SELECT id FROM agent_sessions ORDER BY updated_at LIMIT ?)",
                               (count - MAX_SESSIONS + 1,))
                turns = 1 if event == "prompt" else 0
                self._event(db, ident, state, now, detail, turns, stats.get("tools"), stats.get("lastTool"))
                db.execute("INSERT INTO agent_sessions (id, tool, host, session, cwd, project_id, state, detail, state_since, updated_at, "
                           "started_at, author, seen, stats, turns, turn_started, last_at, last_seq) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,0,?,?,?,?,?)",
                           (ident, tool, host, session, _line(cwd, 500) or None, project_id, state, detail or None, now, now, now,
                            _line(author, 120) or None, json.dumps(stats) if stats else None, turns, now if event == "prompt" else None, at, seq))
            elif _older(at, seq, row[6], row[7]):
                pass  # sent late or sent again: a newer report was already applied
            elif row[0] == "ended" and event not in ("session_start", "prompt"):
                pass  # a late report: the hook sends from a background process, so a turn's end can arrive after the session's
            else:
                old_state, old_detail, since, old_stats, turns, turn_started = row[:6]
                merged = {**(json.loads(old_stats) if old_stats else {}), **stats}
                changed = state != old_state or (detail or None) != old_detail
                if event == "tool" and old_state == "working":
                    changed = False
                last_turn = None
                if event == "prompt":
                    turns, turn_started = turns + 1, now
                elif event == "stop" and turn_started:
                    last_turn = now - turn_started
                if changed:
                    self._event(db, ident, state, now, detail, turns, merged.get("tools"), stats.get("lastTool"))
                elif stats.get("lastTool"):
                    self._saw_tool(db, ident, stats["lastTool"])
                db.execute("UPDATE agent_sessions SET state=?, detail=?, state_since=?, updated_at=?, cwd=COALESCE(?, cwd), "
                           "project_id=COALESCE(?, project_id), seen=CASE WHEN ? THEN 0 ELSE seen END, stats=?, turns=?, turn_started=?, "
                           "last_turn_seconds=COALESCE(?, last_turn_seconds), last_at=COALESCE(?, last_at), last_seq=COALESCE(?, last_seq) WHERE id=?",
                           (state if changed or event != "tool" else old_state, (detail or None) if changed else old_detail,
                            now if changed else since, now, _line(cwd, 500) or None, project_id, changed,
                            json.dumps(merged) if merged else None, turns, turn_started, last_turn, at, seq, ident))
            db.execute("DELETE FROM agent_events WHERE session_id=? AND rowid NOT IN "
                       "(SELECT rowid FROM agent_events WHERE session_id=? ORDER BY at DESC LIMIT ?)", (ident, ident, MAX_EVENTS))
            db.execute("DELETE FROM agent_sessions WHERE updated_at < ?", (now - KEEP_SECONDS,))
            db.execute("DELETE FROM agent_events WHERE at < ?", (now - KEEP_SECONDS,))
        return next((s for s in self.sessions(include_ended=True) if s["id"] == ident), None)

    @staticmethod
    def _event(db, ident, state, now, detail, turn, tools, tool):
        """A state change, with the tool count so far and (when working) the tool this report names, not an older one."""
        tool = tool if state == "working" else None
        db.execute("INSERT INTO agent_events (session_id, state, at, detail, turn, tools, tool_names) VALUES (?,?,?,?,?,?,?)",
                   (ident, state, now, detail or None, turn or None, tools, json.dumps([tool]) if tool else None))

    @staticmethod
    def _saw_tool(db, ident, tool):
        """A tool used during the current stretch of work, for the strip's hover and the history."""
        row = db.execute("SELECT rowid, state, tool_names FROM agent_events WHERE session_id=? ORDER BY at DESC LIMIT 1", (ident,)).fetchone()
        if not row or row[1] != "working":
            return
        names = json.loads(row[2]) if row[2] else []
        if tool not in names and len(names) < MAX_TOOL_NAMES:
            db.execute("UPDATE agent_events SET tool_names=? WHERE rowid=?", (json.dumps(names + [tool]), row[0]))

    @staticmethod
    def _segments(marks, now, tools_now):
        """State changes as stretches: [state, seconds ago it began, seconds ago it ended, what it was about]."""
        out = []
        for index, (state, at, detail, turn, tools, names) in enumerate(marks):
            last = index + 1 == len(marks)
            end = now if last else marks[index + 1][1]
            if end <= at and not last:
                continue
            after = tools_now if last else marks[index + 1][4]
            info = {}
            if detail:
                info["detail"] = detail
            if turn:
                info["turn"] = turn
            if state == "working" and isinstance(tools, int) and isinstance(after, int) and after >= tools:
                info["tools"] = after - tools
            if names:
                info["toolNames"] = json.loads(names)
            out.append([state, round(now - at), round(now - end), info])
        return out

    def history(self, ident, limit=MAX_EVENTS):
        """One session as shown, with its state changes (newest first) over the days kept."""
        session = next((s for s in self.sessions(include_ended=True) if s["id"] == ident), None)
        if session is None:
            raise AgentError("no such agent session")
        now = self.clock()
        with self.tracker.connection() as db:
            marks = db.execute("SELECT state, at, detail, turn, tools, tool_names FROM agent_events WHERE session_id=? ORDER BY at",
                               (ident,)).fetchall()
        segments = self._segments(marks, now, session["stats"].get("tools"))
        return {"session": session, "events": [
            {"state": state, "at": _iso(now - began), "secondsAgo": began, "seconds": began - ended, **info}
            for state, began, ended, info in reversed(segments[-limit:])]}

    def mark_seen(self, ident):
        """A finished session marked seen: it stays listed, as seen, until the agent does something new."""
        with self.tracker.connection(True) as db:
            if db.execute("UPDATE agent_sessions SET seen=1 WHERE id=?", (ident,)).rowcount == 0:
                raise AgentError("no such agent session")
        return {"id": ident, "seen": True}

    def _timelines(self, db, sessions, now, span=TIMELINE_SECONDS):
        """For each session, its states over the last hour as [state, seconds ago it began, seconds ago it ended, about].

        A stretch that began before the hour is cut at its edge. The current state shows even if it began a moment ago."""
        start = now - span
        out = {}
        for ident, tools_now in sessions:
            columns = "state, at, detail, turn, tools, tool_names"
            before = db.execute(f"SELECT {columns} FROM agent_events WHERE session_id=? AND at < ? ORDER BY at DESC LIMIT 1", (ident, start)).fetchone()
            events = db.execute(f"SELECT {columns} FROM agent_events WHERE session_id=? AND at >= ? ORDER BY at", (ident, start)).fetchall()
            marks = ([(before[0], start, *before[2:])] if before else []) + list(events)
            out[ident] = self._segments(marks, now, tools_now)
        return out

    def sessions(self, include_ended=False, window=None):
        """Every session worth showing, most urgent first.

        With a window (seconds, one of WINDOWS): the sessions heard from within it, and any that needs you, with strips that long."""
        now = self.clock()
        with self.tracker.connection() as db:
            rows = db.execute("SELECT id, tool, host, session, cwd, project_id, state, detail, state_since, updated_at, started_at, author, seen, "
                              "stats, turns, turn_started, last_turn_seconds FROM agent_sessions ORDER BY updated_at DESC").fetchall()
            keep = []
            for row in rows:
                state = "gone" if now - row[9] > SILENT_DROP_SECONDS and row[6] != "ended" else row[6]
                if window:
                    if now - row[9] > window and state != "needs-you":
                        continue
                elif state in ("ended", "gone") and not include_ended and now - row[9] > ENDED_SHOWN_SECONDS:
                    continue
                keep.append((row, state))
            timelines = self._timelines(db, [(row[0], (json.loads(row[13]) if row[13] else {}).get("tools")) for row, _ in keep], now,
                                        window or TIMELINE_SECONDS)
        out = []
        for row, state in keep:
            updated = row[9]
            shown = state
            if state == "working" and now - updated > QUIET_SECONDS:
                shown = "quiet"
            elif state == "finished" and row[12]:
                shown = "seen"
            in_turn = row[15] and state in ("working", "needs-you", "background")
            out.append({
                "id": row[0], "tool": row[1], "host": row[2], "session": row[3], "cwd": row[4], "projectId": row[5],
                "state": shown, "reported": state, "detail": row[7], "since": _iso(row[8]), "sinceSeconds": round(now - row[8]),
                "updatedAt": _iso(updated), "lastEventSeconds": round(now - updated), "startedAt": _iso(row[10]),
                "ageSeconds": round(now - row[10]), "author": row[11], "stats": json.loads(row[13]) if row[13] else {},
                "turns": row[14] or 0, "turnSeconds": round(now - row[15]) if in_turn else None,
                "lastTurnSeconds": round(row[16]) if row[16] is not None else None, "timeline": timelines.get(row[0], []),
            })
        order = {"needs-you": 0, "finished": 1, "quiet": 2, "working": 3, "background": 3, "seen": 4, "idle": 5, "ended": 6, "gone": 7}
        out.sort(key=lambda s: (order.get(s["state"], 9), -s["sinceSeconds"] if s["state"] in ("needs-you", "finished") else s["sinceSeconds"]))
        return out

    @staticmethod
    def window(value):
        """A window the page asked for, in seconds, or None for the default view."""
        try:
            seconds = int(value)
        except (TypeError, ValueError):
            return None
        return seconds if seconds in WINDOWS else None

    def summary(self, window=None):
        sessions = self.sessions(window=window)
        counts = {}
        for s in sessions:
            counts[s["state"]] = counts.get(s["state"], 0) + 1
        working = [s for s in sessions if s["state"] in ("working", "quiet", "background")]
        waiting = [s for s in sessions if s["state"] == "needs-you"]
        return {
            "sessions": sessions, "counts": counts, "needsYou": counts.get("needs-you", 0), "finished": counts.get("finished", 0),
            "machines": len({s["host"] for s in sessions if s["state"] not in ("ended", "gone")}),
            "workingMachines": len({s["host"] for s in working}),
            "longestWaitSeconds": max((s["sinceSeconds"] for s in waiting), default=None),
            "turns": sum(s["turns"] for s in sessions), "toolCalls": sum(int(s["stats"].get("tools") or 0) for s in sessions),
            "timelineSeconds": window or TIMELINE_SECONDS, "windowSeconds": window, "windows": list(WINDOWS),
        }
