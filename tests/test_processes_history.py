"""The process view (names only, memory only) and the service history behind the detail panel."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from support import TAILNET, node, registry

import read_processes
from lifecycle import Lifecycle
from tracker_backend import APIError, TrackerApp, TrackerStore, build_node_config, iso, parse_processes

NOW = 1_800_000_000.0
DAY = 86400


def fake_proc(root, processes):
    (root / "stat").write_text("cpu 1 2 3 4\n")
    (root / "meminfo").write_text("MemTotal: 1000000 kB\n")
    for pid, comm, argv, ticks, rss in processes:
        folder = root / str(pid)
        folder.mkdir()
        fields = ["S"] + ["0"] * 10 + [str(ticks), "0"] + ["0"] * 4 + ["3", "0", "0", "0", str(rss)] + ["0"] * 10
        (folder / "stat").write_text(f"{pid} ({comm}) " + " ".join(fields) + "\n")
        (folder / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + (b"\0" if argv else b""))


class ReaderTests(unittest.TestCase):
    def test_linux_reads_proc_and_never_reports_arguments(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            fake_proc(root, [(10, "python3", ["/usr/bin/python3", "app.py", "--token=hunter2secret"], 100, 2000),
                             (11, "postgres", ["postgres: alice shop 10.0.0.5(5432) idle"], 5, 9000),
                             (12, "kworker/0:1", [], 0, 0)])
            ticks = iter([0, 50])  # 50 more ticks for pid 10 between the two samples

            def sleep(_):
                stat = root / "10" / "stat"
                text = stat.read_text().split()
                text[13] = str(100 + next(ticks) + 50)
                stat.write_text(" ".join(text) + "\n")
            with patch.object(read_processes.platform, "system", return_value="Linux"):  # the tests also run on macOS
                text = read_processes.collect(proc=root, sleep=sleep)
        self.assertNotIn("hunter2", text)
        self.assertNotIn("10.0.0.5", text)
        rows = [line.split("|") for line in text.splitlines() if line.startswith("proc|")]
        names = {r[2] for r in rows}
        self.assertEqual(names, {"python3", "postgres", "kworker/0:1"})
        self.assertIn("total|3", text)
        python = next(r for r in rows if r[2] == "python3")
        self.assertGreater(float(python[4]), 0)  # it used CPU between the samples

    def test_macos_ps(self):
        output = ("  101 alice  45.5  1.2  20480 R /Applications/Brave.app/Contents/MacOS/Brave Browser\n"
                  "  102 root    0.1  0.0   1024 S sshd-session: alice [priv]\n")
        run = lambda argv, **kw: subprocess.CompletedProcess(argv, 0, output, "")
        rows = read_processes.macos_processes(run)
        self.assertEqual([(r[0], r[1], r[3], r[5]) for r in rows], [(101, "Brave Browser", 45.5, 20480 * 1024), (102, "sshd-session: alice [priv]", 0.1, 1024 * 1024)])
        self.assertEqual(read_processes.program("sshd-session: alice [priv]"), "sshd-session")

    def test_busiest_unions_cpu_and_memory(self):
        rows = [(i, f"p{i}", "u", float(i), 0, 1000 - i, 1, "S") for i in range(200)]
        picked = read_processes.busiest(rows, top=5)
        self.assertEqual(len(picked), 10)
        self.assertEqual({r[0] for r in picked}, {199, 198, 197, 196, 195, 0, 1, 2, 3, 4})


class HubTests(unittest.TestCase):
    def test_parse_and_serve_from_memory_only(self):
        raw = {"amps": [{"name": "Processes", "result": f"checked_at|{iso(NOW)}\ntotal|412\nproc|10|nginx|www|12.5|1.5|1048576|4|S\nproc|bad\n"}]}
        parsed = parse_processes(raw, NOW)
        self.assertEqual((parsed["total"], len(parsed["items"]), parsed["items"][0]["name"]), (412, 1, "nginx"))
        self.assertIsNone(parse_processes({"amps": []}, NOW))
        with tempfile.TemporaryDirectory() as temp:
            nodes = build_node_config(registry(node("alpha", 1)), TAILNET, 61208)
            glances = {"cpu": {"total": 5}, "mem": {"percent": 10}, "amps": raw["amps"]}
            app = TrackerApp(temp, node_config=nodes, fetcher=lambda url: glances, tailnet_domain=TAILNET, clock=lambda: NOW)
            self.assertFalse(app.process_view("alpha")["available"])
            app.collector.collect_once()
            view = app.process_view("alpha")
            self.assertTrue(view["available"])
            self.assertEqual(view["items"][0]["name"], "nginx")
            self.assertNotIn("processes", json.dumps(app.overview()["nodes"]))  # not in the overview or the stored snapshot
            with app.store.connection() as db:
                stored = " ".join(row[0] for row in db.execute("SELECT document FROM node_latest"))
            self.assertNotIn("nginx", stored)
            with self.assertRaises(APIError):
                app.process_view("nope")


class HistoryTests(unittest.TestCase):
    def test_events_uptime_and_the_route(self):
        with tempfile.TemporaryDirectory() as temp:
            clock = [NOW]
            store = TrackerStore(temp, lambda: clock[0], node_ids={"alpha"})
            life = Lifecycle(store, lambda: clock[0])
            snap = lambda state: [{"id": "alpha", "status": "online", "servicesStale": False, "environmentsStale": True,
                                   "services": [{"name": "web", "state": state, "subState": "x"}], "environments": []}]
            for hour in range(48):
                clock[0] = NOW + hour * 3600
                life.record(snap("failed" if 10 <= hour < 13 else "active"))
            record = life.history("service", "alpha", "web", now=clock[0])
            self.assertEqual([e["state"] for e in record["events"]], ["active", "failed", "active"])
            self.assertEqual(record["uptime"]["24h"], 100.0)
            self.assertAlmostEqual(record["uptime"]["7d"], round(45 * 100 / 48, 1))
            self.assertEqual(len(record["hours"]), 48)

        with tempfile.TemporaryDirectory() as temp:
            nodes = build_node_config(registry(node("alpha", 1)), TAILNET, 61208)
            glances = {"cpu": {"total": 5}, "amps": [{"name": "Services", "result": f"checked_at|{iso(NOW)}\nWeb / API|active|running\n"}]}
            app = TrackerApp(temp, node_config=nodes, fetcher=lambda url: glances, tailnet_domain=TAILNET, clock=lambda: NOW)
            app.collector.collect_once()
            app.record_lifecycle()
            status, body = app.route("GET", "/api/history/service/alpha/Web%20%2F%20API", {})
            self.assertEqual((status, body["name"], body["current"]["state"], body["nodeName"]), (200, "Web / API", "active", "alpha"))
            for path in ("/api/history/service/alpha/missing", "/api/history/file/alpha/x", "/api/history/service/zeta/x"):
                with self.assertRaises(APIError):
                    app.route("GET", path, {})


if __name__ == "__main__":
    unittest.main()
