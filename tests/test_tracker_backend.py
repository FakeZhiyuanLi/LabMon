"""Tracker store, collector and HTTP tests. Run: python3 -m unittest discover -s tests -v"""
import concurrent.futures
import http.client
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from support import TAILNET, node, registry

import tracker_backend
from tracker_backend import (APIError, ClusterCollector, RegistryWatcher, TrackerApp, TrackerStore, build_node_config,
                             fetch_glances, iso, load_node_config, sanitize_glances)
from serve import make_server


NOW = 1793245063.0
NODES = build_node_config(registry(node("alpha", 1), node("beta", 2)), TAILNET, 61208)


def sample(now=NOW):
    return {
        "cpu": {"total": 23.5, "cpucore": 8, "time_since_update": 5},
        "mem": {"used": 4_000_000_000, "total": 16_000_000_000, "percent": 25},
        "load": {"min1": 1.2}, "uptime": "9 days, 1:46:09",
        "fs": [{"mnt_point": "/", "used": 30, "size": 100, "percent": 30}, {"mnt_point": "/home", "used": 30, "size": 100, "percent": 30}],
        "network": [
            {"interface_name": "lo", "bytes_recv_rate_per_sec": 999, "bytes_sent_rate_per_sec": 999},
            {"interface_name": "enp3s0", "bytes_recv_rate_per_sec": 0, "bytes_sent_rate_per_sec": 0, "time_since_update": 5},
            {"interface_name": "wlp4s0", "bytes_recv_rate_per_sec": 100, "bytes_sent_rate_per_sec": 20, "time_since_update": 5},
            {"interface_name": "veth0", "bytes_recv_rate_per_sec": 999, "bytes_sent_rate_per_sec": 999},
        ],
        "sensors": [{"label": "CPU", "unit": "C", "value": 51}],
        "amps": [
            {"name": "Services", "result": f"checked_at|{iso(now)}\nWorker|active|running\nWeb|failed|failed"},
            {"name": "Power", "result": "29.0"},
        ],
        "processlist": [{"cmdline": "PRIVATE-MUST-NOT-LEAK"}],
    }


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.now = NOW
        self.store = TrackerStore(self.temp.name, lambda: self.now, node_ids={"alpha", "beta"})

    def tearDown(self):
        self.temp.cleanup()

    def make_project(self, name="Project"):
        return self.store.create_project({"name": name})

    def test_new_store_starts_empty(self):
        self.assertEqual((self.store.projects(), self.store.tasks(), self.store.activity()), ([], [], []))

    def test_project_task_note_persist_across_new_store(self):
        project = self.store.create_project({"name": "QA project", "node": "alpha"})
        task = self.store.create_task({"projectId": project["id"], "title": "Deliver", "priority": "high"})
        self.store.update("task", task["id"], {"revision": task["revision"], "status": "done"})
        self.store.add_note({"projectId": project["id"], "text": "Checkpoint durable"})
        other = TrackerStore(self.temp.name, lambda: self.now, node_ids={"alpha"})
        durable = next(p for p in other.projects() if p["id"] == project["id"])
        self.assertEqual((durable["taskProgress"], durable["progress"]), (100, None))
        self.assertEqual(other.tasks()[0]["status"], "done")
        self.assertTrue(any(a["text"] == "Checkpoint durable" for a in other.activity()))

    def test_project_node_must_be_registered_or_a_known_place(self):
        self.assertEqual(self.store.create_project({"name": "Ext", "node": "external"})["node"], "external")
        with self.assertRaises(APIError):
            self.store.create_project({"name": "Ghost", "node": "unregistered-node"})

    def test_concurrent_revisions_protect_other_device_changes(self):
        project = self.make_project("Concurrent")

        def change(owner):
            try:
                self.store.update("project", project["id"], {"revision": 1, "owner": owner})
                return 200
            except APIError as e:
                self.assertEqual(e.current["revision"], 2)
                return e.status
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(change, ["A", "B"])), [200, 409])

    def test_task_revision_required_for_delete(self):
        project = self.make_project()
        task = self.store.create_task({"projectId": project["id"], "title": "One"})
        latest = self.store.update("task", task["id"], {"revision": 1, "title": "Two"})
        with self.assertRaises(APIError) as caught:
            self.store.delete_task(task["id"], 1)
        self.assertEqual(caught.exception.status, 409)
        self.store.delete_task(task["id"], latest["revision"])
        self.assertEqual(self.store.tasks(), [])

    def test_task_create_and_delete_name_the_author(self):
        project = self.make_project()
        task = self.store.create_task({"projectId": project["id"], "title": "One"}, author="alice@example.com")
        self.assertEqual(self.store.activity()[0]["text"], "Created task: One (by alice@example.com)")
        self.store.delete_task(task["id"], task["revision"], author="agent")
        self.assertEqual(self.store.activity()[0]["text"], "Deleted task: One (by agent)")

    def test_task_routes_pass_the_caller_as_author(self):
        app = TrackerApp(self.temp.name)
        project = app.store.create_project({"name": "Routed"})
        _, body = app.route("POST", "/api/tasks", {}, {"projectId": project["id"], "title": "Via HTTP"}, author="bob@example.com")
        self.assertEqual(app.store.activity()[0]["text"], "Created task: Via HTTP (by bob@example.com)")
        task = body["task"]
        app.route("DELETE", "/api/tasks/" + task["id"], {"revision": [str(task["revision"])]}, author="bob@example.com")
        self.assertEqual(app.store.activity()[0]["text"], "Deleted task: Via HTTP (by bob@example.com)")

    def test_validation_rejects_invalid_dates_links_and_structures(self):
        for data in ({"name": "Bad", "dueDate": "2026-02-30"}, {"name": "Bad", "status": {}}, {"name": "Bad", "priority": []}, {"name": "Bad", "node": []}, {"name": "Bad", "progress": float("inf")}, {"name": "Bad", "links": [{"label": "x", "url": "https://u:secret@example.org/"}]}, {"name": "Bad", "unexpected": "x"}):
            with self.subTest(data=data), self.assertRaises(APIError) as caught:
                self.store.create_project(data)
            self.assertEqual(caught.exception.status, 400)
        with self.assertRaises(APIError):
            self.store.create_task({"projectId": "missing", "title": "No dangling reference"})

    def test_history_retention_and_ranges(self):
        self.store.save_history("alpha", {"cpuPercent": 1}, NOW - 86401)
        self.store.save_history("alpha", {"cpuPercent": 2}, NOW - 100)
        self.store.save_history("alpha", {}, NOW)
        result = self.store.history("alpha", "24h")
        self.assertEqual(len(result["points"]), 2)
        self.assertIsNone(result["points"][-1]["cpuPercent"])
        with self.assertRaises(APIError):
            self.store.history("arbitrary-node", "24h")

    def test_history_point_cap_keeps_the_newest_points_per_node(self):
        with patch("tracker_backend.HISTORY_MAX_POINTS", 3):
            for step in range(5):
                self.store.save_history_many([("alpha", {"cpuPercent": step}, NOW - 50 + step), ("beta", {"cpuPercent": step}, NOW - 50 + step)])
        with self.store.connection() as db:
            for name in ("alpha", "beta"):
                kept = [row[0] for row in db.execute("SELECT at FROM history WHERE node=? ORDER BY at", (name,))]
                self.assertEqual(kept, [NOW - 48, NOW - 47, NOW - 46], name)


class RegistryLoadingTests(unittest.TestCase):
    def test_missing_registry_means_no_nodes(self):
        with tempfile.TemporaryDirectory() as temp:
            self.assertEqual(load_node_config(Path(temp) / "nodes.json", TAILNET), ())

    def test_only_monitored_nodes_are_collected_and_ipv4_is_the_connection(self):
        document = registry(node("alpha", 1), node("paused", 2, monitoring={"enabled": False}), node("retired", 3, managed=False))
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "nodes.json"
            path.write_text(json.dumps(document))
            config = load_node_config(path, TAILNET)
        self.assertEqual([c["id"] for c in config], ["alpha"])
        self.assertEqual(config[0]["url"], f"http://alpha.{TAILNET}:61208/api/4/all")
        self.assertEqual(config[0]["collector_url"], "http://192.0.2.1:61208/api/4/all")

    def test_malformed_registry_fails_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "nodes.json"
            path.write_text('{"schema": 1, "nodes": [{"id": "Bad Id"}]}')
            with self.assertRaises(ValueError):
                load_node_config(path, TAILNET)


class CollectorTests(unittest.TestCase):
    def test_tracker_collects_all_registry_nodes(self):
        with tempfile.TemporaryDirectory() as temp:
            app = TrackerApp(Path(temp) / "state", node_config=NODES, fetcher=lambda _url: sample())
            app.collector.collect_once()
            nodes = app.collector.snapshot()
        self.assertEqual({n["id"] for n in nodes}, {"alpha", "beta"})
        self.assertTrue(all(n["status"] == "online" for n in nodes))

    def test_empty_registry_collects_nothing_and_serves_an_overview(self):
        with tempfile.TemporaryDirectory() as temp:
            app = TrackerApp(Path(temp) / "state")
            app.collector.collect_once()
            overview = app.overview()
        self.assertEqual((overview["nodes"], overview["projects"]), ([], []))

    def test_services_are_whitelisted_fields_with_independent_freshness(self):
        value = sanitize_glances(sample(), NOW)
        self.assertEqual(value["metrics"]["networkRxBytesPerSec"], 100)
        self.assertEqual(value["metrics"]["networkTxBytesPerSec"], 20)
        self.assertEqual(value["metrics"]["diskUsedBytes"], 30)
        self.assertEqual(value["metrics"]["uptimeSeconds"], 9 * 86400 + 6369)
        self.assertEqual([(s["name"], s["state"]) for s in value["services"]], [("Worker", "active"), ("Web", "failed")])
        self.assertNotIn("PRIVATE", json.dumps(value))
        stale = sanitize_glances(sample(), NOW + 91)
        self.assertEqual(stale["services"][0]["state"], "unknown")
        self.assertIsNone(stale["metrics"]["powerWatts"])

    def test_long_sampling_interval_is_not_a_fresh_rate(self):
        raw = sample()
        raw["cpu"]["time_since_update"] = 3200
        raw["network"][2]["time_since_update"] = 3200
        result = sanitize_glances(raw, NOW)
        self.assertIsNone(result["metrics"]["cpuPercent"])
        self.assertIsNone(result["metrics"]["networkRxBytesPerSec"])
        self.assertEqual(result["metrics"]["memoryPercent"], 25)

    def test_all_timeout_falls_back_to_fixed_plugin_paths_only(self):
        seen = []
        payload = sample()

        def fake(url, allowed, deadline_seconds=None):
            self.assertIn(url, allowed)
            seen.append(url)
            name = url.rsplit("/", 1)[-1]
            if name == "all":
                raise TimeoutError()
            self.assertLessEqual(deadline_seconds, tracker_backend.COLLECTOR_DEADLINE_SECONDS)
            return payload[name]
        with patch("tracker_backend.fetch_fixed_json", side_effect=fake):
            result = fetch_glances(NODES[0]["collector_url"], NODES)
        self.assertEqual(result["cpu"]["total"], 23.5)
        self.assertEqual(result["_sourceMode"], "plugins")
        self.assertEqual(len(seen), 1 + len(tracker_backend.PLUGIN_NAMES))
        self.assertTrue(all(url.startswith("http://192.0.2.1:61208/api/4/") for url in seen))

    def test_a_node_that_refuses_connections_gets_no_plugin_fallback(self):
        seen = []

        def fake(url, allowed, deadline_seconds=None):
            seen.append(url)
            raise tracker_backend.CollectorUnreachable("down")
        with patch("tracker_backend.fetch_fixed_json", side_effect=fake), self.assertRaises(OSError):
            fetch_glances(NODES[0]["collector_url"], NODES)
        self.assertEqual(len(seen), 1)

    def test_the_fallback_stays_within_the_node_deadline(self):
        clock = iter([100.0, 100.0 + tracker_backend.NODE_DEADLINE_SECONDS - 0.5])
        with patch("tracker_backend.fetch_fixed_json", side_effect=TimeoutError()), \
                patch("tracker_backend.time.monotonic", side_effect=lambda: next(clock)), self.assertRaises(TimeoutError):
            fetch_glances(NODES[0]["collector_url"], NODES)

    def test_a_closed_port_fails_fast_as_unreachable(self):
        import socket
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        url = f"http://127.0.0.1:{port}/api/4/all"
        with self.assertRaises(tracker_backend.CollectorUnreachable):
            tracker_backend.fetch_fixed_json(url, (url,))

    def test_unregistered_destinations_are_refused(self):
        for url in ("http://evil.example/api/4/all", "http://192.0.2.9:61208/api/4/all", NODES[0]["collector_url"].replace("/all", "/cpu")):
            with self.subTest(url=url), self.assertRaises(ValueError):
                fetch_glances(url, NODES)
        with self.assertRaises(ValueError):
            tracker_backend.fetch_fixed_json("http://evil.example/", allowed_urls=())

    def test_failure_and_age_never_refresh_last_good_metrics(self):
        with tempfile.TemporaryDirectory() as state:
            now = [NOW]

            def fetch(url):
                if now[0] != NOW:
                    raise TimeoutError()
                return sample()
            store = TrackerStore(state, lambda: now[0], node_ids={"alpha", "beta"})
            collector = ClusterCollector(store, fetch, lambda: now[0], node_config=NODES)
            collector.collect_once()
            self.assertTrue(all(n["status"] == "online" for n in collector.snapshot()))
            now[0] += 100
            collector.collect_once()
            values = collector.snapshot()
            self.assertTrue(all(n["status"] == "offline" for n in values))
            self.assertTrue(all(n["metrics"]["cpuPercent"] is None for n in values))
            self.assertTrue(all(n["lastSuccess"] == iso(NOW) for n in values))


class HTTPTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name) / "public"
        root.mkdir()
        (root / "index.html").write_text("<!doctype html><title>LabMon</title>")
        (root / ".env").write_text("NEVER EXPOSE")
        (root / "README.md").write_text("NEVER EXPOSE")
        self.server = make_server("127.0.0.1", 0, Path(self.temp.name) / "state", root, fetcher=lambda url: sample(),
                                  start_collector=False, node_config=NODES, hub_hostname=f"hub.{TAILNET}", hub_node="hub")
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.temp.cleanup()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        combined = {"Origin": f"http://127.0.0.1:{self.port}", "Content-Type": "application/json"}
        combined.update(headers or {})
        conn.request(method, path, json.dumps(body) if body is not None else None, combined)
        response = conn.getresponse()
        content = response.read()
        result = (response.status, content, dict(response.getheaders()))
        conn.close()
        return result

    def test_shared_mutation_and_conflict_over_real_http(self):
        status, body, _ = self.request("POST", "/api/projects", {"name": "HTTP project"})
        self.assertEqual(status, 201)
        project = json.loads(body)["project"]
        self.assertEqual(self.request("PATCH", "/api/projects/" + project["id"], {"revision": 1, "owner": "A"})[0], 200)
        status, body, _ = self.request("PATCH", "/api/projects/" + project["id"], {"revision": 1, "owner": "B"})
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(body)["current"]["owner"], "A")
        status, body, _ = self.request("GET", "/api/overview")
        self.assertTrue(any(p["name"] == "HTTP project" for p in json.loads(body)["projects"]))

    def test_cross_origin_rebinding_and_bad_media_rejected(self):
        for headers in ({"Origin": "https://evil.example"}, {"Origin": "null"}, {"Host": "evil.example", "Origin": "http://evil.example"}, {"Sec-Fetch-Site": "cross-site"}):
            self.assertEqual(self.request("POST", "/api/projects", {"name": "Blocked"}, headers)[0], 403)
        self.assertEqual(self.request("POST", "/api/projects", {"name": "Blocked"}, {"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(self.request("GET", "/api/overview", headers={"Host": "evil.example"})[0], 403)

    def test_configured_hub_name_is_an_accepted_origin(self):
        hub = f"hub.{TAILNET}:{self.port}"
        status, _, _ = self.request("POST", "/api/projects", {"name": "Via name"}, {"Host": hub, "Origin": f"http://{hub}"})
        self.assertEqual(status, 201)
        other = f"other.{TAILNET}:{self.port}"
        self.assertEqual(self.request("POST", "/api/projects", {"name": "No"}, {"Host": other, "Origin": f"http://{other}"})[0], 403)

    def test_static_allowlist_and_json_health(self):
        self.assertEqual(self.request("GET", "/index.html")[0], 200)
        self.assertEqual(self.request("GET", "/")[2]["Location"], "index.html")  # relative: works under a path prefix
        self.assertTrue(json.loads(self.request("GET", "/healthz")[1])["ok"])
        for path in ("/.env", "/README.md", "/scripts/tracker_backend.py", "/%2e%2e/README.md", "/api/history?node=evil&range=1h"):
            self.assertIn(self.request("GET", path)[0], (400, 404))
        status, content, headers = self.request("HEAD", "/api/overview")
        self.assertEqual(status, 200)
        self.assertEqual(content, b"")
        self.assertEqual(headers["Cache-Control"], "no-store")

    def test_json_is_gzipped_only_for_clients_that_ask(self):
        import gzip
        plain = self.request("GET", "/api/overview")
        self.assertNotIn("Content-Encoding", plain[2])
        status, body, headers = self.request("GET", "/api/overview", headers={"Accept-Encoding": "br, gzip;q=0.8"})
        self.assertEqual((status, headers["Content-Encoding"], headers["Vary"]), (200, "gzip", "Accept-Encoding"))
        self.assertEqual(int(headers["Content-Length"]), len(body))
        self.assertEqual(json.loads(gzip.decompress(body))["nodes"], json.loads(plain[1])["nodes"])
        self.assertNotIn("Content-Encoding", self.request("GET", "/api/overview", headers={"Accept-Encoding": "gzip;q=0"})[2])
        self.assertNotIn("Content-Encoding", self.request("GET", "/healthz", headers={"Accept-Encoding": "gzip"})[2])  # too small

    def test_front_end_modules_served_and_revalidated(self):
        root = Path(self.temp.name) / "public"
        (root / "assets" / "js").mkdir(parents=True)
        (root / "assets" / "app.css").write_text("body{}")
        (root / "assets" / "js" / "app.js").write_text("export {};")
        for path in ("/index.html", "/assets/app.css", "/assets/js/app.js"):
            status, _, headers = self.request("GET", path)
            self.assertEqual(status, 200, path)
            self.assertEqual(headers["Cache-Control"], "no-cache", path)
        js_headers = {k.lower(): v for k, v in self.request("GET", "/assets/js/app.js")[2].items()}
        self.assertIn("javascript", js_headers["content-type"])
        self.assertEqual(self.request("GET", "/assets/js/unlisted.js")[0], 404)

    def test_api_writes_after_static_get_keep_single_cache_header(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        conn.request("GET", "/index.html")
        conn.getresponse().read()
        conn.request("POST", "/api/projects", json.dumps({"name": "Keep-alive"}),
                     {"Origin": f"http://127.0.0.1:{self.port}", "Content-Type": "application/json"})
        response = conn.getresponse()
        response.read()
        conn.close()
        self.assertEqual(response.status, 201)
        self.assertEqual(response.getheader("Cache-Control"), "no-store")


class RegistryReloadTests(unittest.TestCase):
    def write(self, path, document, bump):
        path.write_text(json.dumps(document))
        os.utime(path, (NOW + bump, NOW + bump))  # a distinct mtime even on coarse filesystems

    def test_registry_changes_apply_without_a_restart(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "nodes.json"
            self.write(path, registry(node("alpha", 1)), 0)
            app = TrackerApp(Path(temp) / "state", node_config=load_node_config(path, TAILNET), watcher=RegistryWatcher(path, TAILNET))
            self.assertFalse(app.reload_nodes())  # unchanged
            self.write(path, registry(node("alpha", 1), node("beta", 2)), 10)
            self.assertTrue(app.reload_nodes())
            self.assertEqual([n["id"] for n in app.collector.snapshot()], ["alpha", "beta"])
            self.assertEqual(app.store.create_project({"name": "On beta", "node": "beta"})["node"], "beta")
            self.assertIn("http://192.0.2.2:61208/api/4/all", tracker_backend.collector_allowlist(app.collector.fetcher.keywords["node_config"]))
            path.write_text("{broken")
            os.utime(path, (NOW + 20, NOW + 20))
            self.assertFalse(app.reload_nodes())  # invalid file: keep the last good list
            self.assertEqual(len(app.collector.snapshot()), 2)
            self.write(path, registry(node("beta", 2)), 30)
            self.assertTrue(app.reload_nodes())
            self.assertEqual([n["id"] for n in app.collector.snapshot()], ["beta"])
            self.assertEqual(app.collector.snapshot()[0]["tags"], [])
            self.write(path, registry(node("beta", 2, tags=["rack-a", "gpu"])), 40)  # tags change without a restart too
            self.assertTrue(app.reload_nodes())
            self.assertEqual(app.collector.snapshot()[0]["tags"], ["rack-a", "gpu"])
            with self.assertRaises(APIError):
                app.store.history("alpha", "1h")

if __name__ == "__main__":
    unittest.main()
