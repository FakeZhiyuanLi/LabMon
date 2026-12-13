"""HTTP health checks: allowed targets, probing, and results in the overview."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import calendar
import contextlib
import hashlib
import io
import os
import socket
import ssl
import tempfile
import threading
import time
import unittest

from support import TAILNET, node, registry

from catalog_store import MAX_HEALTH_CHECKS
from dashboard_spec import MAX_CHECKS_PER_LAYOUT, MAX_CHECKS_PER_WIDGET, SpecError, default_spec, describe, validate
from health_checks import MAX_CHECKS, CheckRunner, check_hosts, der_not_after, probe, spec_checks, spec_tls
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


# Self-signed test certificates (EC P-256). LOCALHOST_CERT ends 2046-12-08 (UTCTime, version 1),
# LATER_CERT 2136-06-19 (GeneralizedTime), V3_CERT 2036-12-10 (with a version and an extension).
TEST_KEY = """-----BEGIN EC PRIVATE KEY-----
MHcCAQEEICehEomPRIaoyqEPm2Prk3tzdnO2tdkkVtSbOzHQxz0poAoGCCqGSM49
AwEHoUQDQgAEBtS5g5pyLK/R8xLgz4+wSWqaGelrHoM7aQNPn57g15CL1wP7JnWO
h+9TBEQYuahyV8MsLRnqjA5TazgSx+1S8Q==
-----END EC PRIVATE KEY-----
"""
LOCALHOST_CERT = """-----BEGIN CERTIFICATE-----
MIIBFjCBvgIJAK5Gl7rzo9IMMAoGCCqGSM49BAMCMBQxEjAQBgNVBAMMCWxvY2Fs
aG9zdDAeFw0yNjEyMTMwNDI5NTVaFw00NjEyMDgwNDI5NTVaMBQxEjAQBgNVBAMM
CWxvY2FsaG9zdDBZMBMGByqGSM49AgEGCCqGSM49AwEHA0IABAbUuYOaciyv0fMS
4M+PsElqmhnpax6DO2kDT5+e4NeQi9cD+yZ1jofvUwREGLmoclfDLC0Z6owOU2s4
EsftUvEwCgYIKoZIzj0EAwIDRwAwRAIgW8BrEdI7snZ+5jOk5fGljNjjYOBvddCv
hCTuc49yCisCIBFtLzYrj+XX0wFxudUcHYIJtvLxmUCIQJGKMKWcAjLz
-----END CERTIFICATE-----
"""
LOCALHOST_FINGERPRINT = "sha256:83:D9:3A:05:3E:A5:79:46:47:10:93:59:7F:89:E4:F0:CF:58:FD:19:D1:9B:D4:E5:B5:F0:A6:4B:C5:71:55:64"
LATER_CERT = """-----BEGIN CERTIFICATE-----
MIIBEjCBuAIJAPChr288PnUoMAoGCCqGSM49BAMCMBAxDjAMBgNVBAMMBWxhdGVy
MCAXDTI2MTIxMzA0Mjk1NVoYDzIxMzYwNjE5MDQyOTU1WjAQMQ4wDAYDVQQDDAVs
YXRlcjBZMBMGByqGSM49AgEGCCqGSM49AwEHA0IABAbUuYOaciyv0fMS4M+PsElq
mhnpax6DO2kDT5+e4NeQi9cD+yZ1jofvUwREGLmoclfDLC0Z6owOU2s4EsftUvEw
CgYIKoZIzj0EAwIDSQAwRgIhANC6LLYJviY1lHRCQGSb/q/RetN16x1j/p1PQ9EP
NwTbAiEAtv2COHSZAUn3VMCmbIjbn9ylNqjaAZdkuX4llQq6Ikk=
-----END CERTIFICATE-----
"""
V3_CERT = """-----BEGIN CERTIFICATE-----
MIIBHTCBxKADAgECAgkA3Aq1N1z2PoYwCgYIKoZIzj0EAwIwDTELMAkGA1UEAwwC
djMwHhcNMjYxMjEzMDQzMDAxWhcNMzYxMjEwMDQzMDAxWjANMQswCQYDVQQDDAJ2
MzBZMBMGByqGSM49AgEGCCqGSM49AwEHA0IABCdwdEC+mh7mMVgFp9pDf+89r+sv
8NMHWgc662hjZaLuzX3EC0YURnF8dPD8EfPv8DmEkL5uzDJFYbHqrXixHPWjDTAL
MAkGA1UdEwQCMAAwCgYIKoZIzj0EAwIDSAAwRQIhAJ4NfjvyIi3LoqgzHc+o+erF
7aJ85iHBx8Hx8JDKLviOAiBZyNe/7uSWquPL+VYpkX5fm6yG8q0EGiajOh7gVS7j
MQ==
-----END CERTIFICATE-----
"""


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

    def test_tls_options_are_validated(self):
        good = spec_with_checks({"label": "NAS", "url": "https://alpha:8443/", "verify": False},
                                {"label": "PVE", "url": "tls://alpha:8006", "fingerprint": LOCALHOST_FINGERPRINT},
                                {"label": "Plain", "url": "https://alpha/", "fingerprint": "sha256:" + "ab" * 32, "verify": True})
        validate(good, check_hosts=check_hosts(NODES, TAILNET))
        for check, field in (({"url": "http://alpha/", "verify": False}, "verify"), ({"url": "tcp://alpha:22", "fingerprint": "sha256:" + "ab" * 32}, "fingerprint"),
                             ({"url": "https://alpha/", "verify": "no"}, "verify"), ({"url": "https://alpha/", "fingerprint": "ab" * 32}, "fingerprint"),
                             ({"url": "https://alpha/", "fingerprint": "sha256:" + "ab" * 31}, "fingerprint"),
                             ({"url": "https://alpha/", "fingerprint": "sha256:" + "zz" * 32}, "fingerprint")):
            with self.subTest(check=check), self.assertRaises(SpecError) as caught:
                validate(spec_with_checks({"label": "X", **check}))
            self.assertTrue(caught.exception.problems[0]["path"].endswith("." + field))

    def test_spec_tls_gives_only_the_checks_that_change_verification(self):
        spec = spec_with_checks({"label": "A", "url": "https://alpha/", "verify": False},
                                {"label": "B", "url": "https://alpha/", "fingerprint": "sha256:" + "AB" * 32},  # the first one decides
                                {"label": "C", "url": "tls://alpha:443", "fingerprint": LOCALHOST_FINGERPRINT},
                                {"label": "D", "url": "https://alpha:9/", "verify": True})
        self.assertEqual(spec_tls(spec), {"https://alpha/": {"verify": False},
                                          "tls://alpha:443": {"fingerprint": LOCALHOST_FINGERPRINT[7:].replace(":", "").lower()}})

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


class CertificateTests(unittest.TestCase):
    def test_expiry_is_read_from_the_certificate_itself(self):
        for pem, expected in ((LOCALHOST_CERT, "2046-12-08 04:29:55"), (LATER_CERT, "2136-06-19 04:29:55"), (V3_CERT, "2036-12-10 04:30:01")):
            with self.subTest(expected=expected):
                seconds = calendar.timegm(time.strptime(expected, "%Y-%m-%d %H:%M:%S"))
                self.assertEqual(der_not_after(ssl.PEM_cert_to_DER_cert(pem)), seconds)
        self.assertIsNone(der_not_after(b"\x30\x03\x02\x01"))  # cut short: no answer rather than an error


class TLSProbeTests(unittest.TestCase):
    """A self-signed HTTPS server, like a NAS's web UI."""

    @classmethod
    def setUpClass(cls):
        folder = tempfile.mkdtemp()
        cert, key = os.path.join(folder, "cert.pem"), os.path.join(folder, "key.pem")
        Path(cert).write_text(LOCALHOST_CERT)
        Path(key).write_text(TEST_KEY)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.server.socket = context.wrap_socket(cls.server.socket, server_side=True)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.port = cls.server.server_address[1]
        cls.days = round((calendar.timegm(time.strptime("2046-12-08 04:29:55", "%Y-%m-%d %H:%M:%S")) - time.time()) / 86400, 1)
        cls.fingerprint = hashlib.sha256(ssl.PEM_cert_to_DER_cert(LOCALHOST_CERT)).hexdigest()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_a_self_signed_certificate_fails_the_default_check(self):
        for url in (f"https://127.0.0.1:{self.port}/", f"tls://127.0.0.1:{self.port}"):
            with self.subTest(url=url):
                result = probe(url, timeout=2)
                self.assertEqual((result["status"], result["error"]), ("down", "TLS error"))

    def test_verify_false_accepts_it_and_still_reports_the_expiry(self):
        for url, code in ((f"https://127.0.0.1:{self.port}/", 200), (f"tls://127.0.0.1:{self.port}", None)):
            with self.subTest(url=url):
                result = probe(url, timeout=2, verify=False)
                self.assertEqual((result["status"], result["httpStatus"]), ("up", code))
                self.assertAlmostEqual(result["certificateDaysLeft"], self.days, delta=0.2)

    def test_a_pinned_fingerprint_accepts_only_that_certificate(self):
        for url in (f"https://127.0.0.1:{self.port}/", f"tls://127.0.0.1:{self.port}"):
            with self.subTest(url=url):
                result = probe(url, timeout=2, fingerprint=self.fingerprint)
                self.assertEqual(result["status"], "up")
                self.assertAlmostEqual(result["certificateDaysLeft"], self.days, delta=0.2)
                wrong = probe(url, timeout=2, fingerprint="0" * 64, verify=False)
                self.assertEqual((wrong["status"], wrong["error"]), ("down", "certificate fingerprint mismatch"))
        self.assertEqual(self.fingerprint, LOCALHOST_FINGERPRINT[7:].replace(":", "").lower())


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
            app.checks.run = lambda given, tls=None: checks.append(given) or {}
            app.run_checks()
            self.assertEqual(list(checks[0].items()), [("http://alpha:8080/", 204), ("http://alpha:9000/", None)])

    def test_layout_tls_options_reach_the_prober(self):
        seen = []

        def prober(url, expect, **options):
            seen.append((url, options))
            return {"status": "up", "httpStatus": 200, "latencyMs": 1.0, "error": None}
        with tempfile.TemporaryDirectory() as temp:
            app = TrackerApp(temp, node_config=NODES, fetcher=lambda url: {}, tailnet_domain=TAILNET, prober=prober)
            spec = spec_with_checks({"label": "NAS", "url": "https://alpha:8443/", "verify": False},
                                    {"label": "Web", "url": "https://alpha/"})
            app.dashboard.apply(app.dashboard.propose(spec)["id"])
            app.run_checks()
            self.assertEqual(sorted(seen), [("https://alpha/", {}), ("https://alpha:8443/", {"verify": False})])


if __name__ == "__main__":
    unittest.main()
