"""The public MCP endpoint for chat apps: OAuth 2.1 with owner approval, read and propose only."""
import base64
import contextlib
import hashlib
import http.client
import io
import json
from pathlib import Path
import secrets
import socket
import tempfile
import threading
import time
import unittest
from urllib.parse import parse_qs, urlencode, urlsplit

from support import TAILNET, node, registry

import labmon
from dashboard_spec import default_spec
from labmon_config import ConfigError, parse_config
from oauth_store import MAX_REGISTRATIONS_PER_WINDOW, OAuthError, OAuthStore
import public_mcp
from public_mcp import make_public_server
from tracker_backend import TrackerStore

BASE = "https://hub.example-tailnet.ts.net"
REDIRECT = "https://chat.example.com/oauth/callback"


def pkce():
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


class PublicEndpointTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.config = base / "config.json"
        self.config.write_text(json.dumps({"tailnet_domain": TAILNET, "hub_node": "hub", "node_user": "labmon", "bind": "127.0.0.1",
                                           "state_dir": str(base / "state"), "registry": "nodes.json",
                                           "public_mcp": {"base_url": BASE, "port": 8188}}))
        (base / "nodes.json").write_text(json.dumps(registry(node("alpha", 1))))
        self.store = TrackerStore(base / "state")
        self.server = make_public_server(0, BASE, self.store, self.config)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (self.server.shutdown(), self.server.server_close(), thread.join(timeout=2)))
        self.oauth = OAuthStore(self.store)

    def call(self, method, path, body=None, headers=None, form=False):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=5)
        payload = urlencode(body) if form else (json.dumps(body) if body is not None else None)
        kind = "application/x-www-form-urlencoded" if form else "application/json"
        conn.request(method, path, payload, {"Content-Type": kind, **(headers or {})})
        response = conn.getresponse()
        raw = response.read()
        conn.close()
        try:
            data = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            data = raw.decode()
        return response.status, data, response

    def register(self, **extra):
        status, client, _ = self.call("POST", "/register", {"client_name": "Test app", "redirect_uris": [REDIRECT], **extra})
        self.assertEqual(status, 201)
        return client

    def authorize(self, client, challenge, state="xyz"):
        query = urlencode({"response_type": "code", "client_id": client["client_id"], "redirect_uri": REDIRECT, "state": state,
                           "code_challenge": challenge, "code_challenge_method": "S256", "resource": BASE + "/mcp"})
        status, _, response = self.call("GET", "/authorize?" + query)
        self.assertEqual(status, 302)
        wait = urlsplit(response.getheader("Location"))
        self.assertEqual(f"{wait.scheme}://{wait.netloc}", BASE)
        return wait.path + "?" + wait.query

    def approve_and_get_code(self, client, challenge, state="xyz"):
        wait = self.authorize(client, challenge, state)
        status, page, _ = self.call("GET", wait)
        self.assertEqual(status, 200)
        code = next(line for line in page.split("labmon connect approve ")[1:2])[:9]
        self.assertEqual(self.oauth.decide(code, approve=True)["status"], "approved")
        status, _, response = self.call("GET", wait)
        self.assertEqual(status, 302)
        location = urlsplit(response.getheader("Location"))
        self.assertEqual(f"{location.scheme}://{location.netloc}{location.path}", REDIRECT)
        params = {k: v[0] for k, v in parse_qs(location.query).items()}
        self.assertEqual((params["state"], params["iss"]), (state, BASE))
        return params["code"]

    def tokens(self, client, verifier, challenge):
        code = self.approve_and_get_code(client, challenge)
        status, tokens, _ = self.call("POST", "/token", {"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT,
                                                         "client_id": client["client_id"], "code_verifier": verifier}, form=True)
        self.assertEqual(status, 200, tokens)
        return code, tokens

    def mcp(self, token, method, params=None):
        message = {"jsonrpc": "2.0", "id": 1, "method": method, **({"params": params} if params is not None else {})}
        return self.call("POST", "/mcp", message, {"Authorization": f"Bearer {token}", "MCP-Protocol-Version": "2025-06-18"})

    def test_metadata_points_clients_to_the_authorization_server(self):
        _, resource, _ = self.call("GET", "/.well-known/oauth-protected-resource/mcp")
        self.assertEqual((resource["resource"], resource["authorization_servers"]), (BASE + "/mcp", [BASE]))
        _, meta, _ = self.call("GET", "/.well-known/oauth-authorization-server")
        self.assertEqual(meta["code_challenge_methods_supported"], ["S256"])
        self.assertEqual(meta["registration_endpoint"], BASE + "/register")

    def test_full_flow_gives_read_and_propose_but_never_apply(self):
        verifier, challenge = pkce()
        _, tokens = self.tokens(self.register(), verifier, challenge)
        status, reply, _ = self.mcp(tokens["access_token"], "tools/list")
        names = {tool["name"] for tool in reply["result"]["tools"]}
        self.assertIn("dashboard_propose", names)
        self.assertFalse({"dashboard_apply", "dashboard_rollback", "project_add", "task_delete"} & names)
        status, reply, _ = self.mcp(tokens["access_token"], "tools/call", {"name": "dashboard_propose", "arguments": {"spec": default_spec(), "note": "From chat"}})
        proposal = reply["result"]["structuredContent"]
        self.assertTrue(proposal["ok"])
        _, reply, _ = self.mcp(tokens["access_token"], "tools/call", {"name": "dashboard_apply", "arguments": {"proposal_id": proposal["id"]}})
        self.assertEqual(reply["result"]["structuredContent"]["error"], "forbidden")
        _, reply, _ = self.mcp(tokens["access_token"], "tools/call", {"name": "dashboard_show", "arguments": {"proposal_id": proposal["id"]}})
        self.assertEqual(reply["result"]["structuredContent"]["author"], "Test app (public MCP)")

    def test_requests_without_a_valid_token_get_401_with_metadata(self):
        status, _, response = self.call("POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "ping"})
        self.assertEqual(status, 401)
        self.assertIn('resource_metadata="https://hub.example-tailnet.ts.net/.well-known/oauth-protected-resource"', response.getheader("WWW-Authenticate"))
        self.assertEqual(self.mcp("forged-token", "ping")[0], 401)

    def test_codes_need_the_right_verifier_and_work_once(self):
        verifier, challenge = pkce()
        client = self.register()
        code = self.approve_and_get_code(client, challenge)
        form = {"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT, "client_id": client["client_id"]}
        status, error, _ = self.call("POST", "/token", {**form, "code_verifier": pkce()[0]}, form=True)
        self.assertEqual((status, error["error"]), (400, "invalid_grant"))
        status, error, _ = self.call("POST", "/token", {**form, "code_verifier": verifier}, form=True)
        self.assertEqual(error["error"], "invalid_grant")  # the failed attempt used the code up

    def test_refresh_tokens_rotate(self):
        verifier, challenge = pkce()
        client = self.register()
        _, tokens = self.tokens(client, verifier, challenge)
        form = {"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"], "client_id": client["client_id"]}
        status, fresh, _ = self.call("POST", "/token", form, form=True)
        self.assertEqual(status, 200)
        self.assertNotEqual(fresh["access_token"], tokens["access_token"])
        self.assertEqual(self.call("POST", "/token", form, form=True)[1]["error"], "invalid_grant")

    def test_denied_and_revoked_apps_get_nothing(self):
        verifier, challenge = pkce()
        client = self.register()
        wait = self.authorize(client, challenge)
        code = self.oauth.overview()["pending"][0]["code"]
        self.oauth.decide(code, approve=False)
        _, _, response = self.call("GET", wait)
        self.assertIn("error=access_denied", response.getheader("Location"))
        _, tokens = self.tokens(client, verifier, challenge)
        self.oauth.revoke(client["client_id"])
        self.assertEqual(self.mcp(tokens["access_token"], "ping")[0], 401)

    def test_dashboard_is_never_served_and_bad_requests_are_refused(self):
        for path in ("/", "/index.html", "/api/overview", "/api/dashboard"):
            self.assertEqual(self.call("GET", path)[0], 404, path)
        self.assertEqual(self.call("GET", "/.well-known/oauth-authorization-server", headers={"Host": "evil.example"})[0], 403)
        status, error, _ = self.call("POST", "/register", {"client_name": "x", "redirect_uris": ["http://evil.example/cb"]})
        self.assertEqual((status, error["error"]), (400, "invalid_redirect_uri"))
        client = self.register()
        status, page, response = self.call("GET", "/authorize?" + urlencode({"response_type": "code", "client_id": client["client_id"],
                                                                              "redirect_uri": REDIRECT, "state": "s"}))
        # PKCE is required, and the error stays on this page: never a redirect to an unapproved app (open redirect).
        self.assertEqual((status, response.getheader("Location")), (400, None))
        self.assertIn("PKCE", page)

    def test_wait_page_and_owner_list_show_where_the_app_returns(self):
        client = self.register(client_name="Claude")
        wait = self.authorize(client, pkce()[1])
        _, page, _ = self.call("GET", wait)
        self.assertIn("returns to <strong>chat.example.com</strong>", page)
        self.assertEqual(self.oauth.overview()["pending"][0]["returns_to"], "chat.example.com")

    def test_each_app_may_have_two_requests_waiting(self):
        client = self.register()
        self.authorize(client, pkce()[1])
        self.authorize(client, pkce()[1])
        query = urlencode({"response_type": "code", "client_id": client["client_id"], "redirect_uri": REDIRECT, "state": "s",
                           "code_challenge": pkce()[1], "code_challenge_method": "S256"})
        status, page, response = self.call("GET", "/authorize?" + query)
        self.assertEqual((status, response.getheader("Location")), (429, None))

    def test_unused_apps_are_forgotten_and_registration_is_rate_limited(self):
        now = [1000.0]
        oauth = OAuthStore(self.store, clock=lambda: now[0])
        body = {"client_name": "x", "redirect_uris": [REDIRECT]}
        approved = oauth.register(body)["client_id"]
        request = oauth.start(approved, REDIRECT, "s", pkce()[1])
        oauth.decide(request["user_code"], approve=True)
        ignored = oauth.register(body)["client_id"]
        for _ in range(MAX_REGISTRATIONS_PER_WINDOW - 2):
            oauth.register(body)
        with self.assertRaises(OAuthError) as caught:
            oauth.register(body)
        self.assertEqual(caught.exception.status, 429)
        now[0] += 2 * 3600
        oauth.register(body)  # the window has passed and unused apps were forgotten
        ids = {app["client_id"] for app in oauth.overview()["apps"]}
        self.assertIn(approved, ids)
        self.assertNotIn(ignored, ids)
        self.assertEqual(len(ids), 2)

    def test_slow_clients_time_out_and_connections_are_capped(self):
        class QuickHandler(public_mcp.PublicHandler):
            timeout = 0.5
        server = public_mcp.BoundedHTTPServer(("127.0.0.1", 0), QuickHandler, max_connections=1)
        server.base_url, server.allowed_hosts = BASE, frozenset({"127.0.0.1"})
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join(timeout=2)))
        stalled = socket.create_connection(server.server_address, timeout=5)
        self.addCleanup(stalled.close)
        stalled.sendall(b"GET /.well-known/oauth-authorization-server HTTP/1.0\r\n")  # never finishes its headers
        time.sleep(0.1)
        with socket.create_connection(server.server_address, timeout=5) as second:
            self.assertTrue(second.recv(200).startswith(b"HTTP/1.0 503"))  # the only slot is taken
        self.assertEqual(stalled.recv(200), b"")  # dropped after the timeout, which frees the slot
        conn = http.client.HTTPConnection(*server.server_address, timeout=5)
        conn.request("GET", "/.well-known/oauth-authorization-server")
        self.assertEqual(conn.getresponse().status, 200)
        conn.close()
        self.assertEqual(public_mcp.PublicHandler.timeout, public_mcp.REQUEST_TIMEOUT_SECONDS)

    def test_confidential_clients_must_authenticate(self):
        verifier, challenge = pkce()
        client = self.register(token_endpoint_auth_method="client_secret_basic")
        self.assertIn("client_secret", client)
        code = self.approve_and_get_code(client, challenge)
        form = {"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT, "code_verifier": verifier, "client_id": client["client_id"]}
        self.assertEqual(self.call("POST", "/token", form, form=True)[0], 401)
        verifier, challenge = pkce()
        code = self.approve_and_get_code(client, challenge)
        basic = base64.b64encode(f"{client['client_id']}:{client['client_secret']}".encode()).decode()
        status, _, _ = self.call("POST", "/token", {**form, "code": code, "code_verifier": verifier}, {"Authorization": f"Basic {basic}"}, form=True)
        self.assertEqual(status, 200)

    def test_owner_commands_list_approve_and_revoke(self):
        client = self.register()
        self.authorize(client, pkce()[1])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            labmon.main(["--config", str(self.config), "connect", "list"])
        listed = json.loads(out.getvalue())
        self.assertEqual((listed["enabled"], listed["url"], listed["pending"][0]["app"]), (True, BASE + "/mcp", "Test app"))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            labmon.main(["--config", str(self.config), "connect", "approve", listed["pending"][0]["code"].lower().replace("-", "")])
        self.assertEqual(json.loads(out.getvalue())["status"], "approved")


class ConfigTests(unittest.TestCase):
    def test_public_mcp_config_is_strict(self):
        base = {"tailnet_domain": TAILNET, "hub_node": "hub", "node_user": "ops"}
        self.assertIsNone(parse_config(base, Path("/tmp")).public_mcp)
        self.assertEqual(parse_config({**base, "public_mcp": {"base_url": BASE + "/", "port": 8188}}, Path("/tmp")).public_mcp.base_url, BASE)
        for bad in ({"base_url": "http://hub.example/", "port": 8188}, {"base_url": BASE + "/mcp", "port": 8188},
                    {"base_url": BASE, "port": 8187}, {"base_url": BASE}):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                parse_config({**base, "public_mcp": bad}, Path("/tmp"))


if __name__ == "__main__":
    unittest.main()
