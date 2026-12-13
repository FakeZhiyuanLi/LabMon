"""The poll loop: each node on its own schedule, one bounded reader pool, checks on their own timer, fewer writes."""
import math
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from support import TAILNET, node, registry

import tracker_backend
from lifecycle import COUNT_WRITE_SECONDS, Lifecycle
from tracker_backend import (LATEST_WRITE_SECONDS, MAX_NODE_READS, MAX_PENDING_POLLS, ClusterCollector, CollectorSilent, TrackerStore,
                             build_node_config, fetch_glances, iso)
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

    def test_a_silent_collector_gets_no_plugin_fallback_and_reads_as_a_timeout(self):
        seen = []

        def fake(url, allowed, deadline_seconds=None):
            seen.append(url)
            raise CollectorSilent("nothing")
        with patch("tracker_backend.fetch_fixed_json", side_effect=fake), self.assertRaises(TimeoutError):
            fetch_glances(NODES[0]["collector_url"], NODES)
        self.assertEqual(len(seen), 1)
        with tempfile.TemporaryDirectory() as temp:
            collector = ClusterCollector(TrackerStore(temp, node_ids={"alpha", "beta"}), lambda url: (_ for _ in ()).throw(CollectorSilent()),
                                         node_config=NODES)
            collector.collect_once()
            self.assertEqual({n["error"] for n in collector.snapshot()}, {"timeout"})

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
        busy, peak, lock = [0], [0], threading.Lock()

        def fetch(url):
            with lock:
                busy[0] += 1
                peak[0] = max(peak[0], busy[0])
            time.sleep(0.05)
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

    def test_with_slow_polls_unchanged_snapshots_stay_fresh_for_the_cli(self):
        collector = ClusterCollector(self.store, lambda url: sample(self.now[0]), lambda: self.now[0], poll_seconds=30, node_config=NODES)
        collector.collect_once()
        self.now[0] += 30
        collector.collect_once()
        self.assertEqual(self.stored().latest()["alpha"]["storedAt"], iso(H + 40))  # 90 s - 2 polls: every poll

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
