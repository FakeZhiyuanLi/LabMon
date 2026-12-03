"""Last activity and sunsetting: what the hub observed about services and containers, project activity, thresholds."""
import json
from pathlib import Path
import tempfile
import unittest

from support import TAILNET, node, registry

from labmon_config import ConfigError, parse_config
from lifecycle import Lifecycle, sunset_candidates
import labmon_ops as ops
from tracker_backend import TrackerApp, TrackerStore, build_node_config, iso

DAY = 86400
NOW = 1_800_000_000.0


def snapshot(services=(), environments=(), status="online", stale=False):
    return [{"id": "alpha", "status": status, "servicesStale": stale, "environmentsStale": stale,
             "services": [{"name": n, "state": s, "subState": "running"} for n, s in services],
             "environments": [{"name": n, "state": s} for n, s in environments]}]


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.clock = [NOW]
        self.store = TrackerStore(self.temp.name, lambda: self.clock[0], node_ids={"alpha"})
        self.life = Lifecycle(self.store, lambda: self.clock[0])

    def at(self, days):
        self.clock[0] = NOW + days * DAY
        return self.clock[0]

    def test_first_seen_state_changes_and_last_running(self):
        self.life.record(snapshot([("web", "active")], [("proj-a", "Running")]), self.at(0))
        self.life.record(snapshot([("web", "active")], [("proj-a", "Running")]), self.at(5))
        web = self.life.times("service", "alpha", "web")
        self.assertEqual((web["stateSince"], web["stateSinceExact"]), (iso(NOW)[:19] + "+00:00", False))  # running since tracking began
        self.life.record(snapshot([("web", "failed")], [("proj-a", "Stopped")]), self.at(6))
        web = self.life.times("service", "alpha", "web")
        env = self.life.times("environment", "alpha", "proj-a")
        self.assertTrue(web["stateSinceExact"])
        self.assertEqual(web["lastRunningAt"], iso(NOW + 5 * DAY)[:19] + "+00:00")
        self.assertEqual(env["lastRunningAt"], iso(NOW + 5 * DAY)[:19] + "+00:00")

    def test_unreachable_or_stale_readings_change_nothing_and_the_timeline_survives_a_restart(self):
        self.life.record(snapshot([("web", "active")]), self.at(0))
        self.assertEqual(self.life.record(snapshot([("web", "failed")], status="offline"), self.at(1)), 0)
        self.assertEqual(self.life.record(snapshot([("web", "failed")], stale=True), self.at(1)), 0)
        reopened = Lifecycle(self.store)
        self.assertEqual(reopened.times("service", "alpha", "web")["stateSince"][:10], iso(NOW)[:10])
        nodes = reopened.annotate(snapshot([("web", "active")]))
        self.assertIn("firstSeen", nodes[0]["services"][0])

    def test_sunset_candidates(self):
        rules = {"quiet_days": 30, "sunset_days": 90}
        self.life.record(snapshot([("old", "active"), ("new", "inactive")], [("proj-x", "Running")]), self.at(0))
        self.life.record(snapshot([("old", "inactive"), ("new", "inactive")], [("proj-x", "Stopped")]), self.at(1))
        nodes = self.life.annotate(snapshot([("old", "inactive"), ("new", "inactive")], [("proj-x", "Stopped")]))
        projects = [{"id": "p1", "name": "Stale", "status": "active", "lastActivityAt": iso(NOW - 100 * DAY)},
                    {"id": "p2", "name": "Gone", "status": "archived", "lastActivityAt": iso(NOW - 300 * DAY)},
                    {"id": "p3", "name": "Fresh", "status": "active", "lastActivityAt": iso(NOW + 90 * DAY)}]
        found = sunset_candidates(nodes, projects, rules, NOW + 95 * DAY)
        self.assertEqual([(c["kind"], c["name"]) for c in found],
                         [("project", "Stale"), ("environment", "proj-x"), ("service", "old"), ("service", "new")])
        self.assertIn("never seen running", found[-1]["reason"])
        self.assertEqual(sunset_candidates(nodes, projects, rules, NOW + 10 * DAY)[0]["name"], "Stale")


class ProjectActivityTests(unittest.TestCase):
    def test_last_activity_comes_from_tasks_and_notes_and_archived_is_a_status(self):
        with tempfile.TemporaryDirectory() as temp:
            clock = [NOW]
            store = TrackerStore(temp, lambda: clock[0], node_ids={"alpha"})
            project = store.create_project({"name": "Lab"})
            clock[0] = NOW + 3 * DAY
            store.create_task({"projectId": project["id"], "title": "Do it"})
            self.assertEqual(store.projects()[0]["lastActivityAt"][:10], iso(NOW + 3 * DAY)[:10])
            clock[0] = NOW + 9 * DAY
            store.add_note({"projectId": project["id"], "text": "progress"})
            self.assertEqual(store.projects()[0]["lastActivityAt"][:10], iso(NOW + 9 * DAY)[:10])
            archived = store.update("project", project["id"], {"status": "archived", "revision": 1})
            self.assertEqual(archived["status"], "archived")

    def test_the_overview_carries_times_and_candidates(self):
        with tempfile.TemporaryDirectory() as temp:
            nodes = build_node_config(registry(node("alpha", 1)), TAILNET, 61208)
            app = TrackerApp(temp, node_config=nodes, fetcher=lambda url: {}, tailnet_domain=TAILNET, lifecycle={"quiet_days": 5, "sunset_days": 10})
            overview = app.overview()
            self.assertEqual((overview["lifecycle"]["sunset_days"], overview["lifecycle"]["candidates"]), (10, []))
            self.assertIn(app.record_lifecycle, app.after_poll)


class ConfigTests(unittest.TestCase):
    base = {"tailnet_domain": TAILNET, "hub_node": "hub", "node_user": "labmon"}

    def test_thresholds(self):
        self.assertEqual(parse_config(self.base, Path("/")).lifecycle_rules, {"quiet_days": 30, "sunset_days": 90})
        self.assertEqual(parse_config({**self.base, "lifecycle": {"quiet_days": 14}}, Path("/")).lifecycle_rules["quiet_days"], 14)
        for bad in ({"quiet_days": 0}, {"quiet_days": 90, "sunset_days": 30}, {"weeks": 2}, "soon"):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                parse_config({**self.base, "lifecycle": bad}, Path("/"))


class OpsTests(unittest.TestCase):
    def test_lifecycle_tool_reads_the_hub_state(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            (base / "config.json").write_text(json.dumps({"tailnet_domain": TAILNET, "hub_node": "hub", "node_user": "labmon",
                                                          "state_dir": str(base / "state"), "registry": "nodes.json"}))
            (base / "nodes.json").write_text(json.dumps(registry(node("alpha", 1))))
            ok, result = ops.run(lambda: ops.lifecycle_status(ops.Context(str(base / "config.json"))))
            self.assertTrue(ok, result)
            self.assertEqual((result["sunset_days"], result["candidates"]), (90, []))
            self.assertIn("never stops a service", result["note"])


if __name__ == "__main__":
    unittest.main()
