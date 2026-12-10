"""HTTP health checks: allowed targets, probing, and results in the overview."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import contextlib
import io
import socket
import tempfile
import threading
import unittest

from support import TAILNET, node, registry

from catalog_store import MAX_HEALTH_CHECKS
from dashboard_spec import MAX_CHECKS_PER_LAYOUT, MAX_CHECKS_PER_WIDGET, SpecError, default_spec, describe, validate
from health_checks import MAX_CHECKS, CheckRunner, check_hosts, probe, spec_checks
from labmon_config import ConfigError, parse_config
from tracker_backend import TrackerApp, build_node_config

NODES = build_node_config(registry(node("alpha", 1)), TAILNET, 61208)


def spec_with_checks(*checks):
    spec = default_spec()
    spec["pages"][0]["widgets"].append({"type": "http-check", "checks": list(checks)})
    return spec


def spec_with_many_checks(count):
    """``count`` distinct checks, in widgets as full as a widget may be."""
    checks = [{"label": f"Port {index}", "url": f"tcp://alpha:{10000 + index}"} for index in range(count)]
    spec = default_spec()
    for start in range(0, count, MAX_CHECKS_PER_WIDGET):
        spec["pages"][0]["widgets"].append({"type": "http-check", "checks": checks[start:start + MAX_CHECKS_PER_WIDGET]})
    return spec


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        code = 500 if self.path == "/broken" else 204 if self.path == "/empty" else 200
        self.send_response(code)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


class AllowedHostsTests(unittest.TestCase):
    def test_registered_nodes_and_extra_hosts_are_allowed(self):
        hosts = check_hosts(NODES, TAILNET, ("nas.lan",))
        self.assertTrue({"alpha", f"alpha.{TAILNET}", "192.0.2.1", "nas.lan"} <= hosts)
        self.assertNotIn("example.org", hosts)

    def test_spec_checks_are_collected_once_per_url(self):
        spec = spec_with_checks({"label": "A", "url": "http://alpha/"}, {"label": "B", "url": "http://alpha/", "expect": 204})
        self.assertEqual(spec_checks(spec), {"http://alpha/": None})

    def test_spec_checks_keep_every_check(self):
        self.assertEqual(len(spec_checks(spec_with_many_checks(MAX_CHECKS + 5))), MAX_CHECKS + 5)  # nothing is dropped here

    def test_a_layout_over_the_check_limit_is_refused_and_says_so(self):
        validate(spec_with_many_checks(MAX_CHECKS_PER_LAYOUT))
        with self.assertRaises(SpecError) as caught:
            validate(spec_with_many_checks(MAX_CHECKS_PER_LAYOUT + 1))
        problem = caught.exception.problems[0]
        self.assertEqual(problem["path"], "pages")
        self.assertIn(f"at most {MAX_CHECKS_PER_LAYOUT}", problem["message"])
        self.assertIn(f"has {MAX_CHECKS_PER_LAYOUT + 1} distinct", problem["message"])

    def test_the_same_url_in_two_widgets_counts_once(self):
        spec = spec_with_many_checks(MAX_CHECKS_PER_LAYOUT)
        spec["pages"][0]["widgets"].append({"type": "http-check", "checks": [{"label": "Again", "url": "tcp://alpha:10000"}]})
        validate(spec)

    def test_the_limits_are_published_and_fit_one_poll(self):
        limits = describe()["limits"]
        self.assertEqual((limits["checks_per_widget"], limits["checks_per_layout"]), (MAX_CHECKS_PER_WIDGET, MAX_CHECKS_PER_LAYOUT))
        self.assertGreaterEqual(MAX_CHECKS, MAX_CHECKS_PER_LAYOUT + MAX_HEALTH_CHECKS)  # a valid layout and catalog all run

    def test_validation_refuses_hosts_the_hub_may_not_probe(self):
        spec = spec_with_checks({"label": "Evil", "url": "http://169.254.169.254/latest/"})
        validate(spec)  # without a host list, only the shape is checked
        with self.assertRaises(SpecError) as caught:
            validate(spec, check_hosts=check_hosts(NODES, TAILNET))
        self.assertIn("check_hosts", caught.exception.problems[0]["message"])
        validate(spec_with_checks({"label": "Web", "url": f"https://alpha.{TAILNET}/health"}), check_hosts=check_hosts(NODES, TAILNET))
        with self.assertRaises(SpecError):
            validate(spec_with_checks({"label": "Bad", "url": "http://alpha/", "expect": 99}))

    def test_config_check_hosts_are_validated(self):
        base = {"tailnet_domain": TAILNET, "hub_node": "hub", "node_user": "ops"}
        self.assertEqual(parse_config({**base, "check_hosts": ["NAS.lan", "192.0.2.50"]}, Path("/tmp")).check_hosts, ("192.0.2.50", "nas.lan"))
        for bad in ("nas.lan", ["bad host"], [""], ["a"] * 51):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                parse_config({**base, "check_hosts": bad}, Path("/tmp"))


class ProbeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_status_codes_decide_up_or_down(self):
        self.assertEqual(probe(self.base + "/")["status"], "up")
        broken = probe(self.base + "/broken")
        self.assertEqual((broken["status"], broken["httpStatus"], broken["error"]), ("down", 500, "HTTP 500"))
        self.assertEqual(probe(self.base + "/empty", expect=204)["status"], "up")
        self.assertEqual(probe(self.base + "/", expect=204)["status"], "down")

    def test_unreachable_is_down(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        result = probe(f"http://127.0.0.1:{port}/", timeout=1)
        self.assertEqual((result["status"], result["error"]), ("down", "unreachable"))

    def test_runner_never_contacts_a_blocked_host(self):
        contacted = []

        def prober(url, expect):
            contacted.append(url)
            return {"status": "up", "httpStatus": 200, "latencyMs": 1.0, "error": None}
        runner = CheckRunner({"127.0.0.1"}, prober=prober)
        results = runner.run({self.base + "/": None, "http://example.org/": None})
        self.assertEqual(contacted, [self.base + "/"])
        self.assertEqual(results["http://example.org/"]["status"], "blocked")
        self.assertEqual(runner.results()[self.base + "/"]["status"], "up")

    def test_checks_past_the_limit_are_reported_as_skipped(self):
        contacted = []

        def prober(url, expect):
            contacted.append(url)
            return {"status": "up", "httpStatus": 200, "latencyMs": 1.0, "error": None}
        checks = {f"tcp://alpha:{10000 + index}": None for index in range(MAX_CHECKS + 2)}
        runner = CheckRunner({"alpha"}, prober=prober)
        log = io.StringIO()
        with contextlib.redirect_stderr(log):
            results = runner.run(checks)
            runner.run(checks)  # logged once, not every poll
        self.assertEqual(log.getvalue().count("2 health checks not run"), 1)
        self.assertEqual(len(contacted), MAX_CHECKS * 2)
        self.assertEqual(set(results), set(checks))
        skipped = [url for url, result in results.items() if result["status"] == "skipped"]
        self.assertEqual(skipped, list(checks)[MAX_CHECKS:])
        self.assertIn(f"at most {MAX_CHECKS}", results[skipped[0]]["error"])


class AppTests(unittest.TestCase):
    def test_live_layout_checks_run_after_each_poll_and_reach_the_overview(self):
        seen = []

        def prober(url, expect):
            seen.append((url, expect))
            return {"status": "down", "httpStatus": 503, "latencyMs": 3.0, "error": "HTTP 503"}
        with tempfile.TemporaryDirectory() as temp:
            app = TrackerApp(temp, node_config=NODES, fetcher=lambda url: {}, tailnet_domain=TAILNET, prober=prober)
            app.run_checks()
            self.assertEqual(seen, [])  # the default layout has no checks
            spec = spec_with_checks({"label": "Web", "url": "http://alpha:8080/", "expect": 200})
            app.dashboard.apply(app.dashboard.propose(spec)["id"])
            app.run_checks()
            self.assertEqual(seen, [("http://alpha:8080/", 200)])
            self.assertEqual(app.overview()["checks"]["http://alpha:8080/"]["httpStatus"], 503)
            self.assertIs(app.collector.after_cycle.__func__, TrackerApp.run_checks)

    def test_layout_checks_come_before_catalog_checks(self):
        seen = []

        def prober(url, expect):
            seen.append((url, expect))
            return {"status": "up", "httpStatus": 200, "latencyMs": 1.0, "error": None}
        with tempfile.TemporaryDirectory() as temp:
            app = TrackerApp(temp, node_config=NODES, fetcher=lambda url: {}, tailnet_domain=TAILNET, prober=prober)
            app.catalog.health_checks = lambda: {"http://alpha:9000/": None, "http://alpha:8080/": None}
            spec = spec_with_checks({"label": "Web", "url": "http://alpha:8080/", "expect": 204})
            app.dashboard.apply(app.dashboard.propose(spec)["id"])
            checks = []
            app.checks.run = lambda given: checks.append(given) or {}
            app.run_checks()
            self.assertEqual(list(checks[0].items()), [("http://alpha:8080/", 204), ("http://alpha:9000/", None)])


if __name__ == "__main__":
    unittest.main()
