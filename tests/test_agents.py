"""Coding agent status: the session store, its tools, its alerts and the hook that reports to it."""
import http.server
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import warnings

import support  # noqa: F401 (puts scripts/ and agent/ on the path)
import alerts
from agent_sessions import AT_AHEAD_SECONDS, MAX_AT, MAX_SEQ, AgentError, AgentStore, MAX_SESSIONS, QUIET_SECONDS
from alerts import AlertStore, conditions
from tracker_backend import TrackerStore

from test_mcp_server import McpTestBase

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("labmon_agent_state", ROOT / "integrations" / "hooks" / "labmon_agent_state.py")
hook = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hook)

NOW = 1_800_000_000.0


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.clock = Clock()
        self.store = TrackerStore(self.temp.name, self.clock)
        self.agents = AgentStore(self.store)

    def report(self, event, detail="", session="s1", **kw):
        return self.agents.report(event, tool=kw.pop("tool", "claude"), host=kw.pop("host", "ms1"), session=session, detail=detail, **kw)

    def test_a_session_moves_through_its_states(self):
        self.assertEqual(self.report("session_start")["state"], "idle")
        self.clock.now += 5
        self.assertEqual(self.report("prompt")["state"], "working")
        self.clock.now += 30
        working = self.report("tool")
        self.assertEqual((working["state"], working["sinceSeconds"]), ("working", 30), "a tool call does not reset the time in state")
        waiting = self.report("permission", "Claude needs your permission to use Bash\nmore")
        self.assertEqual((waiting["state"], waiting["detail"]), ("needs-you", "Claude needs your permission to use Bash more"))
        self.assertEqual(self.report("tool")["state"], "working", "the tool ran: permission was given")
        self.assertIsNone(self.report("tool")["detail"])
        finished = self.report("stop", "Done: the tests pass.")
        self.assertEqual((finished["state"], finished["detail"]), ("finished", "Done: the tests pass."))
        self.agents.mark_seen(finished["id"])
        self.assertEqual(self.agents.sessions()[0]["state"], "seen")
        self.assertEqual(self.report("prompt")["state"], "working", "a new prompt clears seen")
        self.clock.now += QUIET_SECONDS + 1
        self.assertEqual(self.agents.sessions()[0]["state"], "quiet")
        self.assertEqual(self.report("session_end")["state"], "ended")
        self.clock.now += 3 * 3600
        self.assertEqual(self.agents.sessions(), [], "ended sessions leave the page after two hours")

    def test_the_most_urgent_come_first_and_bad_input_is_refused(self):
        self.report("prompt", session="work")
        self.clock.now += 60
        self.report("stop", "done", session="done")
        self.report("question", "Which branch?", session="ask-new")
        self.clock.now += 60
        self.report("tool", session="work")
        self.agents.report("permission", tool="codex", host="rack1", session="ask-old", detail="")
        self.clock.now -= 600  # pretend ask-old has waited longer by moving its start
        with self.store.connection(True) as db:
            db.execute("UPDATE agent_sessions SET state_since=state_since-600 WHERE session='ask-old'")
        self.clock.now += 600
        self.assertEqual([s["session"] for s in self.agents.sessions()], ["ask-old", "ask-new", "done", "work"])
        summary = self.agents.summary()
        self.assertEqual((summary["needsYou"], summary["finished"]), (2, 1))
        for bad in ({"event": "nap"}, {"tool": "gpt"}, {"session": "a b"}, {"host": "bad host"}):
            args = {"event": "prompt", "tool": "claude", "host": "ms1", "session": "s"} | bad
            with self.subTest(bad=bad), self.assertRaises(AgentError):
                self.agents.report(args.pop("event"), **args)
        with self.assertRaises(AgentError):
            self.agents.mark_seen("nope")

    def test_the_table_stays_bounded(self):
        for n in range(MAX_SESSIONS + 5):
            self.clock.now += 1
            self.report("prompt", session=f"s{n}")
        with self.store.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM agent_sessions").fetchone()[0], MAX_SESSIONS)


class StatsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.clock = Clock()
        self.store = TrackerStore(self.temp.name, self.clock)
        self.agents = AgentStore(self.store)

    def report(self, event, stats=None, detail=""):
        return self.agents.report(event, tool="claude", host="ms1", session="s1", detail=detail, stats=stats)

    def test_stats_merge_turns_count_and_the_last_hour_is_a_timeline(self):
        self.report("session_start", {"model": "claude-opus-5-5", "branch": "main", "bogus": "x", "tools": -3})
        self.clock.now += 600
        first = self.report("prompt", {"changedFiles": 2})
        self.assertEqual((first["turns"], first["turnSeconds"]), (1, 0))
        self.assertEqual(first["stats"], {"model": "claude-opus-5-5", "branch": "main", "changedFiles": 2}, "unknown or bad numbers are dropped")
        self.clock.now += 90
        beat = self.report("tool", {"tools": 12, "lastTool": "Bash", "contextTokens": 50000})
        self.assertEqual((beat["state"], beat["turnSeconds"], beat["stats"]["tools"]), ("working", 90, 12))
        self.clock.now += 30
        done = self.report("stop", {"contextTokens": 52000}, "Done.")
        self.assertEqual((done["state"], done["lastTurnSeconds"], done["turnSeconds"]), ("finished", 120, None))
        self.assertEqual(done["stats"]["contextTokens"], 52000)
        self.clock.now += 60
        second = self.report("prompt")
        self.assertEqual(second["turns"], 2)
        timeline = second["timeline"]
        self.assertEqual([seg[0] for seg in timeline], ["idle", "working", "finished", "working"])
        self.assertEqual(timeline[0][1], 780, "the strip starts when the session did (13 minutes ago)")
        self.clock.now += 3600
        later = self.agents.sessions()[0]["timeline"]
        self.assertEqual([seg[:3] for seg in later], [["working", 3600, 0]], "an hour later, the strip begins in the state the session was in then")
        self.assertEqual(later[0][3], {"turn": 2, "tools": 0}, "and keeps what that stretch was about, without the last turn's tool")
        self.assertEqual(timeline[-1][2], 0)
        summary = self.agents.summary()
        self.assertEqual((summary["turns"], summary["toolCalls"], summary["machines"]), (2, 12, 1))

    def test_each_stretch_says_what_it_was_about_and_the_history_lists_them(self):
        self.report("prompt", {"tools": 5})
        self.clock.now += 20
        self.report("tool", {"tools": 9, "lastTool": "Read"})
        self.clock.now += 20
        self.report("tool", {"tools": 14, "lastTool": "Edit"})
        self.report("tool", {"tools": 15, "lastTool": "Read"})
        self.clock.now += 20
        done = self.report("stop", {"tools": 17}, "All tests pass.")
        work, end = done["timeline"]
        self.assertEqual(work[3], {"turn": 1, "tools": 12, "toolNames": ["Read", "Edit"]}, "tool calls made and tools seen while working")
        self.assertEqual(end[3], {"turn": 1, "detail": "All tests pass."})
        self.clock.now += 30
        detail = self.agents.history(done["id"])
        self.assertEqual(detail["session"]["id"], done["id"])
        self.assertEqual([e["state"] for e in detail["events"]], ["finished", "working"], "newest first")
        self.assertEqual((detail["events"][0]["seconds"], detail["events"][0]["secondsAgo"]), (30, 30))
        self.assertEqual((detail["events"][1]["seconds"], detail["events"][1]["tools"], detail["events"][1]["turn"]), (60, 12, 1))
        with self.assertRaises(AgentError):
            self.agents.history("ms1:claude:nobody")

    def test_a_turn_that_ends_with_a_background_command_still_running(self):
        self.report("prompt", {"tools": 1})
        self.clock.now += 60
        waiting = self.report("background", {"backgroundTasks": 1}, "Build 142 is underway.")
        self.assertEqual((waiting["state"], waiting["detail"], waiting["stats"]["backgroundTasks"]), ("background", "Build 142 is underway.", 1))
        self.assertEqual(waiting["turnSeconds"], 60, "the turn's clock keeps running")
        self.assertEqual(self.agents.summary()["workingMachines"], 1)
        self.clock.now += 600
        done = self.report("stop", None, "Build 142 passed.")
        self.assertEqual((done["state"], done["lastTurnSeconds"]), ("finished", 660))

    def test_a_report_that_arrives_after_the_session_ended_changes_nothing(self):
        self.report("prompt", {"tools": 3})
        self.clock.now += 30
        ended = self.report("session_end")
        self.clock.now += 5
        for event in ("stop", "background", "tool", "permission"):
            late = self.report(event, {"tools": 9}, "Late words.")
            self.assertEqual((late["state"], late["detail"], late["stats"]["tools"], late["sinceSeconds"]), ("ended", None, 3, 5), event)
        self.assertEqual([seg[0] for seg in late["timeline"]], ["working", "ended"])
        self.assertEqual(self.agents.sessions(include_ended=True)[0]["updatedAt"], ended["updatedAt"])
        self.assertEqual(self.report("session_start")["state"], "idle", "a resumed session starts again")
        self.assertEqual(self.report("session_end")["state"], "ended")
        self.assertEqual(self.report("prompt")["state"], "working")

    def test_a_chosen_window_sets_which_agents_show_and_how_long_their_strips_are(self):
        self.report("stop", None, "Old work.")
        self.agents.report("permission", tool="claude", host="ms1", session="asks", detail="Allow Bash?")
        self.clock.now += 3 * 3600
        self.agents.report("prompt", tool="claude", host="ms1", session="fresh")
        self.assertIsNone(self.agents.window("999"))
        self.assertEqual(self.agents.window("21600"), 21600)
        hour = self.agents.summary(3600)
        self.assertEqual(sorted(s["session"] for s in hour["sessions"]), ["asks", "fresh"], "older ones drop out, but not one that needs you")
        self.assertEqual((hour["timelineSeconds"], hour["windowSeconds"]), (3600, 3600))
        day = self.agents.summary(86400)
        self.assertEqual(len(day["sessions"]), 3)
        old = next(s for s in day["sessions"] if s["session"] == "s1")
        self.assertEqual(old["timeline"][0][:3], ["finished", 3 * 3600, 0], "a day's strip reaches back to the old turn")

    def test_an_older_agent_table_gains_the_new_columns(self):
        with self.store.connection(True) as db:
            db.execute("DROP TABLE agent_events")
            db.execute("CREATE TABLE agent_events (session_id TEXT NOT NULL, state TEXT NOT NULL, at REAL NOT NULL)")
            db.execute("INSERT INTO agent_events VALUES ('ms1:claude:old','working',?)", (NOW - 60,))
            db.execute("DROP TABLE agent_sessions")
            db.execute("CREATE TABLE agent_sessions (id TEXT PRIMARY KEY, tool TEXT NOT NULL, host TEXT NOT NULL, session TEXT NOT NULL, cwd TEXT, "
                       "project_id TEXT, state TEXT NOT NULL, detail TEXT, state_since REAL NOT NULL, updated_at REAL NOT NULL, started_at REAL NOT NULL, "
                       "author TEXT, seen INTEGER NOT NULL DEFAULT 0)")
            db.execute("INSERT INTO agent_sessions VALUES ('ms1:claude:old','claude','ms1','old',NULL,NULL,'working',NULL,?,?,?,NULL,0)", (NOW, NOW, NOW))
        agents = AgentStore(self.store)
        old = agents.sessions()[0]
        self.assertEqual((old["turns"], old["stats"], old["timeline"]), (0, {}, [["working", 60, 0, {}]]))
        self.assertEqual(agents.report("prompt", tool="claude", host="ms1", session="old")["turns"], 1)
        self.assertEqual(agents.report("stop", tool="claude", host="ms1", session="old", at=NOW, seq=2)["state"], "finished")
        self.assertEqual(agents.report("tool", tool="claude", host="ms1", session="old", at=NOW - 1, seq=1)["state"], "finished")

    def test_a_report_that_arrives_late_or_twice_changes_nothing(self):
        def send(event, **kw):
            return self.agents.report(event, tool="claude", host="ms1", session="s1", **kw)
        send("prompt", at=1000.0, seq=1)
        self.clock.now += 30
        self.assertEqual(send("permission", detail="Permission to use Bash", at=1030.0, seq=2)["state"], "needs-you")
        self.clock.now += 30
        self.assertEqual(send("tool", at=1050.0, seq=3)["state"], "working")
        self.clock.now += 60
        done = send("stop", detail="All done.", at=1110.0, seq=4)
        self.clock.now += 5
        # The permission report, sent again after the hub came back, and the stop report twice: nothing changes.
        for event, at, seq in (("permission", 1030.0, 2), ("stop", 1110.0, 4)):
            late = send(event, detail="Permission to use Bash" if event == "permission" else "All done.", at=at, seq=seq)
            self.assertEqual((late["state"], late["detail"], late["updatedAt"]), ("finished", "All done.", done["updatedAt"]), event)
        self.assertEqual([seg[0] for seg in late["timeline"]], ["working", "needs-you", "working", "finished"])
        # The hook's cache was cleared (its numbers start again) or its clock stepped back: either newer one is enough.
        self.assertEqual(send("prompt", at=1200.0, seq=1)["state"], "working")
        self.assertEqual(send("permission", at=1190.0, seq=2)["state"], "needs-you")
        # An older hook sends neither, and is applied as it comes.
        self.assertEqual(send("tool")["state"], "working")
        # A clock far ahead, with the number at its highest, holds the session for minutes, not days.
        self.assertEqual(send("stop", detail="Done", at=MAX_AT - 1, seq=MAX_SEQ)["state"], "finished")
        self.clock.now += 60
        self.assertEqual(send("prompt", at=self.clock.now, seq=1)["state"], "finished")  # still within the margin
        self.clock.now += AT_AHEAD_SECONDS
        self.assertEqual(send("prompt", at=self.clock.now, seq=2)["state"], "working")
        for bad in ({"at": "soon"}, {"at": True}, {"at": -5}, {"seq": -1}, {"seq": 1.5}, {"seq": "3"}):
            with self.assertRaises(AgentError, msg=bad):
                send("tool", **bad)


class HookStatsTests(unittest.TestCase):
    def test_transcripts_give_model_branch_and_context(self):
        with tempfile.TemporaryDirectory() as temp:
            claude = Path(temp) / "c.jsonl"
            claude.write_text("first line may be cut\n" + json.dumps({"type": "assistant", "gitBranch": "main", "effort": "high", "message": {
                "role": "assistant", "model": "claude-opus-5-5", "usage": {"input_tokens": 2, "cache_creation_input_tokens": 1000, "cache_read_input_tokens": 50000}}}) + "\n")
            self.assertEqual(hook.transcript_stats(str(claude)),
                             {"contextTokens": 51002, "model": "claude-opus-5-5", "effort": "high", "branch": "main"})
            codex = Path(temp) / "x.jsonl"
            codex.write_text("\n".join(json.dumps(x) for x in [
                {"type": "session_meta"},
                {"type": "turn_context", "payload": {"model": "gpt-6.2-sol"}},
                {"type": "event_msg", "payload": {"type": "token_count", "info": {"last_token_usage": {"input_tokens": 90000, "output_tokens": 1000},
                                                                               "total_token_usage": {"total_tokens": 2400000}, "model_context_window": 475000}}}]) + "\n")
            self.assertEqual(hook.transcript_stats(str(codex)),
                             {"contextTokens": 91000, "contextWindow": 475000, "tokensUsed": 2400000, "model": "gpt-6.2-sol"})
            self.assertEqual(hook.transcript_stats(str(Path(temp) / "missing")), {})


class AlertTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = TrackerStore(self.temp.name, lambda: NOW)
        self.alerts = AlertStore(self.store)

    def test_waiting_agents_alert_quietly_and_finished_ones_only_when_asked(self):
        waiting = [{"id": "ms1:claude:s1", "tool": "claude", "host": "ms1", "projectId": "p", "state": "needs-you", "detail": "Which branch?", "since": "x"}]
        rules = dict(alerts.DEFAULT_RULES)
        found = conditions(rules, [], {}, [], NOW, agents=waiting, projects={"p": "LabMon"})
        key = "agent:ms1:claude:s1:waiting"
        self.assertEqual(found[key]["text"], "Claude Code on ms1 (LabMon) is waiting for you: Which branch?")
        self.assertEqual(found[key]["hold"], 180)
        self.assertEqual(self.alerts.evaluate(found, NOW), [])
        fired = self.alerts.evaluate(found, NOW + 181)
        self.assertEqual([e["status"] for e in fired], ["firing"])
        self.assertEqual([a for a in self.store.activity() if a["kind"] == "alert"], [], "agent alerts stay out of the activity feed")
        self.assertEqual(self.alerts.evaluate({}, NOW + 200), [], "answering it announces nothing")
        self.assertEqual(self.alerts.listing()["resolved"], [])
        finished = [{**waiting[0], "state": "finished", "since": "2026-12-05T10:00:00+00:00"}]
        self.assertEqual(conditions(rules, [], {}, [], NOW, agents=finished), {})
        once = conditions({**rules, "agent_finished": True}, [], {}, [], NOW, agents=finished)
        self.assertEqual(len(once), 1)
        self.assertEqual(conditions({**rules, "agent_waiting_minutes": None}, [], {}, [], NOW, agents=waiting), {})


class ToolTests(McpTestBase):
    def test_the_hook_reports_and_agents_read_with_project_names(self):
        self.initialize(client="labmon-hook")
        _, made = self.call("project_add", {"fields": {"name": "LabMon", "workspaces": ["github.com/me/labmon"]}})
        result, reported = self.call("agent_report", {"event": "question", "tool": "codex", "host": "ms1", "session": "abc",
                                                      "cwd": "/Users/me/code/labmon", "remote": "git@github.com:me/labmon.git",
                                                      "detail": "Which branch should I use?"})
        self.assertFalse(result["isError"])
        self.assertEqual(reported["session"]["projectId"], made["project"]["id"])
        _, status = self.call("agents_status")
        self.assertEqual(status["sessions"][0]["project"], "LabMon")
        self.assertEqual(status["needsYou"], 1)
        result, bad = self.call("agent_report", {"event": "nap", "tool": "codex", "host": "ms1", "session": "abc"})
        self.assertTrue(result["isError"])
        result, later = self.call("agent_report", {"event": "stop", "tool": "codex", "host": "ms1", "session": "abc", "at": time.time(), "seq": 7})
        self.assertEqual((result["isError"], later["session"]["state"]), (False, "finished"))
        result, late = self.call("agent_report", {"event": "question", "tool": "codex", "host": "ms1", "session": "abc", "at": time.time() - 9, "seq": 6})
        self.assertEqual((result["isError"], late["session"]["state"]), (False, "finished"), "a report older than the last is ignored")
        tools = {t["name"]: t for t in self.server.handle({"jsonrpc": "2.0", "id": 9, "method": "tools/list"})["result"]["tools"]}
        self.assertTrue(tools["agents_status"]["annotations"]["readOnlyHint"])
        self.assertFalse(tools["agent_report"]["annotations"]["readOnlyHint"])
        self.assertEqual(tools["agent_report"]["inputSchema"]["properties"]["seq"]["type"], "integer")


class HookTests(unittest.TestCase):
    def test_hook_events_map_to_states(self):
        cases = [
            ({"hook_event_name": "SessionStart", "source": "startup"}, ("session_start", "")),
            ({"hook_event_name": "SessionStart", "source": "compact"}, None),
            ({"hook_event_name": "UserPromptSubmit"}, ("prompt", "")),
            ({"hook_event_name": "PreToolUse", "tool_name": "Bash"}, None),
            ({"hook_event_name": "PreToolUse", "tool_name": "AskUserQuestion", "tool_input": {"questions": [{"question": "Which **branch**?"}]}}, ("question", "Which branch?")),
            ({"hook_event_name": "PostToolUse", "tool_name": "Bash"}, ("tool", "")),
            ({"hook_event_name": "Notification", "notification_type": "permission_prompt", "message": "Claude needs your permission to use Bash"},
             ("permission", "Claude needs your permission to use Bash")),
            ({"hook_event_name": "Notification", "notification_type": "idle_prompt", "message": "Claude is waiting for your input"}, None),
            ({"hook_event_name": "PermissionRequest", "tool_name": "shell"}, ("permission", "Permission to use shell")),
            ({"hook_event_name": "Stop", "last_assistant_message": "## Done\nAll good"}, ("stop", "Done")),
            ({"hook_event_name": "Stop", "stop_hook_active": True}, None),
            ({"hook_event_name": "PostToolUse", "agent_id": "sub"}, None),
            ({"hook_event_name": "SessionEnd"}, ("session_end", "")),
        ]
        for event, expected in cases:
            self.assertEqual(hook.classify(event), expected, event)

    def test_background_shells_are_the_bash_shells_under_this_agent(self):
        table = [
            (1, 0, "launchd"), (100, 1, "/Applications/Claude.app/claude"), (200, 100, "/bin/zsh -c source ~/.claude/shell-snapshots/s.sh && eval 'sleep 600'"),
            (210, 100, "node mcp-server.js"), (300, 100, "/bin/sh -c python3 labmon_agent_state.py"), (400, 1, "/other/claude"),
            (410, 400, "/bin/zsh -c source ~/.claude/shell-snapshots/t.sh && eval 'make'"),
        ]
        self.assertEqual(hook.find_background_shells(table, 300), [200], "only this session's Bash shells, not its MCP servers or another session's")
        self.assertEqual(hook.find_background_shells(table[:2] + table[3:5], 300), [])

    def test_a_watched_background_command_ends_in_finished_unless_the_agent_moved_on(self):
        sent = []
        clock = [1000.0]
        with tempfile.TemporaryDirectory() as temp:
            cache = os.path.join(temp, "claude-s1")
            memory = {"state": "background", "sent": 1000.0, "seq": 4, "background": [999999]}
            Path(cache).write_text(json.dumps(memory))
            original = (hook.report, hook.alive)
            self.addCleanup(lambda: (setattr(hook, "report", original[0]), setattr(hook, "alive", original[1])))
            hook.report = lambda args, event, kind, detail, session, memory, *rest, **kw: sent.append((kind, detail, memory["seq"], kw.get("retry")))
            running = [True, True, False]
            hook.alive = lambda pid: running.pop(0) if running else False
            sleep = lambda seconds: clock.__setitem__(0, clock[0] + seconds)
            self.assertTrue(hook.watch({}, {}, "Build 142 is underway.", "s1", dict(memory), [999999], cache, clock=lambda: clock[0], sleep=sleep))
            self.assertEqual(sent, [("stop", "Build 142 is underway.", 5, True)], "a numbered report, tried again if the hub is away")
            # The background report did not reach the hub: the watcher sends it again while the shells run.
            sent[:], running[:] = [], [True, False]
            Path(cache).write_text(json.dumps({**memory, "unsent": True}))
            self.assertTrue(hook.watch({}, {}, "Build 142 is underway.", "s1", dict(memory), [999999], cache, clock=lambda: clock[0], sleep=sleep))
            self.assertEqual(sent, [("background", "Build 142 is underway.", 4, None), ("stop", "Build 142 is underway.", 5, True)])
            self.assertEqual(json.loads(Path(cache).read_text())["state"], "finished")
            # The agent picked up again (a tool call rewrote the cache): the watcher leaves it alone.
            Path(cache).write_text(json.dumps({"state": "working", "sent": 1200.0}))
            running[:], sent[:] = [True], []
            self.assertFalse(hook.watch({}, {}, "", "s1", dict(memory), [999999], cache, clock=lambda: clock[0], sleep=sleep))
            self.assertEqual(sent, [])

    def test_the_last_message_comes_from_a_claude_or_codex_transcript(self):
        with tempfile.TemporaryDirectory() as temp:
            claude = Path(temp) / "claude.jsonl"
            claude.write_text("\n".join(json.dumps(x) for x in [
                {"type": "user", "message": {"role": "user", "content": "go"}},
                {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "**Shipped** the fix.\nDetails"}]}}]) + "\n")
            codex = Path(temp) / "codex.jsonl"
            codex.write_text(json.dumps({"type": "response_item", "payload": {"type": "message", "role": "assistant",
                                                                              "content": [{"type": "output_text", "text": "Tests pass."}]}}) + "\n")
            self.assertEqual(hook.last_message({"transcript_path": str(claude)}), "Shipped the fix.")
            self.assertEqual(hook.last_message({"transcript_path": str(codex)}), "Tests pass.")
            self.assertEqual(hook.last_message({"transcript_path": str(Path(temp) / "missing")}), "")

    def serve(self, reply=lambda message: {"jsonrpc": "2.0", "id": 1, "result": {}}, status=200):
        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                seen.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(reply(seen[-1])).encode())

            def log_message(self, *args):
                pass
        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}/mcp", seen

    def run_hook(self, url, event, cache):
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(event))), mock.patch.object(hook, "CACHE", cache), \
             mock.patch.dict(os.environ, {"LABMON_HOST_NAMES": "ms1"}):
            return hook.main(["--tool", "codex", "--url", url, "--foreground"])

    def test_the_quick_path_stays_light(self):
        # Runs on every tool call: loading the module must not pull in the web client, argparse or subprocess.
        script = ("import importlib.util, sys; spec = importlib.util.spec_from_file_location('h', sys.argv[1]); "
                  "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); "
                  "print(sorted(x for x in ('urllib.request', 'argparse', 'subprocess', 'socket') if x in sys.modules))")
        import subprocess
        out = subprocess.run([sys.executable, "-c", script, str(ROOT / "integrations" / "hooks" / "labmon_agent_state.py")],
                             capture_output=True, text=True, check=True)
        self.assertEqual(out.stdout.strip(), "[]")
        self.assertEqual(hook.parse_args(["--tool", "codex", "--url=http://h/mcp", "--foreground"]),
                         {"tool": "codex", "url": "http://h/mcp", "foreground": True, "child": ""})
        self.assertEqual(hook.parse_args(["--child", "/tmp/job-1.json"])["child"], "/tmp/job-1.json")
        self.assertEqual(hook.parse_args(["--tool", "gpt"])["tool"], "other")

    def test_a_finished_turn_without_its_message_reads_the_transcript(self):
        url, seen = self.serve()
        with tempfile.TemporaryDirectory() as temp:
            transcript = Path(temp) / "t.jsonl"
            transcript.write_text("\n" + json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "All tests pass."}]}}) + "\n")
            self.run_hook(url, {"hook_event_name": "Stop", "session_id": "s9", "transcript_path": str(transcript), "cwd": temp}, Path(temp) / "cache")
        self.assertEqual(seen[0]["params"]["arguments"]["detail"], "All tests pass.")

    def test_the_hook_sends_state_changes_only_without_credentials(self):
        url, seen = self.serve()
        with tempfile.TemporaryDirectory() as temp:
            cache = Path(temp) / "cache"
            folder = Path(temp) / "repo"
            folder.mkdir()
            os.system(f"git -C {folder} init -q && git -C {folder} remote add origin https://me:SECRET@github.com/me/app.git")
            self.run_hook(url, {"hook_event_name": "UserPromptSubmit", "session_id": "s1", "cwd": str(folder)}, cache)
            self.run_hook(url, {"hook_event_name": "PostToolUse", "session_id": "s1"}, cache)  # already working: not sent
            self.run_hook(url, {"hook_event_name": "PermissionRequest", "session_id": "s1", "tool_name": "shell"}, cache)
            self.run_hook(url, {"hook_event_name": "PostToolUse", "session_id": "s1"}, cache)
        events = [r["params"]["arguments"] for r in seen]
        self.assertEqual([e["event"] for e in events], ["prompt", "permission", "tool"])
        self.assertEqual([e["seq"] for e in events], [1, 2, 3], "each report is numbered")
        self.assertTrue(all(isinstance(e["at"], float) for e in events))
        first = events[0]
        self.assertEqual((first["host"], first["tool"], first["session"]), ("ms1", "codex", "s1"))
        self.assertEqual(first["remote"], "https://github.com/me/app.git")
        self.assertNotIn("SECRET", json.dumps(seen))
        self.assertEqual(seen[0]["params"]["name"], "agent_report")


    def dead_url(self):
        import socket
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            return f"http://127.0.0.1:{sock.getsockname()[1]}/mcp"

    def test_a_report_the_hub_missed_is_marked_and_sent_with_the_next_call(self):
        with tempfile.TemporaryDirectory() as temp:
            cache = Path(temp) / "cache"
            entry = cache / "codex-s1"
            with mock.patch.object(sys, "stderr", io.StringIO()):
                self.run_hook(self.dead_url(), {"hook_event_name": "PermissionRequest", "session_id": "s1", "tool_name": "shell"}, cache)
            missed = json.loads(entry.read_text())
            self.assertEqual((missed["state"], missed["seq"], missed.get("unsent")), ("needs-you", 1, True))
            url, seen = self.serve()
            self.run_hook(url, {"hook_event_name": "PostToolUse", "session_id": "s1"}, cache)
            self.assertEqual(json.loads(entry.read_text()).get("unsent"), None, "sent: no longer marked")
            # Working, and a tool call soon after the last report: normally quiet, but not while a report is unsent.
            for unsent, expected in ((False, 1), (True, 2)):
                entry.write_text(json.dumps({"state": "working", "sent": __import__("time").time() - 6, "seq": 5, "unsent": unsent}))
                self.run_hook(url, {"hook_event_name": "PostToolUse", "session_id": "s1"}, cache)
                self.assertEqual(len(seen), expected, unsent)
            self.assertEqual((seen[-1]["params"]["arguments"]["event"], seen[-1]["params"]["arguments"]["seq"]), ("tool", 6))

    def test_the_background_process_tries_again_until_sent_or_a_newer_report_takes_over(self):
        naps = []
        with tempfile.TemporaryDirectory() as temp:
            cache = os.path.join(temp, "claude-s1")
            memory = {"state": "finished", "sent": 1000.0, "seq": 7}
            Path(cache).write_text(json.dumps({**memory, "unsent": True}))
            tries, failing = [], [2]

            def deliver(url, arguments):
                tries.append(arguments["seq"])
                if failing[0] > 0:
                    failing[0] -= 1
                    raise OSError("hub asleep")
            with mock.patch.object(hook, "deliver", deliver), mock.patch.object(hook, "build", lambda *a: {"seq": 7}):
                self.assertTrue(hook.report({"url": "u"}, {}, "stop", "", "s1", memory, cache, retry=True, clock=lambda: 0, sleep=naps.append))
                self.assertEqual((tries, naps), ([7, 7, 7], [5, 10]))
                self.assertNotIn("unsent", json.loads(Path(cache).read_text()))
                # A newer report (the agent went on) takes over: the old one is not sent again.
                tries[:], failing[0] = [], 99
                newer = lambda seconds: Path(cache).write_text(json.dumps({"state": "working", "seq": 8}))
                self.assertFalse(hook.report({"url": "u"}, {}, "stop", "", "s1", memory, cache, retry=True, clock=lambda: 0, sleep=newer))
                self.assertEqual(len(tries), 1)
                # Without retry (the hook in the foreground), one try, and the cache says it is unsent.
                Path(cache).write_text(json.dumps(memory))
                tries[:] = []
                self.assertFalse(hook.report({"url": "u"}, {}, "stop", "", "s1", memory, cache))
                self.assertTrue(json.loads(Path(cache).read_text())["unsent"])
                self.assertEqual(len(tries), 1)

    def test_a_refusal_is_not_tried_again(self):
        # A login without the role (403) or a wrong address (404) will not change: one try, nothing marked unsent.
        for status in (403, 404):
            url, seen = self.serve(status=status)
            with tempfile.TemporaryDirectory() as temp:
                cache = os.path.join(temp, "claude-s1")
                memory = {"state": "finished", "sent": 1000.0, "seq": 7}
                Path(cache).write_text(json.dumps({**memory, "unsent": True}))
                with mock.patch.object(hook, "CACHE", temp):
                    self.assertFalse(hook.report({"url": url, "tool": "claude"}, {"cwd": temp}, "stop", "Done.", "s1", memory, cache,
                                                 retry=True, sleep=lambda seconds: self.fail("tried again")))
                self.assertEqual(len(seen), 1, status)
                self.assertNotIn("unsent", json.loads(Path(cache).read_text()), status)
        import urllib.error
        for code, expected in ((403, False), (404, False), (400, False), (408, True), (429, True), (500, True), (503, True)):
            self.assertEqual(hook.transient(urllib.error.HTTPError("u", code, "x", {}, None)), expected, code)
        self.assertTrue(hook.transient(urllib.error.URLError("refused")))
        self.assertTrue(hook.transient(TimeoutError()))
        self.assertFalse(hook.transient(KeyError("x")))

    def test_an_older_hub_gets_the_report_without_its_time_and_number(self):
        refused = {"jsonrpc": "2.0", "id": 1, "result": {"isError": True, "content": [{"type": "text", "text": "{\"error\": \"invalid_request\", \"message\": \"unknown: at, seq\"}"}]}}
        url, seen = self.serve(lambda message: refused if "seq" in message["params"]["arguments"] else {"jsonrpc": "2.0", "id": 1, "result": {}})
        with tempfile.TemporaryDirectory() as temp, mock.patch.object(hook, "CACHE", temp):
            hook.deliver(url, {"event": "prompt", "at": 1.0, "seq": 1})
            self.assertEqual([sorted(m["params"]["arguments"]) for m in seen], [["at", "event", "seq"], ["event"]])
            # That hub is remembered for a while: the next report goes out once, without them.
            hook.deliver(url, {"event": "tool", "at": 2.0, "seq": 2})
            self.assertEqual(sorted(seen[-1]["params"]["arguments"]), ["event"])
            self.assertEqual(len(seen), 3)
            # Another hub, or the same one after an hour, gets them again.
            marker = os.path.join(temp, hook.OLD_HUB)
            os.utime(marker, (0, 0))
            hook.deliver(url, {"event": "tool", "at": 3.0, "seq": 3})
            self.assertEqual(sorted(seen[3]["params"]["arguments"]), ["at", "event", "seq"])

    def test_a_cache_that_cannot_be_replaced_leaves_no_temp_file(self):
        with tempfile.TemporaryDirectory() as temp:
            cache = os.path.join(temp, "claude-s1")
            with mock.patch.object(hook.os, "replace", side_effect=PermissionError("in use")):
                hook.save(cache, {"state": "working"})
            self.assertEqual(os.listdir(temp), [])

    def test_without_fork_a_detached_copy_reports(self):
        # Windows has no fork: the hook hands the report to a detached copy of itself and returns at once.
        url, seen = self.serve()
        with warnings.catch_warnings(), tempfile.TemporaryDirectory() as temp, mock.patch.object(hook, "forks", lambda: False), \
                mock.patch.object(sys, "stdin", io.StringIO(json.dumps({"hook_event_name": "UserPromptSubmit", "session_id": "s7", "cwd": temp}))), \
                mock.patch.object(hook, "CACHE", os.path.join(temp, "cache")), mock.patch.dict(os.environ, {"LABMON_HOST_NAMES": "win1"}):
            warnings.simplefilter("ignore", ResourceWarning)  # the child is never waited for: it runs on its own
            self.assertEqual(hook.main(["--tool", "claude", "--url", url]), 0)
            for _ in range(100):
                if seen:
                    break
                threading.Event().wait(0.1)
            for _ in range(50):  # the copy deletes its job file once it has read it
                if not [n for n in os.listdir(os.path.join(temp, "cache")) if n.startswith("job-")]:
                    break
                threading.Event().wait(0.1)
            self.assertEqual(sorted(os.listdir(os.path.join(temp, "cache"))), ["claude-s7"])
        arguments = seen[0]["params"]["arguments"]
        self.assertEqual((arguments["event"], arguments["host"], arguments["session"], arguments["seq"]), ("prompt", "win1", "s7", 1))


if __name__ == "__main__":
    unittest.main()
