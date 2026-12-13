"""Temperature history, CPU clocks, thermal throttling and (opt-in) logins."""
import json
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import patch

from support import TAILNET, node, registry

import alerts
import read_facts
from tracker_backend import ClusterCollector, TrackerStore, build_node_config, iso, parse_facts

NOW = 1793245063.0
NODES = build_node_config(registry(node("alpha", 1)), TAILNET, 61208)


def raw_with_facts(lines, now=NOW, temperature=50):
    return {"cpu": {"total": 80, "cpucore": 8, "time_since_update": 5}, "mem": {"used": 1, "total": 4, "percent": 25},
            "load": {"min1": 1}, "uptime": "1:00:00", "fs": [{"mnt_point": "/", "used": 1, "size": 4, "percent": 25}],
            "network": [], "sensors": [{"label": "CPU", "unit": "C", "value": temperature}],
            "amps": [{"name": "Facts", "result": f"checked_at|{iso(now)}\n" + "\n".join(lines)}]}


class ParseTests(unittest.TestCase):
    def test_facts_become_metrics_and_lists(self):
        facts = parse_facts(raw_with_facts(["throttle|120|counter|4500", "freq|2600|5200",
                                            "session|alice|192.0.2.9|2026-12-03 04:10|pts/0", "login|bob|192.0.2.8|Wed Dec 2 22:41 - 23:05", "failed|3"]), NOW)
        self.assertEqual((facts["metrics"]["throttleCount"], facts["metrics"]["throttleMs"], facts["metrics"]["cpuFreqPercent"]), (120, 4500, 50.0))
        self.assertEqual(facts["sessions"], [{"user": "alice", "from": "192.0.2.9", "since": "2026-12-03 04:10", "terminal": "pts/0"}])
        self.assertEqual((facts["logins"][0]["user"], facts["failedLogins24h"]), ("bob", 3))
        nobody = parse_facts(raw_with_facts(["sessions|0"]), NOW)
        self.assertEqual(nobody["sessions"], [])  # shared, and nobody is logged in
        quiet = parse_facts(raw_with_facts(["throttle||none|", "freq|1800|4600"]), NOW)
        self.assertEqual((quiet["sessions"], quiet["logins"], quiet["metrics"]["throttleCount"]), (None, None, None))  # not shared
        stale = parse_facts(raw_with_facts(["freq|1|2"], now=NOW - 3600), NOW)
        self.assertEqual((stale["factsStale"], stale["metrics"]), (True, {}))

    def test_collector_turns_counters_into_per_poll_events(self):
        with tempfile.TemporaryDirectory() as temp:
            store = TrackerStore(temp, lambda: NOW, node_ids={"alpha"})
            counts = iter([100, 130, 5])  # the last one is after a reboot
            collector = ClusterCollector(store, lambda url: raw_with_facts([f"throttle|{next(counts)}|counter|1000"]), clock=lambda: NOW,
                                         node_config=NODES)
            collector.collect_once()
            self.assertIsNone(collector.snapshot()[0]["metrics"]["throttleEvents"])
            collector.collect_once()
            self.assertEqual(collector.snapshot()[0]["metrics"]["throttleEvents"], 30)
            collector.collect_once()
            self.assertEqual(collector.snapshot()[0]["metrics"]["throttleEvents"], 5)

    def test_hourly_rollups_sum_throttle_events_and_average_temperature(self):
        with tempfile.TemporaryDirectory() as temp:
            now = [NOW]
            store = TrackerStore(temp, lambda: now[0], node_ids={"alpha"})
            start = (int(NOW) // 3600) * 3600 - 3600
            for step in range(0, 3600 + 60, 60):
                store.save_history_many([("alpha", {"temperatureC": 60 if step < 1800 else 80, "throttleEvents": 2}, start + step)])
            now[0] = start + 3600 + 60
            point = store.history("alpha", "7d")["points"][0]
        self.assertEqual((point["temperatureC"], point["throttleEvents"]), (70.0, 120))


class AlertTests(unittest.TestCase):
    def rules(self, **changes):
        return {**alerts.DEFAULT_RULES, **changes}

    def test_heat_and_throttling(self):
        base = {"id": "a", "name": "a", "status": "online", "services": []}
        hot = dict(base, metrics={"temperatureC": 95, "throttleEvents": 4, "throttledSeconds": 1.5, "throttleCount": 10})
        found = alerts.conditions(self.rules(), [hot], {}, [], 0)
        self.assertIn("thermal throttling (4 times, 1.5 s", found["node:a:throttle"]["text"])
        self.assertEqual(found["node:a:hot"]["hold"], alerts.HOT_HOLD_SECONDS)
        amd = dict(base, metrics={"temperatureC": 93, "cpuFreqPercent": 60, "cpuPercent": 90})  # no counter: infer
        self.assertIn("likely thermal throttling", alerts.conditions(self.rules(), [amd], {}, [], 0)["node:a:throttle"]["text"])
        idle = dict(base, metrics={"temperatureC": 93, "cpuFreqPercent": 30, "cpuPercent": 5})  # idle clocks are low anyway
        self.assertNotIn("node:a:throttle", alerts.conditions(self.rules(), [idle], {}, [], 0))
        mac = dict(base, metrics={"cpuSpeedLimitPercent": 70})
        self.assertIn("70% CPU speed", alerts.conditions(self.rules(), [mac], {}, [], 0)["node:a:throttle"]["text"])
        self.assertEqual(alerts.conditions(self.rules(throttling=False, temperature_c=None), [hot], {}, [], 0), {})

    def test_logins_alert_only_when_turned_on(self):
        watched = {"id": "a", "name": "a", "status": "online", "metrics": {}, "services": [], "failedLogins24h": 40,
                   "sessions": [{"user": "alice", "from": "192.0.2.9", "since": "04:10", "terminal": "pts/0"}]}
        self.assertEqual(alerts.conditions(self.rules(), [watched], {}, [], 0), {})
        found = alerts.conditions(self.rules(ssh_logins=True, failed_logins=20), [watched], {}, [], 0)
        self.assertTrue(any("alice from 192.0.2.9 is logged in to a" == v["text"].split(" (")[0] for v in found.values()))
        self.assertIn("40 failed SSH logins", found["node:a:failed-logins"]["text"])
        alerts.parse_alerts({"rules": {"ssh_logins": True, "failed_logins": 10, "temperature_c": 85, "throttling": False}})
        with self.assertRaises(alerts.AlertConfigError):
            alerts.parse_alerts({"rules": {"temperature_c": 500}})


class ReaderTests(unittest.TestCase):
    WHO = "alice    pts/0        2026-12-03 04:10 (192.0.2.9)\nbob      tty2         2026-10-06 22:16\n"
    LAST = ("carol    pts/3        192.0.2.7        Sat Nov 21 20:14 - 22:27  (02:13)\n"
            "reboot   system boot  7.2.11-200.fc44  Mon Nov 30 01:53   still running\n"
            "dave     tty2         Tue Oct  6 22:16   still logged in\n\nwtmp begins Mon Oct  5 10:00:00 2026\n")

    def runner(self, argv, **kwargs):
        name = Path(argv[0]).name
        # Commands this fake system does not know (e.g. a Pi's vcgencmd) print nothing.
        out = {"who": self.WHO, "last": self.LAST, "journalctl": "Failed password for x\nInvalid user y\n"}.get(name, "")
        return types.SimpleNamespace(returncode=0, stdout=out)

    def test_sessions_logins_and_failed_logins(self):
        # A Linux system with utmp, so `who` is the answer (CI containers have no /run/utmp).
        with patch("read_facts.find_command", side_effect=lambda name: "/usr/bin/" + name), patch("platform.system", return_value="Linux"), \
                patch("read_facts.has_utmp", return_value=True):
            self.assertEqual(read_facts.sessions(self.runner), [("alice", "192.0.2.9", "2026-12-03 04:10", "pts/0"), ("bob", "local", "2026-10-06 22:16", "tty2")])
            self.assertEqual(read_facts.logins(self.runner), [("carol", "192.0.2.7", "Sat Nov 21 20:14 - 22:27 (02:13)"), ("dave", "local", "Tue Oct 6 22:16 still logged in")])
            self.assertEqual(read_facts.failed_logins(self.runner), 2)
            unreadable = lambda argv, **kw: types.SimpleNamespace(returncode=0, stdout="")  # not in adm/systemd-journal
            self.assertIsNone(read_facts.failed_logins(unreadable))

    def test_throttle_and_clocks_from_sysfs_and_opt_in_lists(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for index, (package, count, ms) in enumerate([("0", 7, 300), ("0", 7, 300), ("1", 5, 100)]):
                cpu = root / f"cpu{index}"
                (cpu / "thermal_throttle").mkdir(parents=True)
                (cpu / "topology").mkdir()
                (cpu / "cpufreq").mkdir()
                (cpu / "topology/physical_package_id").write_text(package)
                (cpu / "thermal_throttle/package_throttle_count").write_text(str(count))
                (cpu / "thermal_throttle/package_throttle_total_time_ms").write_text(str(ms))
                (cpu / "cpufreq/scaling_cur_freq").write_text("2000000")
                (cpu / "cpufreq/cpuinfo_max_freq").write_text("4000000")
            self.assertEqual(read_facts.linux_throttle(root), (12, 400))  # per package, not per core
            self.assertEqual(read_facts.linux_freq(root), (2000, 4000))
            config = root / "services.json"
            config.write_text(json.dumps({"services": [], "facts": {"sessions": True}}))
            with patch("read_facts.find_command", side_effect=lambda name: "/usr/bin/" + name), patch("platform.system", return_value="Linux"), \
                    patch("read_facts.has_utmp", return_value=True):
                text = read_facts.collect(str(config), runner=self.runner, cpu_root=root)
                private = read_facts.collect(str(root / "missing.json"), runner=self.runner, cpu_root=root)
        self.assertIn("throttle|12|counter|400", text)
        self.assertIn("session|alice|192.0.2.9|2026-12-03 04:10|pts/0", text)
        self.assertNotIn("login|", text)  # logins were not turned on
        self.assertNotIn("session|", private)  # nothing personal without opting in


if __name__ == "__main__":
    unittest.main()
