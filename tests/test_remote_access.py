"""Tailscale identity, the access policy, and MCP over HTTP at /mcp."""
import contextlib
import http.client
import io
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

from support import TAILNET, node, registry

from dashboard_spec import default_spec
import serve
from serve import make_server
from tailnet_identity import LOCAL, TAGGED, AccessPolicy, Identity, TailnetIdentifier, parse_whois, role_at_least
from tracker_backend import build_node_config

ALICE = "alice@example.com"
BOB = "bob@example.com"


class IdentityTests(unittest.TestCase):
    def test_parse_whois_reads_the_user_and_ignores_tagged_devices(self):
        user = parse_whois({"UserProfile": {"LoginName": ALICE, "DisplayName": "Alice"}, "Node": {"ComputedName": "laptop"}})
        self.assertEqual(user, Identity(ALICE, "Alice", "laptop"))
        tagged = parse_whois({"UserProfile": {"LoginName": ALICE}, "Node": {"Tags": ["tag:server"], "Name": "ci.example."}})
        self.assertEqual(tagged.login, TAGGED)
        self.assertFalse(tagged.known)
        self.assertFalse(parse_whois(["not", "a", "dict"]).known)

    def test_policy_exact_login_then_anyone_never_for_local_or_tagged(self):
        policy = AccessPolicy(((ALICE, "write"), ("*", "read")))
        self.assertEqual(policy.role_for(Identity(ALICE)), "write")
        self.assertEqual(policy.role_for(Identity(BOB)), "read")
        self.assertIsNone(policy.role_for(Identity(LOCAL)))
        self.assertIsNone(policy.role_for(Identity(TAGGED)))
        self.assertIsNone(policy.role_for(Identity("")))
        self.assertEqual(AccessPolicy(((LOCAL, "write"),)).role_for(Identity(LOCAL)), "write")
        self.assertTrue(role_at_least("write", "propose"))
        self.assertFalse(role_at_least("read", "propose"))
        self.assertFalse(role_at_least(None, "read"))

    def test_identifier_asks_tailscale_once_per_address_and_never_for_loopback(self):
        calls = []

        def runner(argv, **kwargs):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, json.dumps({"UserProfile": {"LoginName": ALICE}}), "")
        identify = TailnetIdentifier("/usr/bin/tailscale", runner=runner, clock=lambda: 100.0)
        self.assertEqual(identify("192.0.2.7").login, ALICE)
        self.assertEqual(identify("192.0.2.7").login, ALICE)
        self.assertEqual(calls, [["/usr/bin/tailscale", "whois", "--json", "192.0.2.7"]])
        self.assertEqual(identify("127.0.0.1").login, LOCAL)
        self.assertEqual(identify("not-an-ip").login, "")
        self.assertEqual(len(calls), 1)

    def test_identifier_failures_are_unknown(self):
        def failing(argv, **kwargs):
            return subprocess.CompletedProcess(argv, 1, "", "no such peer")
        self.assertFalse(TailnetIdentifier("/usr/bin/tailscale", runner=failing)("192.0.2.8").known)
        self.assertFalse(TailnetIdentifier(None)("192.0.2.8").known)


class RemoteAccessTests(unittest.TestCase):
    """A real hub on loopback; ``self.caller`` stands in for what tailscale whois reports."""

    def start(self, users):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        config = base / "config.json"
        config.write_text(json.dumps({"tailnet_domain": TAILNET, "hub_node": "hub", "node_user": "labmon", "bind": "127.0.0.1",
                                      "state_dir": str(base / "state"), "registry": "nodes.json"}))
        (base / "nodes.json").write_text(json.dumps(registry(node("alpha", 1))))
        (base / "public").mkdir()
        (base / "public" / "index.html").write_text("<!doctype html><title>LabMon</title>")
        self.caller = Identity(ALICE, "Alice", "laptop")
        self.server = make_server("127.0.0.1", 0, base / "state", base / "public", fetcher=lambda url: {}, start_collector=False,
                                  node_config=build_node_config(registry(node("alpha", 1)), TAILNET, 61208),
                                  access=AccessPolicy(tuple(users.items())), identify=lambda address: self.caller,
                                  config_path=config)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (self.server.shutdown(), self.server.server_close(), thread.join(timeout=2)))
        self.port = self.server.server_address[1]

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request(method, path, json.dumps(body) if body is not None else None, {"Content-Type": "application/json", **(headers or {})})
        response = conn.getresponse()
        raw = response.read()
        conn.close()
        return response.status, (json.loads(raw) if raw else None), response

    def rpc(self, ident, method, params=None, headers=None):
        message = {"jsonrpc": "2.0", "id": ident, "method": method, **({"params": params} if params is not None else {})}
        return self.request("POST", "/mcp", message, {"MCP-Protocol-Version": "2025-06-18", **(headers or {})})

    def tool(self, name, arguments=None):
        status, reply, _ = self.rpc(9, "tools/call", {"name": name, "arguments": arguments or {}})
        self.assertEqual(status, 200)
        return reply["result"]["isError"], reply["result"]["structuredContent"]

    def test_without_a_policy_remote_mcp_is_off(self):
        self.start({})
        self.assertEqual(self.rpc(1, "ping")[0], 403)
        self.assertEqual(self.request("GET", "/mcp")[0], 405)
        self.assertEqual(self.request("GET", "/api/overview")[1]["viewer"]["identified"], False)

    def test_writer_can_propose_but_only_the_hub_applies(self):
        self.start({ALICE: "write"})
        status, reply, _ = self.rpc(1, "initialize", {"protocolVersion": "2025-06-18", "clientInfo": {"name": "claude-code"}})
        self.assertEqual((status, reply["result"]["protocolVersion"]), (200, "2025-06-18"))
        status, body, response = self.request("POST", "/mcp", {"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertEqual((status, body, response.getheader("Content-Length")), (202, None, "0"))
        error, proposed = self.tool("dashboard_propose", {"spec": default_spec(), "note": "Over HTTP"})
        self.assertFalse(error)
        _, shown = self.tool("dashboard_show", {"proposal_id": proposed["id"]})
        self.assertEqual(shown["author"], ALICE)  # Tailscale identity, not the client's claim
        names = {t["name"] for t in self.rpc(2, "tools/list")[1]["result"]["tools"]}
        self.assertIn("project_add", names)
        self.assertFalse({"dashboard_apply", "dashboard_rollback", "dashboard_reset"} & names)
        for name, arguments in (("dashboard_apply", {"proposal_id": proposed["id"]}), ("dashboard_rollback", {"version": 0}), ("dashboard_reset", {})):
            error, result = self.tool(name, arguments)
            self.assertEqual((error, result["error"]), (True, "forbidden"), name)
            self.assertIn("labmon dashboard apply", result["message"])
        _, history = self.tool("dashboard_history")
        self.assertEqual(history["versions"], [])  # nothing was applied

    def test_responses_forbid_framing(self):
        self.start({ALICE: "read"})
        for path in ("/index.html", "/api/overview", "/healthz"):
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
            self.addCleanup(conn.close)
            conn.request("GET", path)
            response = conn.getresponse()
            response.read()
            self.assertEqual(response.getheader("X-Frame-Options"), "DENY", path)
            self.assertIn("frame-ancestors 'none'", response.getheader("Content-Security-Policy"), path)

    def test_roles_limit_tools_and_web_writes(self):
        self.start({ALICE: "read", BOB: "propose"})
        names = {t["name"] for t in self.rpc(2, "tools/list")[1]["result"]["tools"]}
        self.assertIn("describe", names)
        self.assertNotIn("dashboard_propose", names)
        error, result = self.tool("dashboard_apply", {"proposal_id": "deadbeef"})
        self.assertEqual((error, result["error"]), (True, "forbidden"))
        status, body, _ = self.request("POST", "/api/projects", {"name": "Nope"}, {"Origin": f"http://127.0.0.1:{self.port}"})
        self.assertEqual((status, body["error"]["code"]), (403, "forbidden"))
        self.assertEqual(self.request("GET", "/api/overview")[1]["viewer"]["role"], "read")
        self.caller = Identity(BOB)
        names = {t["name"] for t in self.rpc(3, "tools/list")[1]["result"]["tools"]}
        self.assertIn("dashboard_propose", names)
        self.assertNotIn("dashboard_apply", names)

    def test_unlisted_or_unidentified_callers_see_nothing(self):
        self.start({ALICE: "write"})
        for caller in (Identity(BOB), Identity(""), Identity(TAGGED)):
            self.caller = caller
            self.assertEqual(self.request("GET", "/api/overview")[0], 403)
            self.assertEqual(self.request("GET", "/index.html")[0], 403)
            self.assertEqual(self.rpc(1, "ping")[0], 403)
        self.assertEqual(self.request("GET", "/healthz")[0], 200)

    def test_off_tailscale_the_refusal_says_why_and_still_refuses(self):
        self.start({ALICE: "write", "*": "read"})
        self.caller = Identity("")
        status, body, _ = self.request("GET", "/api/overview")
        self.assertEqual(status, 403)
        self.assertNotIn("not on Tailscale", body["error"]["message"])  # on Tailscale the plain refusal is right
        self.server.identifies_callers = False
        for path in ("/api/overview", "/index.html"):
            status, body, _ = self.request("GET", path)
            self.assertEqual(status, 403, path)
            self.assertIn("not on Tailscale", body["error"]["message"])
            self.assertIn('only "local" applies', body["error"]["message"])
            self.assertIn("#without-tailscale", body["error"]["message"])
        # A caller with a role that is too low gets the plain answer.
        self.start({LOCAL: "read"})
        self.server.identifies_callers = False
        self.caller = Identity(LOCAL, "This machine", "localhost")
        status, body, _ = self.request("POST", "/api/projects", {"name": "Nope"}, {"Origin": f"http://127.0.0.1:{self.port}"})
        self.assertEqual((status, body["error"]["message"]), (403, "local may not change this LabMon (role: read)."))

    def test_the_hub_warns_at_startup_when_its_policy_cannot_match(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            config = base / "config.json"
            config.write_text(json.dumps({"hub_node": "hub", "node_user": "labmon", "bind": "192.168.1.10",
                                          "state_dir": str(base / "state"), "access": {"users": {"local": "write"}}}))
            (base / "nodes.json").write_text(json.dumps(registry()))
            server = MagicMock()
            server.serve_forever.side_effect = KeyboardInterrupt
            server.__enter__.return_value = server
            err, out = io.StringIO(), io.StringIO()
            with patch.object(serve, "make_server", return_value=server), patch.object(serve, "tailscale_binary", return_value=None), \
                 contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
                self.assertEqual(serve.main(["--config", str(config)]), 0)
        self.assertIn("labmon: warning: bind is 192.168.1.10", err.getvalue())
        self.assertIn("#without-tailscale", err.getvalue())
        self.assertIs(server.identifies_callers, False)

    def test_origin_is_checked_when_sent_and_protocol_versions_are_enforced(self):
        self.start({ALICE: "write"})
        self.assertEqual(self.rpc(1, "ping", headers={"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.rpc(1, "ping", headers={"Origin": f"http://127.0.0.1:{self.port}"})[0], 200)
        self.assertEqual(self.rpc(1, "ping", headers={"MCP-Protocol-Version": "1999-01-01"})[0], 400)
        self.assertEqual(self.request("POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "ping"}, {"Host": "evil.example"})[0], 403)
        self.assertEqual(self.request("DELETE", "/mcp")[0], 405)


if __name__ == "__main__":
    unittest.main()
