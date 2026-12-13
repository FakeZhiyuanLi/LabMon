"""LabMon's Settings page: safe changes with backups and live apply, locked fields, its own health, and the HTTP routes."""
import base64
import json
import os
from pathlib import Path
import stat
import tempfile
import time
import unittest
from unittest.mock import patch

from support import TAILNET, node, registry

import test_remote_access as remote
from labmon_config import load_config
import serve
from hub_settings import SettingsError, SettingsService, describe_changes, merge_changes, schema, ssh_fingerprint
from tracker_backend import TrackerApp, build_node_config

NODES = build_node_config(registry(node("alpha", 1)), TAILNET, 61208)
SECRET_TOPIC = "https://ntfy.sh/secret-topic-123"


class SettingsServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.path = base / "config.json"
        self.document = {"tailnet_domain": TAILNET, "hub_node": "hub", "node_user": "labmon", "bind": "127.0.0.1",
                         "state_dir": str(base / "state"), "registry": "nodes.json", "access": {"users": {remote.ALICE: "write"}},
                         "alerts": {"notify": [{"type": "ntfy", "url": SECRET_TOPIC}]}}
        self.path.write_text(json.dumps(self.document))
        os.chmod(self.path, 0o600)
        (base / "nodes.json").write_text(json.dumps(registry(node("alpha", 1))))
        # As serve.py does: the running hub gets the config's alert settings, targets included.
        self.app = TrackerApp(base / "state", node_config=NODES, fetcher=lambda url: {}, tailnet_domain=TAILNET,
                              alerts=load_config(self.path).alerts)
        self.service = SettingsService(self.app, self.path)

    def save(self, changes, revision=None):
        return self.service.update({"changes": changes, "revision": revision or self.service.view()["revision"]}, author=remote.ALICE)

    def test_view_hides_secrets_and_logins_from_readers(self):
        shown = json.dumps(self.service.view(role="write"))
        self.assertNotIn("secret-topic", shown)
        self.assertIn(remote.ALICE, shown)
        reader = self.service.view(role="read")
        self.assertEqual(reader["locked"]["access"]["users"], [])
        self.assertEqual(reader["locked"]["access"]["counts"], {"write": 1})
        self.assertFalse(reader["canEdit"])
        self.assertEqual(reader["locked"]["notify"], [{"type": "ntfy", "to": "ntfy.sh"}])

    def test_a_save_backs_up_writes_privately_applies_live_and_is_recorded(self):
        result = self.save({"poll_seconds": 30, "check_hosts": ["Example.org"], "alerts": {"rules": {"disk_percent": 85, "memory_percent": 90}}})
        self.assertEqual(sorted(result["changed"]), ["alerts.rules.disk_percent 90 → 85", "alerts.rules.memory_percent off → 90",
                                                     "check_hosts none → example.org", "poll_seconds 15 → 30"])
        written = json.loads(self.path.read_text())
        self.assertEqual(written["alerts"]["notify"], [{"type": "ntfy", "url": SECRET_TOPIC}])  # untouched
        self.assertEqual(written["alerts"]["rules"], {"disk_percent": 85, "memory_percent": 90})  # defaults are not pinned
        self.assertEqual(written["access"], {"users": {remote.ALICE: "write"}})
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        backup = self.path.with_name(result["backup"])
        self.assertEqual(json.loads(backup.read_text()), self.document)
        self.assertEqual(stat.S_IMODE(backup.stat().st_mode), 0o600)
        self.assertEqual((self.app.collector.poll_seconds, self.app.alert_config.rules["disk_percent"]), (30, 85))
        self.assertIn("example.org", self.app.checks.allowed_hosts)
        self.assertEqual(len(self.app.alert_config.targets), 1)  # targets survive a rules change
        self.assertIn("Settings changed (by alice@example.com)", self.app.store.activity()[0]["text"])
        self.assertEqual(self.save({"poll_seconds": 30})["changed"], [])  # nothing to do, no new backup

    def test_locked_fields_stale_revisions_and_bad_values_are_refused(self):
        for changes in ({"access": {"users": {"mallory@example.com": "write"}}}, {"alerts": {"notify": []}}, {"bind": "0.0.0.0"},
                        {"public_mcp": {"base_url": "https://x.example", "port": 9000}}):
            with self.subTest(changes=changes), self.assertRaises(SettingsError) as caught:
                self.save(changes)
            self.assertEqual(caught.exception.code, "locked_field")
        with self.assertRaises(SettingsError) as caught:
            self.save({"poll_seconds": 30}, revision="0" * 16)
        self.assertEqual(caught.exception.code, "revision_conflict")
        for bad in ({"poll_seconds": 2}, {"history_days": 0}, {"check_hosts": ["not a host"]}, {"alerts": {"rules": {"disk_percent": 101}}},
                    {"alerts": {"rules": {"made_up": 1}}}):
            with self.subTest(bad=bad), self.assertRaises(SettingsError) as caught:
                self.save(bad)
            self.assertEqual(caught.exception.code, "invalid_setting")
        self.assertEqual(json.loads(self.path.read_text()), self.document)  # nothing was written

    def test_a_hand_edit_of_a_locked_field_asks_for_a_restart(self):
        edited = {**self.document, "port": 9999}
        self.path.write_text(json.dumps(edited))
        self.assertEqual(self.service.view()["restartNeeded"], ["port"])

    def test_backups_are_capped(self):
        for seconds in range(15, 28):
            self.save({"poll_seconds": seconds + 1})
            self.service.clock = (lambda s=seconds: 1_800_000_000 + s)  # a new backup name each time
        self.assertEqual(len(list(self.path.parent.glob("config.json.bak-*"))), 10)

    def test_health_reports_the_basics(self):
        health = self.service.health()
        titles = [c["title"] for c in health["checks"]]
        self.assertIn("Waiting for the first poll", titles)
        self.assertIn("No backup found", titles)
        self.assertEqual(health["level"], "warn")
        self.app.collector.last_cycle = {"finishedAt": self.service.clock(), "seconds": 0.4, "error": None}
        self.assertIn("Polling on schedule", [c["title"] for c in self.service.health()["checks"]])
        self.app.collector.due = {self.app.node_config[0]["id"]: time.monotonic() - 3 * self.app.collector.poll_seconds}
        late = [c for c in self.service.health()["checks"] if c["title"] == "Nodes read late"]
        self.assertEqual(len(late), 1)
        self.assertIn(self.app.node_config[0]["id"], late[0]["detail"])
        self.app.collector.due = {}
        os.chmod(self.path, 0o644)
        self.assertIn("The config file is readable by others", [c["title"] for c in self.service.health()["checks"]])
        self.assertEqual(self.service.summary()["level"], "warn")

    def test_health_says_how_many_alerts_wait_to_be_sent_again(self):
        self.app.alerts.notifier.last_delivery = {"at": self.service.clock(), "ok": False, "error": "ntfy: OSError", "retrying": 2}
        failed = [c for c in self.service.health()["checks"] if c["title"] == "The last notification failed"]
        self.assertEqual(failed[0]["detail"], "ntfy: OSError · 2 alerts waiting to be sent again")
        # Another target's retry got through, but this one's are still waiting.
        self.app.alerts.notifier.last_delivery = {"at": self.service.clock(), "ok": True, "error": "", "retrying": 1}
        on = [c for c in self.service.health()["checks"] if c["title"] == "Alerts on"]
        self.assertEqual(on[0]["level"], "warn")
        self.assertTrue(on[0]["detail"].endswith(" · 1 alert waiting to be sent again"))

    def test_test_notifications_are_rate_limited(self):
        sent = []
        self.app.alerts.notifier.sender = lambda target, event: sent.append(target["type"])
        self.assertTrue(self.service.test_notification()["allOk"])
        with self.assertRaises(SettingsError) as caught:
            self.service.test_notification()
        self.assertEqual(caught.exception.code, "too_soon")
        self.assertEqual(sent, ["ntfy"])


class HelperTests(unittest.TestCase):
    def test_merge_keeps_other_alert_settings_and_describes_changes(self):
        merged = merge_changes({"alerts": {"notify": ["x"], "rules": {"disk_percent": 80}}}, {"alerts": {"enabled": False}})
        self.assertEqual(merged["alerts"], {"notify": ["x"], "rules": {"disk_percent": 80}, "enabled": False})
        self.assertEqual(describe_changes({"a": {"b": True}, "c": []}, {"a": {"b": False}, "c": ["x"]}), ["a.b on → off", "c none → x"])
        rules = {r["name"]: r for r in schema()["rules"]}
        self.assertEqual((rules["memory_percent"]["suggested"], rules["disk_percent"]["suggested"]), (90, 90))
        self.assertEqual(rules["throttling"]["type"], "bool")

    def test_ssh_fingerprint_matches_ssh_keygen_format(self):
        with tempfile.TemporaryDirectory() as temp:
            pub = Path(temp) / "k.pub"
            blob = b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" + bytes(range(32))
            pub.write_text("ssh-ed25519 " + base64.b64encode(blob).decode() + " test\n")
            self.assertTrue(ssh_fingerprint(pub).startswith("SHA256:"))
            self.assertIsNone(ssh_fingerprint(Path(temp) / "missing.pub"))


class SettingsHTTPTests(unittest.TestCase):
    start = remote.RemoteAccessTests.start
    request = remote.RemoteAccessTests.request

    def test_readers_view_writers_change_and_writes_need_the_origin(self):
        self.start({remote.ALICE: "write", remote.BOB: "read"})
        status, view, _ = self.request("GET", "/api/settings")
        self.assertEqual((status, view["canEdit"]), (200, True))
        origin = {"Origin": f"http://127.0.0.1:{self.port}"}
        body = {"changes": {"history_days": 30}, "revision": view["revision"]}
        self.assertEqual(self.request("PATCH", "/api/settings", body)[0], 403)  # no Origin: refused
        status, asked, _ = self.request("PATCH", "/api/settings", body, origin)  # less history deletes data: ask first
        self.assertEqual((status, asked["error"]["code"]), (400, "confirm_needed"))
        self.assertIn("cannot be brought back", asked["error"]["message"])
        status, result, _ = self.request("PATCH", "/api/settings", {**body, "confirm": True}, origin)
        self.assertEqual((status, result["changed"]), (200, ["history_days 90 → 30"]))
        self.assertEqual(self.request("GET", "/api/overview")[1]["hub"]["level"] in {"ok", "warn", "problem", "unknown"}, True)
        self.caller = remote.Identity(remote.BOB)
        status, view, _ = self.request("GET", "/api/settings")
        self.assertEqual((status, view["canEdit"], view["locked"]["access"]["users"]), (200, False, []))
        _, fresh, _ = self.request("GET", "/api/settings")
        self.assertEqual(self.request("PATCH", "/api/settings", {"changes": {"history_days": 60}, "revision": fresh["revision"]}, origin)[0], 403)
        self.assertEqual(self.request("POST", "/api/settings/test-notification", {}, origin)[0], 403)

    def test_an_open_hub_takes_settings_changes_only_from_the_hub_itself(self):
        self.start({})  # no access policy: nobody is identified
        origin = {"Origin": f"http://127.0.0.1:{self.port}"}
        _, view, _ = self.request("GET", "/api/settings")
        body = {"changes": {"alerts": {"enabled": False}}, "revision": view["revision"]}
        with patch.object(serve.OverviewHandler, "_from_hub_machine", return_value=False):
            status, refused, _ = self.request("PATCH", "/api/settings", body, origin)
            self.assertEqual(status, 403)
            self.assertIn("only from the hub machine", refused["error"]["message"])
            self.assertEqual(self.request("POST", "/api/projects", {"name": "Still open"}, origin)[0], 201)
        self.assertEqual(self.request("PATCH", "/api/settings", body, origin)[0], 200)
        self.assertEqual(self.request("GET", "/api/overview")[1]["viewer"]["scope"], "tailnet")


if __name__ == "__main__":
    unittest.main()
