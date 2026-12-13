"""The poll loop: each node on its own schedule, one bounded reader pool, checks on their own timer, fewer writes."""
import json
import math
import os
from pathlib import Path
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from support import ROOT, TAILNET, node, registry

import tracker_backend
from lifecycle import COUNT_WRITE_SECONDS, Lifecycle
from tracker_backend import (LATEST_WRITE_SECONDS, MAX_NODE_READS, NODE_DEADLINE_SECONDS, MAX_PENDING_POLLS, ClusterCollector, CollectorSilent, TrackerApp,
                             TrackerStore, build_node_config, fetch_glances, iso)
from test_tracker_backend import NODES, sample

HOUR = 3600
NOW = 1793245063.0
H = math.floor(NOW / HOUR) * HOUR  # the start of NOW's hour


def wait_until(condition, seconds=5):
    deadline = time.monotonic() + seconds
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.02)
    return condition()


class HungCollectorTests(unittest.TestCase):
    def test_a_collector_that_accepts_but_says_nothing_is_silent(self):
        with socket.socket() as server:
            server.bind(("127.0.0.1", 0))
            server.listen(1)  # the kernel accepts the connection; nobody answers
            url = f"http://127.0.0.1:{server.getsockname()[1]}/api/4/all"
            started = time.monotonic()
            with self.assertRaises(CollectorSilent):
                tracker_backend.fetch_fixed_json(url, (url,), deadline_seconds=0.5)
            self.assertLess(time.monotonic() - started, 3)

    def test_a_hung_collector_is_asked_for_one_plugin_only_and_reads_as_a_timeout(self):
        seen = []

        def fake(url, allowed, deadline_seconds=None):
            seen.append(url)
            raise CollectorSilent("nothing")
        with patch("tracker_backend.fetch_fixed_json", side_effect=fake), self.assertRaises(CollectorSilent):
            fetch_glances(NODES[0]["collector_url"], NODES)
        self.assertEqual([url.rsplit("/", 1)[-1] for url in seen], ["all", "cpu"])  # cpu silent too: hung
        with tempfile.TemporaryDirectory() as temp:
            collector = ClusterCollector(TrackerStore(temp, node_ids={"alpha", "beta"}), lambda url: (_ for _ in ()).throw(CollectorSilent()),
                                         node_config=NODES)
            collector.collect_once()
            self.assertEqual({n["error"] for n in collector.snapshot()}, {"timeout"})

    def test_a_slow_all_does_not_take_a_live_node_offline(self):
        payload = sample()

        def fake(url, allowed, deadline_seconds=None):
            name = url.rsplit("/", 1)[-1]
            if name == "all":
                raise CollectorSilent("still refreshing")
            return payload[name]
        with patch("tracker_backend.fetch_fixed_json", side_effect=fake):
            result = fetch_glances(NODES[0]["collector_url"], NODES)
        self.assertEqual(result["_sourceMode"], "plugins")
        self.assertEqual(result["_missingSources"], [])

    def test_a_real_collector_slow_on_all_but_quick_on_plugins_stays_online(self):
        import http.server
        payload = sample()

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                name = self.path.rsplit("/", 1)[-1]
                if name == "all":
                    time.sleep(1.5)  # Glances answers /all only when its refresh is done
                body = json.dumps(payload.get(name, {})).encode()
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except OSError:
                    pass

            def log_message(self, *args):
                pass
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{server.server_address[1]}/api/4/all"
            config = [{"id": "slow", "url": url}]
            with patch("tracker_backend.COLLECTOR_DEADLINE_SECONDS", 0.5), patch("tracker_backend.NODE_DEADLINE_SECONDS", 3):
                started = time.monotonic()
                result = fetch_glances(url, config)
                self.assertLess(time.monotonic() - started, 3)
            self.assertEqual(result["_sourceMode"], "plugins")
            self.assertEqual(result["cpu"], payload["cpu"])
        finally:
            server.shutdown()
            server.server_close()

    def test_the_plugin_fallback_starts_no_threads(self):
        threads = set()
        payload = sample()

        def fake(url, allowed, deadline_seconds=None):
            threads.add(threading.current_thread().name)
            name = url.rsplit("/", 1)[-1]
            if name == "all":
                raise ValueError("Collector returned HTTP 500")
            return payload[name]
        with patch("tracker_backend.fetch_fixed_json", side_effect=fake):
            result = fetch_glances(NODES[0]["collector_url"], NODES)
        self.assertEqual(result["_sourceMode"], "plugins")
        self.assertEqual(threads, {threading.current_thread().name})


class SchedulingTests(unittest.TestCase):
    def test_a_slow_node_delays_only_itself_and_checks_keep_their_own_timer(self):
        calls, release, checks = {"alpha": 0, "beta": 0}, threading.Event(), []

        def fetch(url):
            name = "alpha" if "192.0.2.1:" in url else "beta"
            calls[name] += 1
            if name == "beta" and calls["beta"] > 1:
                release.wait(10)  # beta hangs from its second read on
            return sample(time.time())
        with tempfile.TemporaryDirectory() as temp:
            store = TrackerStore(temp, node_ids={"alpha", "beta"})
            collector = ClusterCollector(store, fetch, poll_seconds=0.2, node_config=NODES)
            collector.after_cycle = lambda: checks.append(time.monotonic())
            collector.start()
            try:
                self.assertTrue(wait_until(lambda: calls["alpha"] >= 8 and len(checks) >= 2))
                self.assertEqual(calls["beta"], 2)  # still in its second read, and not queued again
                self.assertGreaterEqual(len(store.history("alpha", "1h")["points"]), 4)  # stored while beta hangs
                self.assertIn(collector.last_cycle["slowest"], (None, "alpha"))  # beta has not finished yet
            finally:
                release.set()
                collector.stop()

    def test_one_bounded_pool_serves_every_poll(self):
        many = build_node_config(registry(*[node(f"n{index}", index) for index in range(1, MAX_NODE_READS + 9)]), TAILNET, 61208)
        busy, peak, lock, full = [0], [0], threading.Lock(), threading.Event()

        def fetch(url):
            with lock:
                busy[0] += 1
                peak[0] = max(peak[0], busy[0])
                if busy[0] >= MAX_NODE_READS:
                    full.set()
            full.wait(5)  # hold every reader until the pool is full (or it never fills)
            with lock:
                busy[0] -= 1
            return sample(time.time())
        with tempfile.TemporaryDirectory() as temp:
            collector = ClusterCollector(TrackerStore(temp, node_ids={c["id"] for c in many}), fetch, node_config=many)
            collector.collect_once()
            pool = collector.pool
            collector.collect_once()
            self.assertIs(collector.pool, pool)
            self.assertEqual(peak[0], MAX_NODE_READS)
            self.assertLessEqual(len(collector.pool._threads), MAX_NODE_READS)
            self.assertTrue(all(n["status"] == "online" for n in collector.snapshot()))
            collector.stop()


class StopTests(unittest.TestCase):
    def test_stopping_writes_the_counts_and_points_kept_in_memory(self):
        with tempfile.TemporaryDirectory() as temp:
            app = TrackerApp(temp, node_config=NODES, fetcher=lambda url: sample(time.time()), poll_seconds=60)
            app.collector.after_cycle = None
            now = time.time()
            app.store.record_checks({"http://alpha/": {"status": "up", "httpStatus": 200, "error": None, "checkedAt": iso(now)}}, now)
            app.lifecycle.record([{"id": "alpha", "status": "online", "servicesStale": False, "environmentsStale": False,
                                   "services": [{"name": "web", "state": "active", "subState": "running"}], "environments": []}], now)
            app.collector.start()
            self.assertTrue(app.collector.first_poll.wait(5))
            with app.collector.lock:
                app.collector.pending.append(("alpha", {"cpuPercent": 1.0}, now + 1))
            app.collector.stop()
            again = TrackerStore(temp, node_ids={"alpha", "beta"})
            self.assertEqual(again.check_uptime(now)["http://alpha/"]["24h"], 100.0)
            self.assertEqual(Lifecycle(again).history("service", "alpha", "web", now)["uptime"]["24h"], 100.0)
            self.assertIn(iso(now + 1), [p["at"] for p in again.history("alpha", "1h")["points"]])

    def test_service_times_are_written_even_when_the_check_counts_fail(self):
        with tempfile.TemporaryDirectory() as temp:
            app = TrackerApp(temp, node_config=NODES, fetcher=lambda url: sample(time.time()), poll_seconds=60)
            now = time.time()
            app.lifecycle.record([{"id": "alpha", "status": "online", "servicesStale": False, "environmentsStale": False,
                                   "services": [{"name": "web", "state": "active", "subState": "running"}], "environments": []}], now)
            with patch.object(app.store, "flush_counts", side_effect=sqlite3.OperationalError("database is locked")):
                app.flush()
            again = TrackerStore(temp, node_ids={"alpha", "beta"})
            self.assertEqual(Lifecycle(again).history("service", "alpha", "web", now)["uptime"]["24h"], 100.0)

    def test_stopping_waits_for_a_running_round_of_checks_before_writing(self):
        with tempfile.TemporaryDirectory() as temp:
            order, release = [], threading.Event()
            collector = ClusterCollector(TrackerStore(temp, node_ids={"alpha", "beta"}), lambda url: sample(time.time()),
                                         poll_seconds=60, node_config=NODES)

            def checks():
                order.append("checks started")
                release.wait(5)
                order.append("checks done")
            collector.after_cycle = checks
            collector.after_stop = lambda: order.append("written")
            collector.start()
            self.assertTrue(wait_until(lambda: order == ["checks started"]))
            threading.Timer(0.3, release.set).start()
            collector.stop()
            self.assertEqual(order, ["checks started", "checks done", "written"])


DRIVER = """
import sys, time
sys.path.insert(0, sys.argv[1])
import serve
make_server = serve.make_server

def counted(*args, **kwargs):  # a check result whose hourly count the hub keeps in memory until it stops
    server = make_server(*args, **kwargs)
    server.app.store.record_checks({"http://probe.test/": {"status": "up", "httpStatus": 200, "error": None}}, time.time())
    return server

serve.make_server, serve.tailscale_binary = counted, lambda: None
raise SystemExit(serve.main(["--config", sys.argv[2]]))
"""


class SigtermTests(unittest.TestCase):
    def test_sigterm_from_systemd_or_launchd_writes_the_counts_kept_in_memory(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
                port = probe.getsockname()[1]
            (base / "nodes.json").write_text(json.dumps(registry()))
            (base / "config.json").write_text(json.dumps({"tailnet_domain": TAILNET, "hub_node": "hub", "bind": "127.0.0.1", "port": port,
                                                          "state_dir": str(base / "state"), "node_user": "labmon",
                                                          "registry": str(base / "nodes.json")}))
            hub = subprocess.Popen([sys.executable, "-c", DRIVER, str(ROOT / "scripts"), str(base / "config.json")],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env={**os.environ, "PYTHONUNBUFFERED": "1"})
            try:
                line = hub.stdout.readline()
                while line and not line.startswith("LabMon listening"):
                    line = hub.stdout.readline()
                self.assertTrue(line, hub.stderr.read() if hub.poll() is not None else "no listening line")
                database = base / "state" / "tracker.sqlite3"
                with sqlite3.connect(database) as db:
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM check_hourly").fetchone()[0], 0)  # still in memory
                hub.send_signal(signal.SIGTERM)
                self.assertEqual(hub.wait(30), 0)
            finally:
                if hub.poll() is None:
                    hub.kill()
                    hub.wait()
                hub.stdout.close()
                hub.stderr.close()
            with sqlite3.connect(database) as db:
                self.assertEqual(db.execute("SELECT url, up, total FROM check_hourly").fetchall(), [("http://probe.test/", 1, 1)])


class LateNodeTests(unittest.TestCase):
    def test_nodes_more_than_an_interval_overdue_are_named(self):
        with tempfile.TemporaryDirectory() as temp:
            collector = ClusterCollector(TrackerStore(temp, node_ids={"alpha", "beta"}), lambda url: sample(), poll_seconds=15, node_config=NODES)
            now = time.monotonic()
            collector.due = {"alpha": now - 16, "beta": now - 5}
            self.assertEqual(collector.late_nodes(), ["alpha"])

    def test_a_read_that_began_on_time_is_late_only_past_its_deadline(self):
        with tempfile.TemporaryDirectory() as temp:
            collector = ClusterCollector(TrackerStore(temp, node_ids={"alpha", "beta"}), lambda url: sample(), poll_seconds=5, node_config=NODES)
            now = time.monotonic()
            # alpha's read of a dead node began on time and runs to the deadline, longer than the interval: not late.
            collector.due = {"alpha": now - NODE_DEADLINE_SECONDS, "beta": now - 7}
            collector.read_started = {"alpha": now - NODE_DEADLINE_SECONDS + 0.1, "beta": now - 1}
            self.assertEqual(collector.late_nodes(), ["beta"])  # beta's read began 6 s late
            # A read still running an interval past its deadline is a hung reader.
            collector.due = {"alpha": now - NODE_DEADLINE_SECONDS - 6}
            collector.read_started = {"alpha": now - NODE_DEADLINE_SECONDS - 6}
            self.assertEqual(collector.late_nodes(), ["alpha"])


class FewerWritesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = [H + 10]
        self.store = TrackerStore(self.temp.name, lambda: self.now[0], node_ids={"alpha", "beta"})

    def stored(self):
        """What `labmon` and the MCP tools read: a second store on the same file, without the hub's memory."""
        return TrackerStore(self.temp.name, lambda: self.now[0], node_ids={"alpha", "beta"})

    def test_snapshots_are_stored_when_they_change_or_once_a_minute(self):
        failing = [False]

        def fetch(url):
            if failing[0] and "192.0.2.2:" in url:
                raise ConnectionRefusedError()
            return sample(self.now[0])
        collector = ClusterCollector(self.store, fetch, lambda: self.now[0], node_config=NODES)
        collector.collect_once()
        self.assertEqual(self.stored().latest()["alpha"]["storedAt"], iso(H + 10))
        self.now[0] += 15
        collector.collect_once()
        self.assertEqual(self.stored().latest()["alpha"]["storedAt"], iso(H + 10))  # nothing changed
        self.assertEqual(len(self.store.history("alpha", "1h")["points"]), 2)  # history still gets every point
        failing[0] = True
        self.now[0] += 15
        collector.collect_once()
        latest = self.stored().latest()
        self.assertEqual((latest["beta"]["status"], latest["beta"]["storedAt"]), ("stale", iso(H + 40)))  # a change: at once
        self.assertEqual(latest["alpha"]["storedAt"], iso(H + 10))
        self.now[0] += LATEST_WRITE_SECONDS
        collector.collect_once()
        self.assertEqual(self.stored().latest()["alpha"]["storedAt"], iso(H + 40 + LATEST_WRITE_SECONDS))

    def test_a_pool_health_change_is_stored_at_once(self):
        # Integration seam: the readers group added storage health to the snapshot that polling throttles.
        health = ["ok"]

        def fetch(url):
            raw = sample(self.now[0])
            raw["amps"].append({"name": "Storage", "result": f"checked_at|{iso(self.now[0])}\npool|zfs|tank|{health[0]}|\ndrive|sda|Disk|passed|35"})
            return raw
        collector = ClusterCollector(self.store, fetch, lambda: self.now[0], node_config=NODES)
        collector.collect_once()
        self.now[0] += 15
        collector.collect_once()
        self.assertEqual(self.stored().latest()["alpha"]["storedAt"], iso(H + 10))  # nothing changed
        health[0] = "degraded"
        self.now[0] += 15
        collector.collect_once()
        latest = self.stored().latest()["alpha"]
        self.assertEqual((latest["storedAt"], latest["storage"]["pools"][0]["health"]), (iso(H + 40), "degraded"))

    def test_a_tag_change_is_stored_at_once(self):
        # Integration seam: the ui group's registry tags reach `labmon nodes` and the MCP tools without the minute's wait.
        collector = ClusterCollector(self.store, lambda url: sample(self.now[0]), lambda: self.now[0], node_config=NODES)
        collector.collect_once()
        collector.replace_nodes([{**config, "tags": ["rack-a"]} if config["id"] == "alpha" else config for config in NODES])
        self.now[0] += 15
        collector.collect_once()
        latest = self.stored().latest()
        self.assertEqual((latest["alpha"]["storedAt"], latest["alpha"]["tags"]), (iso(H + 25), ["rack-a"]))
        self.assertEqual(latest["beta"]["storedAt"], iso(H + 10))

    def test_with_slow_polls_unchanged_snapshots_stay_fresh_for_the_cli(self):
        for poll, written in ((30, [False, True]), (45, [True, True]), (80, [True, True])):
            with self.subTest(poll=poll), tempfile.TemporaryDirectory() as temp:
                store = TrackerStore(temp, lambda: self.now[0], node_ids={"alpha", "beta"})
                self.now[0] = H + 10
                collector = ClusterCollector(store, lambda url: sample(self.now[0]), lambda: self.now[0], poll_seconds=poll, node_config=NODES)
                collector.collect_once()
                stored = H + 10
                for again in written:
                    self.now[0] += poll
                    collector.collect_once()
                    stored = self.now[0] if again else stored
                    self.assertEqual(store.latest()["alpha"]["storedAt"], iso(stored))
                    # what the CLI sees just before the next read is stored stays under its 90 s
                    self.assertLess(self.now[0] + poll - stored, tracker_backend.STALE_SECONDS)

    def test_the_running_loop_stores_each_read_soon_and_keeps_snapshots_fresh(self):
        # The real loop, with every limit scaled down 30 times: 90 s -> 3 s, polls of 51 and 60 s -> 1.7 and 2 s.
        scale = 30
        for poll in (51, 60):
            with self.subTest(poll=poll), tempfile.TemporaryDirectory() as temp, \
                    patch.multiple(tracker_backend, STALE_SECONDS=90 / scale, LATEST_WRITE_SECONDS=60 / scale,
                                   LATEST_MARGIN_SECONDS=15 / scale, STORE_DELAY_SECONDS=2 / scale):
                store = TrackerStore(temp, node_ids={"alpha", "beta"})
                reads = []

                def fetch(url):
                    time.sleep(0.03)
                    reads.append(time.time())
                    return sample(time.time())
                collector = ClusterCollector(store, fetch, poll_seconds=poll / scale, node_config=NODES)
                collector.start()
                try:
                    worst, lag, until = 0.0, 0.0, time.time() + 3.2 * poll / scale
                    while time.time() < until:
                        latest = store.latest().get("alpha")
                        if latest:
                            worst = max(worst, time.time() - tracker_backend.parse_time(latest["lastSuccess"]))
                            points = store.history("alpha", "1h")["points"]
                            newest = tracker_backend.parse_time(points[-1]["at"]) if points else 0
                            lag = max(lag, max([r for r in reads if r < time.time() - 0.3] or [0]) - newest)
                        time.sleep(0.02)
                finally:
                    collector.stop()
                self.assertGreater(len(reads), 4)
                self.assertLess(worst, tracker_backend.STALE_SECONDS)  # never stale for `labmon nodes`
                self.assertLess(lag, 0.3)  # each point is in the database soon after its read, not an interval later

    def test_points_wait_in_memory_while_the_database_fails_but_not_without_limit(self):
        collector = ClusterCollector(self.store, lambda url: sample(self.now[0]), lambda: self.now[0], node_config=NODES)
        with patch.object(self.store, "save_history_many", side_effect=OSError("disk full")):
            for _ in range(MAX_PENDING_POLLS + 5):
                self.now[0] += 15
                with self.assertRaises(OSError):
                    collector.collect_once()
        self.assertEqual(len(collector.pending), MAX_PENDING_POLLS * len(NODES))
        self.now[0] += 15
        collector.collect_once()
        self.assertEqual(collector.pending, [])
        self.assertEqual(len(self.store.history("alpha", "1h")["points"]), MAX_PENDING_POLLS + 1)

    def test_check_results_are_stored_on_change_and_counts_in_batches(self):
        def up(at):
            return {"status": "up", "httpStatus": 200, "latencyMs": 1.0, "error": None, "checkedAt": iso(at)}
        url, other = "http://alpha/", "tcp://alpha:22"
        self.store.record_checks({url: up(H + 10), other: up(H + 10)}, H + 10)
        self.store.record_checks({url: up(H + 25), other: up(H + 25)}, H + 25)
        self.assertEqual(self.stored().latest_checks()[url]["checkedAt"], iso(H + 10))  # the same result
        self.store.record_checks({url: {**up(H + 40), "status": "down", "error": "timeout"}}, H + 40)
        latest = self.stored().latest_checks()
        self.assertEqual(latest[url]["status"], "down")
        self.assertNotIn(other, latest)  # no longer checked
        self.assertEqual(self.store.check_uptime(H + 40)[url]["24h"], 66.67)  # counts not yet written are included
        self.assertEqual(self.stored().check_uptime(H + 40), {})
        self.store.record_checks({url: up(H + 10 + COUNT_WRITE_SECONDS)}, H + 10 + COUNT_WRITE_SECONDS)
        self.assertEqual(self.stored().check_uptime(H + 10 + COUNT_WRITE_SECONDS)[url]["24h"], 75.0)
        self.assertEqual(self.store.check_uptime(H + 10 + COUNT_WRITE_SECONDS)[url]["24h"], 75.0)  # not counted twice

    def test_service_hours_are_counted_in_memory_and_written_in_batches(self):
        life = Lifecycle(self.store, lambda: self.now[0])

        def nodes(state="active"):
            return [{"id": "alpha", "status": "online", "servicesStale": False, "environmentsStale": False,
                     "services": [{"name": "web", "state": state, "subState": "running"}], "environments": []}]

        def hourly_rows():
            with self.store.connection() as db:
                return db.execute("SELECT COUNT(*) FROM observed_hourly").fetchone()[0]
        for step in range(5):
            life.record(nodes(), H + 10 + 15 * step)
        self.assertEqual(hourly_rows(), 0)
        self.assertEqual(life.history("service", "alpha", "web", H + 100)["uptime"]["24h"], 100.0)  # from memory
        life.record(nodes("failed"), H + 100)
        self.assertEqual(Lifecycle(self.store).times("service", "alpha", "web")["stateSince"][:19], iso(H + 100)[:19])  # at once
        life.record(nodes("failed"), H + HOUR + 5)  # the hour ended
        self.assertEqual(hourly_rows(), 2)
        history = Lifecycle(self.store).history("service", "alpha", "web", H + HOUR + 5)
        self.assertEqual(history["uptime"]["24h"], round(5 * 100 / 7, 1))
        self.assertEqual(life.history("service", "alpha", "web", H + HOUR + 5)["uptime"], history["uptime"])


if __name__ == "__main__":
    unittest.main()
