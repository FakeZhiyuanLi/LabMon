"""Alerts, tailnet devices, TCP/TLS checks, long history, project services, backup and the new tools."""
import io
import contextlib
import json
import os
from pathlib import Path
import socket
import tarfile
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch

from support import TAILNET, node, registry

import alerts
from alerts import AlertConfigError, AlertStore, Notifier, conditions, describe_targets, parse_alerts
from dashboard_spec import SpecError, default_spec, validate
from dashboard_store import DashboardError, DashboardStore
import health_checks
from labmon_config import ConfigError, OwnerUnknown, draft_config, draft_local_config, parse_config
import labmon_ops as ops
import mcp_server
import prepare_node
import read_services
from tailnet_devices import TailnetDevices, parse_status
from tracker_backend import APIError, ClusterCollector, TrackerStore, build_node_config, iso

NOW = 1793245063.0
NODES = build_node_config(registry(node("alpha", 1), node("beta", 2)), TAILNET, 61208)
TOKEN = "123456789:" + "A" * 35


def glances(disk=30, services="Web|active|running", checked=NOW):
    return {"cpu": {"total": 20, "cpucore": 4, "time_since_update": 5}, "mem": {"used": 1, "total": 4, "percent": 25},
            "load": {"min1": 0.5}, "uptime": "1 day, 1:00:00",
            "fs": [{"mnt_point": "/", "used": disk, "size": 100, "percent": disk}],
            "network": [{"interface_name": "eth0", "bytes_recv_rate_per_sec": 10, "bytes_sent_rate_per_sec": 5, "time_since_update": 5}],
            "sensors": [], "amps": [{"name": "Services", "result": f"checked_at|{iso(checked)}\n{services}"}]}


class AlertTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = TrackerStore(self.temp.name, lambda: NOW, node_ids={"alpha", "beta"})
        self.alerts = AlertStore(self.store)

    def test_config_validation_and_secret_free_description(self):
        config = parse_alerts({"rules": {"disk_percent": 85, "memory_percent": None}, "notify": [
            {"type": "ntfy", "url": "https://ntfy.sh/secret-topic"}, {"type": "telegram", "bot_token": TOKEN, "chat_id": 42}]})
        self.assertEqual((config.rules["disk_percent"], config.rules["memory_percent"]), (85, None))
        shown = json.dumps(describe_targets(config))
        self.assertNotIn("secret-topic", shown)
        self.assertNotIn(TOKEN, shown)
        for bad in ({"rules": {"disk_percent": 101}}, {"rules": {"unknown": 1}}, {"notify": [{"type": "email"}]},
                    {"notify": [{"type": "telegram", "bot_token": "nope", "chat_id": 1}]},
                    {"notify": [{"type": "webhook", "url": "ftp://example.com/"}]}, {"repeat_hours": -1}):
            with self.subTest(bad=bad), self.assertRaises(AlertConfigError):
                parse_alerts(bad)
        with self.assertRaises(ConfigError):
            parse_config({"tailnet_domain": TAILNET, "hub_node": "hub", "node_user": "ops", "alerts": {"enabled": "yes"}}, Path("/tmp"))

    def test_conditions_cover_nodes_services_checks_certificates_and_keys(self):
        nodes = [{"id": "alpha", "name": "alpha", "status": "online", "metrics": {"diskPercent": 95, "memoryPercent": 50},
                  "services": [{"name": "web", "state": "failed"}, {"name": "tool", "state": "unavailable", "subState": "readiness"}]},
                 {"id": "beta", "name": "beta", "status": "offline", "metrics": {}, "services": []}]
        checks = {"http://alpha:80/": {"status": "down", "error": "timeout"}, "tls://alpha:443": {"status": "up", "certificateDaysLeft": 3}}
        devices = [{"name": "phone", "keyExpiry": iso(NOW + 2 * 86400)}, {"name": "server", "keyExpiry": None}]
        found = conditions(dict(alerts.DEFAULT_RULES), nodes, checks, devices, NOW)
        self.assertEqual(set(found), {"node:alpha:disk", "node:alpha:service:web", "node:beta:down", "check:http://alpha:80/",
                                      "tls:tls://alpha:443", "tailnet:phone:key"})
        self.assertEqual(found["node:beta:down"]["hold"], 300)

    def test_alerts_wait_fire_once_resolve_and_log_activity(self):
        rule = {"x": {"severity": "problem", "text": "Disk on alpha is 95% full", "hold": 120}}
        self.assertEqual(self.alerts.evaluate(rule, NOW), [])  # waiting
        self.assertEqual(self.alerts.listing()["pending"][0]["key"], "x")
        fired = self.alerts.evaluate(rule, NOW + 121)
        self.assertEqual([e["status"] for e in fired], ["firing"])
        self.assertEqual(self.alerts.evaluate(rule, NOW + 200), [])  # no repeat by default
        self.assertEqual(self.alerts.evaluate(rule, NOW + 4000, repeat_hours=1)[0]["text"], "Disk on alpha is 95% full (still)")
        resolved = self.alerts.evaluate({}, NOW + 4100)
        self.assertEqual([e["status"] for e in resolved], ["resolved"])
        self.assertEqual(self.alerts.listing()["resolved"][0]["key"], "x")
        texts = [a["text"] for a in self.store.activity()]
        self.assertIn("Alert: Disk on alpha is 95% full", texts)
        self.assertIn("Resolved: Disk on alpha is 95% full", texts)
        self.assertEqual(self.alerts.evaluate({"y": {**rule["x"], "hold": 60}}, NOW + 5000), [])
        self.assertEqual(self.alerts.evaluate({}, NOW + 5010), [])  # cleared before firing: nothing to announce
        self.assertEqual(self.alerts.listing()["pending"], [])

    def test_notifications_go_to_every_target_and_errors_hide_secrets(self):
        config = parse_alerts({"notify": [{"type": "ntfy", "url": "https://ntfy.example/topic", "token": "tk_1"},
                                          {"type": "webhook", "url": "https://hooks.example/x"},
                                          {"type": "telegram", "bot_token": TOKEN, "chat_id": "42"}]})
        posted = []
        with patch("alerts._post", side_effect=lambda url, body, headers: posted.append((url, body, headers))):
            for target in config.targets:
                alerts.send(target, {"status": "firing", "severity": "problem", "text": "alpha is not reporting", "key": "k", "at": "now", "hub": "hub"})
        self.assertEqual(posted[0][2]["Authorization"], "Bearer tk_1")
        self.assertEqual(posted[0][2]["Priority"], "high")
        self.assertEqual(json.loads(posted[1][1])["text"], "alpha is not reporting")
        self.assertTrue(posted[2][0].startswith("https://api.telegram.org/bot"))

        def failing(target, event):
            raise OSError("connection refused to " + target.get("url", ""))
        results = Notifier(config.targets, sender=failing).test("hub")
        self.assertFalse(any(r["ok"] for r in results))
        self.assertNotIn("topic", json.dumps(results))

    def test_a_storm_becomes_one_digest_and_stale_events_are_dropped(self):
        sent = []
        notifier = Notifier([{"type": "webhook", "url": "https://hooks.example/x"}], sender=lambda t, e: sent.append(e))
        event = lambda key, status: {"status": status, "severity": "problem", "text": f"{key} is not reporting", "key": key, "at": "now"}
        for n in range(40):  # a rack switch fails
            notifier._queue(event(f"node:n{n}:down", "firing"))
        notifier._queue(event("node:n0:down", "resolved"))  # back before anyone was told: never mentioned
        notifier.deliver(notifier.take(wait=False))
        self.assertEqual(len(sent), 1)
        self.assertTrue(sent[0]["text"].startswith("39 alerts (39 firing)"))
        self.assertIn("and 27 more on the dashboard", sent[0]["text"])
        self.assertEqual(len(sent[0]["events"]), 39)
        notifier._queue(event("node:n1:down", "resolved"))  # a few at a time go out one by one
        notifier.deliver(notifier.take(wait=False))
        self.assertEqual(sent[-1]["status"], "resolved")
        self.assertNotIn("events", sent[-1])

    def test_a_failed_message_is_tried_again_and_merged_with_newer_events(self):
        down = {"up": False}
        sent = []

        def flaky(target, event):  # the phone's target is unreachable until the network comes back
            if target["type"] == "ntfy" and not down["up"]:
                raise OSError("network is unreachable")
            sent.append((target["type"], event))
        notifier = Notifier([{"type": "ntfy", "url": "https://ntfy.example/t"}, {"type": "webhook", "url": "https://hooks.example/x"}],
                            sender=flaky)
        event = lambda key, status, text=None: {"status": status, "severity": "problem", "text": text or f"{key} is not reporting",
                                                "key": key, "at": "now"}
        notifier._queue(event("node:a:down", "firing"))
        notifier.deliver(notifier.take(wait=False), now=NOW)
        self.assertEqual([t for t, _ in sent], ["webhook"])  # the working target is not held back
        self.assertFalse(notifier.last_delivery["ok"])
        self.assertEqual(notifier.last_delivery["retrying"], 1)
        self.assertEqual(notifier.next_retry(), NOW + alerts.RETRY_SECONDS[0])
        notifier.deliver([], now=NOW + 10)  # not due yet: nothing is sent
        self.assertEqual(len(sent), 1)
        notifier.deliver([], now=NOW + alerts.RETRY_SECONDS[0])  # due, but still down
        self.assertEqual(len(sent), 1)
        retry_at = notifier.next_retry()
        self.assertEqual(retry_at, NOW + alerts.RETRY_SECONDS[0] + alerts.RETRY_SECONDS[1])
        notifier.deliver([event("node:b:down", "firing")], now=NOW + 35)  # goes along with a new event: no try used up
        self.assertEqual(notifier.retrying[0]["node:a:down"][1:], (2, retry_at))
        notifier.deliver([event("node:b:down", "resolved")], now=NOW + 36)  # back before ntfy heard: the resolve says so
        self.assertEqual(notifier.retrying[0]["node:b:down"][0]["text"], "node:b:down is not reporting" + alerts.NOT_SENT)
        down["up"] = True
        for n in range(3):  # more alerts before the retry: the waiting one joins them in one digest, only for ntfy
            notifier._queue(event(f"node:n{n}:down", "firing"))
        notifier.deliver(notifier.take(wait=False), now=NOW + 40)
        ntfy = [e for t, e in sent if t == "ntfy"]
        self.assertEqual(len(ntfy), 1)
        self.assertTrue(ntfy[0]["text"].startswith("5 alerts (4 firing, 1 resolved)"))
        self.assertIn("node:a:down is not reporting", ntfy[0]["text"])
        self.assertIn("Resolved: node:b:down is not reporting (its alert could not be sent when it fired)", ntfy[0]["text"])
        self.assertEqual([e["key"] for t, e in sent if t == "webhook"][3:], [f"node:n{n}:down" for n in range(3)])
        self.assertIsNone(notifier.next_retry())
        self.assertTrue(notifier.last_delivery["ok"])
        notifier.deliver([], now=retry_at)  # nothing left to retry
        self.assertEqual(len([t for t, _ in sent if t == "ntfy"]), 1)

    def test_a_resolve_replaces_a_firing_message_that_never_got_through(self):
        sent, fails = [], {"left": 99}

        def flaky(target, event):
            if fails["left"]:
                fails["left"] -= 1
                raise OSError("timed out")
            sent.append(event)
        notifier = Notifier([{"type": "ntfy", "url": "https://ntfy.example/t"}], sender=flaky)
        firing = {"status": "firing", "severity": "problem", "text": "Disk on alpha is 95% full", "key": "node:a:disk", "at": "now"}
        resolved = {**firing, "status": "resolved"}
        notifier.deliver([firing], now=NOW)
        notifier.deliver([], now=NOW + 30)  # the retry fails too
        fails["left"] = 0
        notifier.deliver([resolved], now=NOW + 60)  # it resolved while its firing message was waiting
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["status"], "resolved")
        self.assertEqual(sent[0]["text"], "Disk on alpha is 95% full (its alert could not be sent when it fired)")
        self.assertIsNone(notifier.next_retry())
        notifier.deliver([], now=NOW + 3600)  # no stale "firing" after "resolved"
        self.assertEqual(len(sent), 1)

    def test_a_message_is_given_up_after_its_retries_and_the_resolve_says_so(self):
        sent, fails = [], {"left": 99}

        def flaky(target, event):
            if fails["left"]:
                fails["left"] -= 1
                raise OSError("timed out")
            sent.append(event)
        notifier = Notifier([{"type": "telegram", "bot_token": TOKEN, "chat_id": "42"}], sender=flaky)
        firing = {"status": "firing", "severity": "problem", "text": "alpha is not reporting", "key": "node:a:down", "at": "now"}
        now = NOW
        notifier.deliver([firing], now=now)
        with contextlib.redirect_stderr(io.StringIO()) as log:
            while notifier.next_retry() is not None:
                now = notifier.next_retry()
                notifier.deliver([], now=now)
        self.assertEqual(now - NOW, sum(alerts.RETRY_SECONDS))  # tried again over 10 minutes, then given up
        self.assertIn("gave up on an alert to telegram after 5 tries", log.getvalue())
        self.assertNotIn(TOKEN, log.getvalue())
        self.assertEqual(sent, [])
        fails["left"] = 0
        notifier.deliver([{**firing, "status": "resolved"}], now=now + 3600)
        self.assertEqual(sent[0]["text"], "alpha is not reporting (its alert could not be sent when it fired)")
        notifier.deliver([firing], now=now + 7200)  # it comes back and is told normally
        notifier.deliver([{**firing, "status": "resolved"}], now=now + 7300)
        self.assertEqual(sent[-1]["text"], "alpha is not reporting")

    def test_a_failed_resolve_is_tried_again(self):
        calls = []

        def flaky(target, event):
            calls.append(event["status"])
            if len(calls) == 2:
                raise OSError("timed out")
        notifier = Notifier([{"type": "webhook", "url": "https://hooks.example/x"}], sender=flaky)
        firing = {"status": "firing", "severity": "warn", "text": "CPU of alpha is at 95 °C", "key": "node:a:hot", "at": "now"}
        notifier.deliver([firing], now=NOW)
        notifier.deliver([{**firing, "status": "resolved"}], now=NOW + 300)
        notifier.deliver([], now=NOW + 330)
        self.assertEqual(calls, ["firing", "resolved", "resolved"])
        self.assertIsNone(notifier.next_retry())

    def test_a_rejected_message_is_not_tried_again(self):
        sent, status = [], {"code": 401}

        def rejecting(target, event):
            if status["code"]:
                raise alerts.SendRejected(status["code"])
            sent.append(event)
        notifier = Notifier([{"type": "telegram", "bot_token": TOKEN, "chat_id": "42"}], sender=rejecting)
        firing = {"status": "firing", "severity": "problem", "text": "alpha is not reporting", "key": "node:a:down", "at": "now"}
        with contextlib.redirect_stderr(io.StringIO()) as log:
            notifier.deliver([firing], now=NOW)  # a wrong chat ID: another try would fail the same way
        self.assertIsNone(notifier.next_retry())
        self.assertEqual(notifier.last_delivery["error"], "telegram: HTTP 401")
        self.assertIn("gave up on an alert to telegram after 1 try", log.getvalue())
        self.assertNotIn(TOKEN, log.getvalue())
        status["code"] = 0  # the chat ID was fixed
        notifier.deliver([{**firing, "status": "resolved"}], now=NOW + 60)
        self.assertEqual(sent[0]["text"], "alpha is not reporting" + alerts.NOT_SENT)
        for code in (429, 408, 503):  # rate limited, timed out or down: worth another try
            status["code"] = code
            with contextlib.redirect_stderr(io.StringIO()):
                notifier.deliver([firing], now=NOW + 120)
            self.assertEqual(notifier.next_retry(), NOW + 120 + alerts.RETRY_SECONDS[0])
            notifier.retrying[0].clear()

    def test_the_sending_thread_wakes_up_when_a_retry_is_due(self):
        notifier = Notifier([{"type": "webhook", "url": "https://hooks.example/x"}], sender=lambda t, e: None, batch_seconds=0)
        firing = {"status": "firing", "severity": "problem", "text": "alpha is not reporting", "key": "node:a:down", "at": "now"}
        taken = []

        def take_in_thread():
            thread = threading.Thread(target=lambda: taken.append(notifier.take()), daemon=True)
            thread.start()
            thread.join(5)
            self.assertFalse(thread.is_alive(), "take() did not wake up")
        notifier.retrying[0][firing["key"]] = (firing, 1, time.time() - 1)  # already due: returns at once
        take_in_thread()
        self.assertEqual(taken, [[]])
        notifier.retrying[0][firing["key"]] = (firing, 1, time.time() + 0.2)  # due soon: waits for it, not for an event
        started = time.monotonic()
        take_in_thread()
        self.assertEqual(taken, [[], []])
        self.assertGreaterEqual(time.monotonic() - started, 0.15)
        notifier.retrying[0][firing["key"]] = (firing, 1, time.time() + 3600)  # due much later: a new event wakes it
        thread = threading.Thread(target=lambda: taken.append(notifier.take()), daemon=True)
        thread.start()
        time.sleep(0.1)
        with notifier.ready:
            notifier._queue(firing)
            notifier.ready.notify()
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(taken[-1], [firing])

    def test_holds_restart_after_the_hub_was_not_watching(self):
        engine = alerts.AlertEngine(parse_alerts({}), self.store, notifier=Notifier([]))
        rule = {"x": {"severity": "problem", "text": "beta is not reporting", "hold": 300}}
        self.assertEqual(self.alerts.evaluate(rule, NOW), [])
        self.assertTrue(engine._watching_gap(NOW + 15))  # the hub just started: holds start now
        for step in range(2, 6):  # then polls every 15 s
            self.assertFalse(engine._watching_gap(NOW + 15 * step))
        self.assertTrue(engine._watching_gap(NOW + 60 + 8 * 3600))  # asleep all night
        self.assertEqual(self.alerts.evaluate(rule, NOW + 60 + 8 * 3600, restart_holds=True), [])  # not "300 s passed"
        self.assertEqual(self.alerts.evaluate(rule, NOW + 60 + 8 * 3600 + 301)[0]["status"], "firing")


class TailnetTests(unittest.TestCase):
    STATUS = {"Self": {"HostName": "hub", "DNSName": "hub.example-tailnet.ts.net.", "OS": "linux", "UserID": 1, "TailscaleIPs": ["192.0.2.10"]},
              "Peer": {"a": {"HostName": "alpha", "DNSName": "alpha.example-tailnet.ts.net.", "Online": False, "LastSeen": "2026-01-01T00:00:00Z",
                             "KeyExpiry": "2026-02-01T00:00:00Z", "UserID": 1, "TailscaleIPs": ["192.0.2.1"], "ExitNodeOption": True},
                       "b": {"HostName": "ci", "DNSName": "ci.example-tailnet.ts.net.", "Online": True, "Tags": ["tag:ci"],
                             "LastSeen": "0001-01-01T00:00:00Z", "TailscaleIPs": ["192.0.2.9"]}},
              "User": {"1": {"LoginName": "owner@example.com"}}}

    def test_parse_status_keeps_only_display_fields(self):
        devices = parse_status(self.STATUS, {"192.0.2.1"})
        self.assertEqual([d["name"] for d in devices], ["hub", "ci", "alpha"])  # self, then online, then offline
        alpha = devices[2]
        self.assertEqual((alpha["monitored"], alpha["offersExitNode"], alpha["owner"], alpha["online"]), (True, True, "owner@example.com", False))
        self.assertIsNone(devices[1]["lastSeen"])
        self.assertEqual((devices[1]["owner"], devices[1]["tags"]), ("", ["tag:ci"]))

    def test_status_is_cached_and_failures_keep_the_last_list(self):
        calls, clock = [], [0.0]

        def runner(argv, **kwargs):
            calls.append(argv)
            return types.SimpleNamespace(returncode=0 if len(calls) == 1 else 1, stdout=json.dumps(self.STATUS), stderr="")
        view = TailnetDevices("/usr/bin/tailscale", runner=runner, clock=lambda: clock[0])
        self.assertEqual(len(view.devices()), 3)
        self.assertEqual(len(view.devices()), 3)
        self.assertEqual(len(calls), 1)
        clock[0] = 61
        self.assertEqual(len(view.devices()), 3)
        self.assertEqual(view.view()["error"], "ValueError")


class CheckTests(unittest.TestCase):
    def test_tcp_check_and_spec_rules(self):
        with socket.socket() as server:
            server.bind(("127.0.0.1", 0))
            server.listen(1)
            port = server.getsockname()[1]
            result = health_checks.probe(f"tcp://127.0.0.1:{port}")
        self.assertEqual((result["status"], result["httpStatus"]), ("up", None))
        self.assertEqual(health_checks.probe(f"tcp://127.0.0.1:{port}")["status"], "down")
        spec = default_spec()
        spec["pages"][0]["widgets"].append({"type": "http-check", "checks": [{"label": "DB", "url": "tcp://alpha:5432"},
                                                                              {"label": "TLS", "url": "tls://alpha:443"}]})
        validate(spec, check_hosts={"alpha"})
        for url, extra in (("tcp://alpha", {}), ("tcp://alpha:5432/path", {}), ("tcp://alpha:5432", {"expect": 200}), ("ssh://alpha:22", {})):
            bad = default_spec()
            bad["pages"][0]["widgets"].append({"type": "http-check", "checks": [{"label": "X", "url": url, **extra}]})
            with self.subTest(url=url), self.assertRaises(SpecError):
                validate(bad, check_hosts={"alpha"})


class HistoryAndSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = [NOW]
        self.store = TrackerStore(self.temp.name, lambda: self.now[0], node_ids={"alpha", "beta"})

    def test_finished_hours_roll_up_for_long_ranges(self):
        start = (int(NOW) // 3600) * 3600 - 3 * 3600
        for step in range(0, 3 * 3600 + 60, 60):
            self.store.save_history_many([("alpha", {"cpuPercent": 10 if step < 3600 else 30}, start + step)])
        self.now[0] = start + 3 * 3600 + 60
        week = self.store.history("alpha", "7d")
        self.assertTrue(week["hourly"])
        self.assertEqual([p["cpuPercent"] for p in week["points"]], [10, 30, 30])
        self.assertLessEqual(len(self.store.history("alpha", "24h")["points"]), 720)
        with self.assertRaises(APIError):
            self.store.history("alpha", "1y")

    def test_day_range_is_bucketed_in_sql(self):
        for step in range(0, 86400, 15):
            self.store.save_history_many([("alpha", {"cpuPercent": 1}, NOW - 86400 + step)])
        points = self.store.history("alpha", "24h")["points"]
        self.assertLessEqual(len(points), 721)
        self.assertEqual(points[-1]["at"], iso(NOW - 15))

    def test_collector_stores_snapshots_and_check_uptime_is_counted(self):
        collector = ClusterCollector(self.store, lambda url: glances(disk=95), lambda: NOW, node_config=NODES)
        collector.collect_once()
        latest = self.store.latest()
        self.assertEqual(set(latest), {"alpha", "beta"})
        self.assertEqual(latest["alpha"]["metrics"]["diskPercent"], 95)
        for status in ("up", "up", "up", "down"):
            self.store.record_checks({"http://alpha/": {"status": status}, "http://x/": {"status": "blocked"}}, NOW)
        self.assertEqual(self.store.check_uptime(NOW)["http://alpha/"]["24h"], 75.0)
        self.assertNotIn("http://x/", self.store.check_uptime(NOW))
        self.assertEqual(self.store.latest_checks()["http://alpha/"]["status"], "down")


class ProjectAndProposalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = TrackerStore(self.temp.name, lambda: NOW, node_ids={"alpha"})

    def test_services_are_validated_and_link_changes_name_the_author(self):
        project = self.store.create_project({"name": "Web", "links": [{"label": "Site", "url": "https://good.example/"}]}, author="alice@example.com")
        updated = self.store.update("project", project["id"], {"revision": 1, "services": ["alpha/nginx.service"],
                                                                 "links": [{"label": "Site", "url": "https://evil.example/login"}]}, author="agent")
        self.assertEqual(updated["services"], ["alpha/nginx.service"])
        text = self.store.activity()[0]["text"]
        self.assertIn("(by agent)", text)
        self.assertIn("added link https://evil.example/login", text)
        self.assertIn("removed link https://good.example/", text)
        for bad in (["beta/web"], ["unassigned/web"], ["alpha"], ["alpha/x"] * 2, "alpha/web"):
            with self.subTest(bad=bad), self.assertRaises(APIError):
                self.store.update("project", project["id"], {"revision": 2, "services": bad})

    def test_open_proposals_are_capped(self):
        dashboard = DashboardStore(self.store)
        with patch("dashboard_store.MAX_OPEN_PROPOSALS", 2):
            dashboard.propose(default_spec())
            dashboard.propose(default_spec())
            with self.assertRaises(DashboardError) as caught:
                dashboard.propose(default_spec())
        self.assertEqual(caught.exception.code, "too_many_proposals")


class OpsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.config = base / "config.json"
        self.config.write_text(json.dumps({"tailnet_domain": TAILNET, "hub_node": "hub", "node_user": "labmon", "bind": "127.0.0.1",
                                           "state_dir": str(base / "state"), "registry": "nodes.json",
                                           "alerts": {"notify": [{"type": "webhook", "url": "https://hooks.example/secret"}]}}))
        (base / "nodes.json").write_text(json.dumps(registry(node("alpha", 1), node("beta", 2))))
        self.ctx = ops.Context(self.config, "tester")

    def test_status_tools_read_the_stored_snapshot(self):
        ClusterCollector(self.ctx.store, lambda url: glances(services="Web|failed|failed", checked=time.time()), node_config=NODES).collect_once()
        rows = {r["id"]: r for r in ops.nodes_status(self.ctx)["nodes"]}
        self.assertEqual((rows["alpha"]["status"], rows["alpha"]["failedServices"]), ("online", ["Web"]))
        self.assertEqual(ops.node_detail(self.ctx, "beta")["node"]["id"], "beta")
        with self.assertRaises(ops.OpError):
            ops.node_detail(self.ctx, "gamma")
        listed = ops.alerts_list(self.ctx)
        self.assertNotIn("secret", json.dumps(listed))

    def test_status_counts_running_environments_like_the_dashboard(self):
        # Incus reports "Running", Podman "running"; a stale entry is unknown on the dashboard, not running.
        environments = [{"state": "Running"}, {"state": "running"}, {"state": "Up 2 hours (running)"}, {"state": "Stopped"},
                        {"state": "exited"}, {"state": None}, {"state": "Running", "stale": True}]
        snapshot = {"id": "alpha", "name": "alpha", "status": "online", "environments": environments}
        with patch.object(self.ctx.store, "latest", return_value={"alpha": snapshot}), patch("labmon_ops._age", return_value=1):
            rows = {r["id"]: r for r in ops.nodes_status(self.ctx)["nodes"]}
        self.assertEqual(rows["alpha"]["environments"], {"running": 3, "total": 7})

    def test_status_reports_a_sleeping_node_as_asleep_like_the_dashboard(self):
        base = Path(self.temp.name)
        (base / "nodes.json").write_text(json.dumps(registry(node("alpha", 1, offline_alert=False), node("beta", 2))))
        ctx = ops.Context(self.config, "tester")
        nodes = build_node_config(registry(node("alpha", 1, offline_alert=False), node("beta", 2)), TAILNET, 61208)
        ClusterCollector(ctx.store, lambda url: glances(checked=time.time()), node_config=nodes, clock=lambda: time.time() - 600).collect_once()
        rows = {r["id"]: r for r in ops.nodes_status(ctx)["nodes"]}
        self.assertEqual((rows["alpha"]["status"], rows["alpha"]["offlineAlert"]), ("asleep", False))
        self.assertEqual(rows["beta"]["status"], "stale")
        self.assertNotIn("offlineAlert", rows["beta"])
        # A down alert that fires (for an offline_alert in minutes, say) makes it a real outage again.
        AlertStore(ctx.store).evaluate({"node:alpha:down": {"severity": "problem", "text": "alpha is not reporting", "hold": 0}}, time.time())
        self.assertEqual({r["id"]: r for r in ops.nodes_status(ctx)["nodes"]}["alpha"]["status"], "stale")

    def test_backup_is_private_and_complete_and_export_has_projects(self):
        self.ctx.store.create_project({"name": "Keep me"})
        target = Path(self.temp.name) / "out.tar.gz"
        result = ops.backup(self.ctx, str(target))
        self.assertEqual(os.stat(target).st_mode & 0o777, 0o600)
        with tarfile.open(target) as archive:
            names = {Path(n).name for n in archive.getnames()}
        self.assertTrue({"tracker.sqlite3", "config.json", "nodes.json", "MANIFEST.json"} <= names)
        self.assertEqual(result["backup"], str(target))
        with self.assertRaises(ops.OpError):
            ops.backup(self.ctx, str(target))  # never overwrites
        self.assertEqual(ops.export(self.ctx)["projects"][0]["name"], "Keep me")

    def test_new_tools_are_read_only_and_offered_to_readers(self):
        names = {t["name"] for t in mcp_server.TOOLS if t["_role"] == "read"}
        self.assertTrue({"nodes_status", "node_detail", "node_history", "checks_status", "alerts_list", "tailnet_devices"} <= names)
        server = mcp_server.Server(self.config, role="read")
        listed = {t["name"] for t in server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]}
        self.assertIn("nodes_status", listed)

    def test_mcp_config_names_the_hub(self):
        self.assertIn(f"hub.{TAILNET}", ops.mcp_config(self.ctx)["over_ssh"]["claude_code"])


class SetupTests(unittest.TestCase):
    def test_draft_config_from_tailscale_status(self):
        status = {"MagicDNSSuffix": TAILNET, "Self": {"DNSName": f"hub.{TAILNET}.", "UserID": 7}, "User": {"7": {"LoginName": "me@example.com"}}}
        document = draft_config(status, "ops")
        self.assertEqual((document["hub_node"], document["tailnet_domain"], document["access"]), ("hub", TAILNET, {"users": {"me@example.com": "write"}}))
        tagged_status = {**status, "Self": {**status["Self"], "Tags": ["tag:server"]}}
        with self.assertRaises(OwnerUnknown):  # a tagged machine acts for no user: never start it open
            draft_config(tagged_status, "ops")
        self.assertEqual(draft_config(tagged_status, "ops", owner="me@example.com")["access"], {"users": {"me@example.com": "write"}})
        with self.assertRaises(ConfigError):
            draft_config({"Self": {}}, "ops")

    def test_headscale_logins_without_a_domain_are_accepted(self):
        status = {"MagicDNSSuffix": "hs.example.org", "Self": {"DNSName": "hub.hs.example.org.", "UserID": 1}, "User": {"1": {"LoginName": "alice"}}}
        self.assertEqual(draft_config(status, "ops")["access"], {"users": {"alice": "write"}})
        for bad in ("tagged-devices", "has space", ""):
            with self.assertRaises(ConfigError):
                parse_config({"tailnet_domain": TAILNET, "hub_node": "hub", "node_user": "ops", "access": {"users": {bad: "write"}}}, Path("/"))

    def test_a_hub_without_tailscale(self):
        document = draft_local_config("ops", "My-Box.local")
        config = parse_config(document, Path("/"))
        self.assertEqual((config.bind, config.tailnet_domain, config.hub_node, config.hub_hostname), ("127.0.0.1", "", "my-box", "localhost"))
        self.assertEqual(document["access"], {"users": {"local": "write"}})
        lan = parse_config({"hub_node": "hub", "node_user": "ops", "bind": "192.168.1.10"}, Path("/"))
        self.assertEqual((lan.hub_hostname, lan.node_hostname("nas")), ("192.168.1.10", "nas"))
        with self.assertRaises(ConfigError):  # the tailnet domain is still needed when the hub binds to Tailscale
            parse_config({"hub_node": "hub", "node_user": "ops"}, Path("/"))
        with self.assertRaisesRegex(ConfigError, "public address"):
            parse_config({"hub_node": "hub", "node_user": "ops", "bind": "8.8.8.8"}, Path("/"))

    def test_service_suggestions_skip_base_units(self):
        outputs = {
            ("list-units",): "nginx.service loaded active running nginx\nsystemd-journald.service loaded active running J\ndbus.service loaded active running D\n",
            ("--user",): "syncthing.service loaded active running S\n",
            ("ps",): "web\n", ("jlist",): json.dumps([{"name": "api"}])}

        def runner(argv, **kwargs):
            key = ("--user",) if "--user" in argv else ("list-units",) if "list-units" in argv else ("ps",) if "ps" in argv else ("jlist",)
            return types.SimpleNamespace(returncode=0, stdout=outputs[key])
        with patch("read_services.find_command", side_effect=lambda name: "/usr/bin/" + name):
            found = read_services.suggest(runner)["services"]
        self.assertEqual(found, [{"type": "systemd", "unit": "nginx.service", "label": "nginx"},
                                 {"type": "systemd", "unit": "syncthing.service", "label": "syncthing", "scope": "user"},
                                 {"type": "docker", "container": "*", "label": "Docker"}, {"type": "pm2", "app": "api", "label": "api"}])

    def test_the_owners_own_login_key_is_never_removed_or_restricted_by_default(self):
        # The bundle carries the owner's public key. Where it was already authorized (their own login),
        # remove-key and restrict-key must leave it alone, or uninstalling would lock the owner out.
        from support import PUBKEY
        enrollment = {"coordinator_pubkey": PUBKEY}
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            (home / ".ssh").mkdir()
            keys = home / ".ssh/authorized_keys"
            original = "ssh-ed25519 AAAAother me\n" + PUBKEY + "\n"
            keys.write_text(original)
            with patch.object(prepare_node, "HOME", home):
                removed = prepare_node.remove_key(enrollment)
                self.assertEqual((removed["removed"], removed["kept"]), (0, 1))
                self.assertIn("--login-key", removed["note"])
                refused = prepare_node.restrict_existing_key(enrollment)
                self.assertFalse(refused["ok"])
                self.assertIn("--login-key", refused["error"])
                self.assertEqual(keys.read_text(), original)
                # Only when the owner says so.
                self.assertEqual(prepare_node.restrict_existing_key(enrollment, login_key=True)["key"], "restricted")
                self.assertEqual(prepare_node.restrict_existing_key(enrollment)["key"], "already restricted")
                self.assertTrue(keys.read_text().splitlines()[1].startswith('restrict,command="cat '))
                keys.write_text(original)
                self.assertEqual(prepare_node.remove_key(enrollment, login_key=True)["removed"], 1)
                self.assertEqual(keys.read_text(), "ssh-ed25519 AAAAother me\n")

    def test_remove_key_takes_away_the_line_labmon_added(self):
        from support import PUBKEY
        enrollment = {"coordinator_pubkey": PUBKEY}
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            (home / ".ssh").mkdir()
            keys = home / ".ssh/authorized_keys"
            keys.write_text("ssh-ed25519 AAAAother me\n")
            with patch.object(prepare_node, "HOME", home):
                self.assertEqual(prepare_node.install_authorized_key(enrollment), "added")
                self.assertEqual(prepare_node.remove_key(enrollment), {"ok": True, "removed": 1})
                self.assertEqual(keys.read_text(), "ssh-ed25519 AAAAother me\n")
                # Both lines present: the enrollment line goes, the login line stays.
                keys.write_text(PUBKEY + "\n" + prepare_node.restricted_key_line(PUBKEY) + "\n")
                result = prepare_node.remove_key(enrollment)
                self.assertEqual((result["removed"], result["kept"]), (1, 1))
                self.assertEqual(keys.read_text(), PUBKEY + "\n")


if __name__ == "__main__":
    unittest.main()
