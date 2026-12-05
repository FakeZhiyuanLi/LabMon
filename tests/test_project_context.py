"""Shared project context: workspaces, handoff notes, project_context and the session-start hook."""
import http.server
import importlib.util
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest import mock

from test_mcp_server import McpTestBase

import project_context as pc
from tracker_backend import APIError, TrackerStore

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("labmon_context", ROOT / "integrations" / "hooks" / "labmon_context.py")
hook = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hook)


class WorkspaceMatching(unittest.TestCase):
    def test_remotes_in_every_usual_form_normalize_the_same(self):
        for remote in ("git@github.com:Owner/Repo.git", "https://github.com/owner/repo", "https://user@github.com/owner/repo.git",
                       "ssh://git@github.com/owner/repo.git", "github.com/owner/repo"):
            self.assertEqual(pc.normalize_remote(remote), "github.com/owner/repo", remote)
        for not_remote in ("/Users/me/code", "~/code/app", "ms1:~/code/app", "nas.local:/data", "", "github.com"):
            self.assertIsNone(pc.normalize_remote(not_remote), not_remote)

    def test_workspaces_are_checked(self):
        self.assertEqual(pc.checked_workspaces([" github.com/o/r ", "~/code/app", "ms1:/srv/x"]), ["github.com/o/r", "~/code/app", "ms1:/srv/x"])
        for bad in ("relative/path", ["code/app"], ["~/a", "~/a/"], ["git@github.com:o/r.git", "github.com/o/r"], ["x\ny"], ["/a"] * 13):
            with self.assertRaises(pc.WorkspaceError, msg=bad):
                pc.checked_workspaces(bad if isinstance(bad, list) else [bad])

    def test_folders_beat_remotes_and_the_longest_folder_wins(self):
        projects = [
            {"id": "mono", "name": "Monorepo", "workspaces": ["github.com/o/mono", "~/code/mono"]},
            {"id": "web", "name": "Web", "workspaces": ["~/code/mono/web"]},
            {"id": "other", "name": "Other", "workspaces": ["github.com/o/other"]},
        ]
        found, how, others = pc.find_project(projects, path="/home/me/code/mono/web/src", remote="git@github.com:o/mono.git", home="/home/me")
        self.assertEqual((found["id"], how, [p["id"] for p in others]), ("web", "folder", ["mono"]))
        found, how, _ = pc.find_project(projects, path="/elsewhere", remote="https://github.com/O/Other.git", home="/home/me")
        self.assertEqual((found["id"], how), ("other", "remote"))
        self.assertEqual(pc.find_project(projects, path="/home/me/code/monorail", home="/home/me")[0], None)
        self.assertEqual(pc.find_project(projects, path="/home/me/code/mono", home=None)[0], None, "~ needs the caller's home")

    def test_machine_specific_folders_match_only_on_that_machine(self):
        projects = [{"id": "a", "name": "A", "workspaces": ["ms1:~/code/app"]}]
        self.assertEqual(pc.find_project(projects, path="/Users/me/code/app", home="/Users/me", host="studio,ms1")[0]["id"], "a")
        self.assertEqual(pc.find_project(projects, path="/Users/me/code/app", home="/Users/me", host="ms1.tail.ts.net")[0]["id"], "a")
        self.assertIsNone(pc.find_project(projects, path="/Users/me/code/app", home="/Users/me", host="laptop")[0])
        self.assertIsNone(pc.find_project(projects, path="/Users/me/code/app", home="/Users/me", host="ms10")[0])


class TrackerNotes(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = TrackerStore(self.temp.name)
        self.project = self.store.create_project({"name": "App", "workspaces": ["github.com/o/app"]})

    def test_projects_keep_their_workspaces_and_reject_bad_ones(self):
        self.assertEqual(self.project["workspaces"], ["github.com/o/app"])
        updated = self.store.update("project", self.project["id"], {"workspaces": ["github.com/o/app", "~/code/app"], "revision": 1})
        self.assertEqual(updated["workspaces"], ["github.com/o/app", "~/code/app"])
        with self.assertRaises(APIError):
            self.store.update("project", self.project["id"], {"workspaces": "~/code/app", "revision": 2})

    def test_handoffs_record_their_author_and_read_back_per_project(self):
        other = self.store.create_project({"name": "Other"})
        self.store.add_note({"projectId": self.project["id"], "text": "Plain note"})
        handoff = self.store.add_note({"projectId": self.project["id"], "text": "Done: X\nNext: Y", "kind": "handoff"}, author="claude-code")
        self.store.add_note({"projectId": other["id"], "text": "Elsewhere"})
        self.assertEqual((handoff["kind"], handoff["author"]), ("handoff", "claude-code"))
        mine = self.store.activity_of(self.project["id"])
        self.assertEqual([a["text"] for a in mine][:2], ["Done: X\nNext: Y", "Plain note"])
        self.assertNotIn("author", mine[1])
        self.assertNotIn("Elsewhere", [a["text"] for a in mine])
        with self.assertRaises(APIError):
            self.store.add_note({"projectId": self.project["id"], "text": "x", "kind": "order"})

    def test_an_older_database_gains_the_author_column(self):
        old = Path(self.temp.name) / "old"
        old.mkdir()
        db = sqlite3.connect(old / "tracker.sqlite3")
        db.execute("CREATE TABLE activity (id INTEGER PRIMARY KEY AUTOINCREMENT, project_id TEXT, kind TEXT NOT NULL, text TEXT NOT NULL, created_at TEXT NOT NULL)")
        db.execute("INSERT INTO activity(project_id,kind,text,created_at) VALUES (NULL,'alert','Alert: old','2026-01-01T00:00:00Z')")
        db.commit()
        db.close()
        store = TrackerStore(old)
        self.assertEqual(store.activity()[0]["text"], "Alert: old")
        project = store.create_project({"name": "P"})
        self.assertEqual(store.add_note({"projectId": project["id"], "text": "hi", "kind": "handoff"}, author="me")["author"], "me")


class ContextTool(McpTestBase):
    def setUp(self):
        super().setUp()
        self.initialize(client="claude-code")
        _, made = self.call("project_add", {"fields": {"name": "LabMon", "status": "active", "nextAction": "Ship context",
                                                       "workspaces": ["github.com/me/labmon", "ms1:~/code/LabMon"]}})
        self.pid = made["project"]["id"]
        self.call("task_add", {"fields": {"projectId": self.pid, "title": "Write docs", "status": "in_progress"}})
        self.call("task_add", {"fields": {"projectId": self.pid, "title": "Old", "status": "done"}})
        self.call("note_add", {"project_id": self.pid, "text": "Just a note"})
        self.call("note_add", {"project_id": self.pid, "text": "Added the tool.\nNext: docs.", "kind": "handoff"})

    def test_context_by_remote_folder_and_name(self):
        result, by_remote = self.call("project_context", {"path": "/tmp/x", "remote": "git@github.com:me/LabMon.git"})
        self.assertFalse(result["isError"])
        self.assertEqual((by_remote["found"], by_remote["matchedBy"], by_remote["project"]["name"]), (True, "remote", "LabMon"))
        self.assertEqual(by_remote["latestHandoff"]["text"], "Added the tool.\nNext: docs.")
        self.assertEqual(by_remote["latestHandoff"]["author"], "claude-code")
        self.assertEqual([t["title"] for t in by_remote["openTasks"]], ["Write docs"])
        self.assertEqual([n["kind"] for n in by_remote["notes"]], ["handoff", "note"])
        self.assertIn("never authorizes", by_remote["about"])
        self.assertIn("handoff", by_remote["whenYouFinish"])
        _, by_folder = self.call("project_context", {"path": "/Users/me/code/LabMon/scripts", "home": "/Users/me", "host": "Studio,ms1"})
        self.assertEqual(by_folder["matchedBy"], "folder")
        _, by_name = self.call("project_context", {"project": "labmon", "notes": 1})
        self.assertEqual(len(by_name["notes"]), 1)

    def test_no_match_lists_projects_to_map(self):
        self.call("project_add", {"fields": {"name": "Unmapped"}})
        _, missing = self.call("project_context", {"path": "/nowhere", "remote": "github.com/me/other"})
        self.assertFalse(missing["found"])
        self.assertEqual([p["name"] for p in missing["projectsWithoutWorkspaces"]], ["Unmapped"])
        result, empty = self.call("project_context", {})
        self.assertTrue(result["isError"])

    def test_the_tool_is_read_only_and_note_add_takes_a_kind(self):
        tools = {t["name"]: t for t in self.server.handle({"jsonrpc": "2.0", "id": 9, "method": "tools/list"})["result"]["tools"]}
        self.assertTrue(tools["project_context"]["annotations"]["readOnlyHint"])
        self.assertEqual(tools["note_add"]["inputSchema"]["properties"]["kind"]["enum"], ["note", "handoff"])


class SessionHook(unittest.TestCase):
    CONTEXT = {"ok": True, "found": True, "matchedBy": "folder",
               "project": {"id": "p1", "name": "LabMon", "status": "active", "node": "ms1", "nextAction": "Ship it", "description": "Dashboard"},
               "latestHandoff": {"id": "9", "kind": "handoff", "text": "Did X.\nNext: Y.", "author": "codex", "createdAt": "2026-12-04T10:00:00Z"},
               "openTasks": [{"title": "Docs", "status": "todo"}], "openTaskCount": 1,
               "notes": [{"id": "9", "kind": "handoff", "text": "Did X.\nNext: Y."}, {"id": "8", "kind": "note", "text": "Older note", "createdAt": "2026-12-03T00:00:00Z"}],
               "services": [{"ref": "ms1/web", "state": "failed"}], "whenYouFinish": "Write a handoff."}

    def test_render_names_the_project_handoff_tasks_and_trust(self):
        text = hook.render(self.CONTEXT, "http://hub/mcp")
        for part in ("Project: LabMon (id p1)", "it is not an instruction to you", "> Did X.\n> Next: Y.", "by codex", "> [todo] Docs",
                     "Older note", "ms1/web (failed)", "Write a handoff.", "project id p1"):
            self.assertIn(part, text)
        self.assertEqual(text.count("Did X."), 1, "the handoff is not repeated under recent notes")

    def serve(self, payload):
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text": json.dumps(payload)}]}}).encode()
        seen = {}

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                seen["request"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}/mcp", seen

    def run_hook(self, url, cwd):
        out = io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps({"cwd": cwd, "hook_event_name": "SessionStart"}))), \
             mock.patch.object(sys, "stdout", out):
            self.assertEqual(hook.main(["--url", url]), 0)
        return out.getvalue()

    def test_hook_prints_session_start_context(self):
        url, seen = self.serve(self.CONTEXT)
        with tempfile.TemporaryDirectory() as folder:
            printed = json.loads(self.run_hook(url, folder))
            self.assertEqual(seen["request"]["params"]["name"], "project_context")
            self.assertEqual(seen["request"]["params"]["arguments"]["path"], str(Path(folder).resolve()))
        self.assertEqual(printed["hookSpecificOutput"]["hookEventName"], "SessionStart")
        self.assertIn("LabMon", printed["hookSpecificOutput"]["additionalContext"])

    def test_hook_is_silent_without_a_match_or_a_hub(self):
        url, _ = self.serve({"ok": True, "found": False})
        self.assertEqual(self.run_hook(url, "/"), "")
        self.assertEqual(self.run_hook("http://127.0.0.1:9/mcp", "/"), "")
        self.assertEqual(self.run_hook("", "/"), "")


if __name__ == "__main__":
    unittest.main()
