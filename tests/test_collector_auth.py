"""Collector passwords: the hub keeps them, nodes get only Glances' hash, the hub sends them."""
from __future__ import annotations

import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from support import PUBKEY, TAILNET, make_config, node, registry

import collector_auth
from collector_auth import CollectorPasswords, basic_header, forget, glances_hash, new_password, remember
import labmon_setup
import node_enroll
import prepare_node
import tracker_backend
from tracker_backend import ClusterCollector, CollectorRefused, TrackerStore, build_node_config, fetch_glances

CORE = {"cpu": {"total": 5.0}, "mem": {"percent": 10.0}}


def glances_accepts(stored: str, password: str) -> bool:
    """Glances 4's own check: GlancesPassword.check_password(stored, get_hash(password))."""
    def get_hash(plain, salt=""):
        return hashlib.pbkdf2_hmac("sha256", plain.encode(), salt.encode(), 100000, dklen=128).hex()
    salt, encrypted = stored.split("$")
    return get_hash(get_hash(password), salt) == encrypted


class Collector:
    """A local stand-in for Glances that wants one Basic password (or none)."""

    def __init__(self, password=None):
        expected = basic_header(password) if password else None
        self.seen = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                outer.seen.append((self.path, self.headers.get("Authorization")))
                if expected and self.headers.get("Authorization") != expected:
                    self.send_response(401)
                    self.send_header("WWW-Authenticate", "Basic")
                    self.end_headers()
                    return
                body = json.dumps(CORE if self.path.endswith("/all") else {"hostname": "x"}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class PasswordFileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "conf" / "collector-passwords.json"

    def test_the_hash_is_what_glances_checks(self):
        password = new_password()
        stored = glances_hash(password)
        self.assertTrue(glances_accepts(stored, password))
        self.assertFalse(glances_accepts(stored, password + "x"))
        self.assertNotIn(password, stored)
        self.assertNotEqual(glances_hash(password), stored)  # a new salt each time

    def test_the_file_is_private_and_reloads_when_it_changes(self):
        passwords = CollectorPasswords(self.path)
        self.assertIsNone(passwords.header("nas"))
        remember(self.path, "nas", "one")
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(passwords.header("nas"), basic_header("one"))
        self.assertEqual(base64.b64decode(passwords.header("nas").split()[1]), b"labmon:one")
        remember(self.path, "nas", "two-longer")
        self.assertEqual(passwords.header("nas"), basic_header("two-longer"))
        self.assertTrue(forget(self.path, "nas"))
        self.assertFalse(passwords.has("nas"))

    def test_a_broken_file_keeps_the_last_good_passwords(self):
        remember(self.path, "nas", "one")
        passwords = CollectorPasswords(self.path)
        self.assertTrue(passwords.has("nas"))
        self.path.write_text("[not a map, and longer than before]")
        self.assertTrue(passwords.has("nas"))
        self.assertIn("invalid", passwords.error)


class HubFetchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "collector-passwords.json"

    def nodes(self, port):
        config = build_node_config(registry(node("nas", 1)), TAILNET, port)
        return tuple({**n, "collector_url": f"http://127.0.0.1:{port}/api/4/all"} for n in config)

    def test_the_hub_sends_the_nodes_password(self):
        collector = Collector("s3cret")
        self.addCleanup(collector.close)
        remember(self.path, "nas", "s3cret")
        nodes = self.nodes(collector.port)
        result = fetch_glances(nodes[0]["collector_url"], nodes, passwords=CollectorPasswords(self.path))
        self.assertEqual(result["cpu"], CORE["cpu"])
        self.assertEqual(collector.seen[0][1], basic_header("s3cret"))

    def test_a_refused_password_is_reported_without_a_plugin_fallback(self):
        collector = Collector("s3cret")
        self.addCleanup(collector.close)
        remember(self.path, "nas", "wrong")
        nodes = self.nodes(collector.port)
        with self.assertRaises(CollectorRefused):
            fetch_glances(nodes[0]["collector_url"], nodes, passwords=CollectorPasswords(self.path))
        self.assertEqual(len(collector.seen), 1)

    def test_a_node_without_a_password_is_read_as_before(self):
        collector = Collector(None)
        self.addCleanup(collector.close)
        nodes = self.nodes(collector.port)
        fetch_glances(nodes[0]["collector_url"], nodes, passwords=CollectorPasswords(self.path))
        self.assertIsNone(collector.seen[0][1])

    def test_a_refused_node_shows_password_refused(self):
        with tempfile.TemporaryDirectory() as state:
            def fetch(url):
                raise CollectorRefused("Collector refused the password")
            nodes = build_node_config(registry(node("nas", 1)), TAILNET, 61208)
            store = TrackerStore(state, time.time, node_ids={"nas"})
            collector = ClusterCollector(store, fetch, time.time, node_config=nodes)
            collector.collect_once()
            self.assertEqual(collector.snapshot()[0]["error"], "password_refused")


class EnrollTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.config = make_config(self.root)
        self.config.registry.write_text(json.dumps(registry(node("alpha", 1))))

    def test_the_bundle_carries_the_hash_and_the_hub_keeps_the_password(self):
        pending = node_enroll.bundle("nas", config=self.config, role="Storage", pubkey=PUBKEY)
        self.assertTrue(pending["collector_password"])
        password = json.loads(self.config.collector_passwords.read_text())["nas"]
        self.assertEqual(self.config.collector_passwords.stat().st_mode & 0o777, 0o600)
        with tarfile.open(pending["archive"]) as tar:
            enrollment = json.load(tar.extractfile("onboard-nas/enrollment.json"))
            blob = b"".join(tar.extractfile(m).read() for m in tar.getmembers() if m.isfile())
        self.assertEqual(enrollment["collector_auth"]["username"], "labmon")
        self.assertTrue(glances_accepts(enrollment["collector_auth"]["hash"], password))
        self.assertNotIn(password.encode(), blob)
        self.assertEqual(prepare_node.collector_auth(enrollment)[0], "labmon")

    def test_enrollment_checks_the_collector_refuses_strangers(self):
        collector = Collector("s3cret")
        self.addCleanup(collector.close)
        self.assertEqual(node_enroll.probe_collector("127.0.0.1", collector.port, "s3cret"), {"reachable": True, "locked": True})
        self.assertEqual(node_enroll.probe_collector("127.0.0.1", collector.port, "nope"), {"reachable": False, "locked": True})
        self.assertFalse(node_enroll.probe_collector("127.0.0.1", collector.port))
        open_collector = Collector(None)
        self.addCleanup(open_collector.close)
        self.assertEqual(node_enroll.probe_collector("127.0.0.1", open_collector.port, "s3cret"), {"reachable": True, "locked": False})


class NodeSideTests(unittest.TestCase):
    ENROLLMENT = {"tailnet": {"collector_port": 61208},
                  "collector_auth": {"username": "labmon", "hash": glances_hash("x")}}

    def test_glances_starts_with_the_user_and_reads_the_hash_file(self):
        argv = prepare_node.glances_command(self.ENROLLMENT, "192.0.2.9")
        self.assertEqual(argv[-2:], ["-u", "labmon"])
        self.assertNotIn("--password", argv)  # that would prompt; -u reads labmon.pwd instead
        self.assertIn(f"[passwords]\nlocal_password_path={prepare_node.AGENT_DIR}\n", prepare_node.glances_conf(locked=True))
        self.assertNotIn("[passwords]", prepare_node.glances_conf())
        self.assertNotIn("-u", prepare_node.glances_command({"tailnet": {"collector_port": 61208}}, "192.0.2.9"))

    def test_a_malformed_hash_is_refused(self):
        for auth in ({"username": "labmon", "hash": "plain-password"}, {"username": "../x", "hash": glances_hash("x")}):
            with self.subTest(auth=auth), self.assertRaises(prepare_node.PrepareError):
                prepare_node.collector_auth({"collector_auth": auth})

    def test_the_node_probe_expects_401_from_a_locked_collector(self):
        def answer(code):
            return lambda argv, timeout=None: subprocess.CompletedProcess(argv, 0, code, "")
        with patch.object(prepare_node, "run", answer("401")):
            self.assertTrue(prepare_node.collector_probe(self.ENROLLMENT, "192.0.2.9")["ok"])
        with patch.object(prepare_node, "run", answer("200")):
            self.assertFalse(prepare_node.collector_probe(self.ENROLLMENT, "192.0.2.9")["ok"])
            self.assertTrue(prepare_node.collector_probe({"tailnet": {"collector_port": 61208}}, "192.0.2.9")["ok"])

    def test_the_installer_writes_the_hash_privately(self):
        with tempfile.TemporaryDirectory() as home:
            agent = Path(home) / "agent"
            with patch.object(prepare_node, "AGENT_DIR", agent):
                (agent / "venv/bin").mkdir(parents=True)
                (agent / "venv/bin/glances").write_text("")
                calls = []
                with patch.object(prepare_node, "run", lambda argv, timeout=None: calls.append(argv) or subprocess.CompletedProcess(argv, 0, "", "")), \
                        patch.object(prepare_node, "HOME", Path(home)), patch.object(prepare_node, "is_macos", return_value=False):
                    prepare_node.install_glances(self.ENROLLMENT, "192.0.2.9")
                self.assertEqual((agent / "labmon.pwd").read_text(), self.ENROLLMENT["collector_auth"]["hash"])
                self.assertEqual((agent / "labmon.pwd").stat().st_mode & 0o777, 0o600)
                self.assertIn("[passwords]", (agent / "glances.conf").read_text())


class AclTests(unittest.TestCase):
    def test_grants_let_only_the_hub_reach_the_collectors(self):
        nodes = [node("nas", 5), node("pi", 6), {**node("vps", 7), "transport": "ssh"}]
        result = labmon_setup.acl_rule(hub_node="hub", hub_ip="192.0.2.1", nodes=nodes, collector_port=61208,
                                       dashboard_port=8187, logins=["you@example.com", "*"])
        policy = result["policy"]
        self.assertEqual(policy["hosts"]["labmon-hub"], "192.0.2.1/32")
        self.assertEqual(policy["hosts"]["labmon-nas"], f"{node('nas', 5)['tailscale_ipv4']}/32")
        self.assertNotIn("labmon-vps", policy["hosts"])  # read over SSH
        dashboard, collectors = policy["grants"]
        self.assertEqual(dashboard, {"src": ["you@example.com"], "dst": ["labmon-hub"], "ip": ["tcp:8187"]})
        self.assertEqual(collectors, {"src": ["labmon-hub"], "dst": ["labmon-nas", "labmon-pi"], "ip": ["tcp:61208"]})
        self.assertTrue(any("broader rule" in note for note in result["notes"]))

    def test_without_an_access_policy_every_member_reaches_the_dashboard(self):
        result = labmon_setup.acl_rule(hub_node="hub", hub_ip="192.0.2.1", nodes=[], collector_port=61208, dashboard_port=8187)
        self.assertEqual(result["policy"]["grants"], [{"src": ["autogroup:member"], "dst": ["labmon-hub"], "ip": ["tcp:8187"]}])


if __name__ == "__main__":
    unittest.main()
