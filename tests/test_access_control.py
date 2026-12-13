"""Access tokens, tagged devices, tailscale serve, public origins, an open hub's Settings, and agent settings off Tailscale."""
import http.client
import json
import os
from pathlib import Path
import stat
import tarfile
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from support import TAILNET, node, registry

import access_tokens
from access_tokens import AccessTokens, TokenError, add_token, list_tokens, read_tokens, revoke_token
from dashboard_spec import default_spec
from labmon_config import ConfigError, access_problems, identifies_callers, load_config, parse_config
import labmon_ops as ops
import serve
from serve import make_server
from tailnet_identity import LOCAL, TAGGED, AccessPolicy, Identity, parse_whois
from tracker_backend import build_node_config

ALICE = "alice@example.com"
BOB = "bob@example.com"
BASE = {"tailnet_domain": TAILNET, "hub_node": "hub", "node_user": "ops"}


class TokenStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "access-tokens.json"

    def test_tokens_are_stored_hashed_privately_and_listed_without_secrets(self):
        token = add_token(self.path, "ci", "write")
        self.assertTrue(token.startswith("lmt_") and len(token) > 40)
        raw = self.path.read_text()
        self.assertNotIn(token, raw)
        self.assertIn(access_tokens.digest(token), raw)
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        listed = list_tokens(self.path)
        self.assertEqual([(t["name"], t["role"]) for t in listed], [("ci", "write")])
        self.assertNotIn("sha256", json.dumps(listed))
        self.assertNotEqual(add_token(self.path, "kiosk", "read"), token)

    def test_bad_names_roles_and_duplicates_are_refused(self):
        add_token(self.path, "ci", "read")
        for name, role in (("ci", "read"), ("Has Space", "read"), ("", "read"), ("ok", "admin"), ("x" * 64, "read")):
            with self.subTest(name=name, role=role), self.assertRaises(TokenError):
                add_token(self.path, name, role)
        self.assertFalse(revoke_token(self.path, "nope"))
        self.assertTrue(revoke_token(self.path, "ci"))
        self.assertEqual(list_tokens(self.path), [])

    def test_the_hub_reloads_the_file_and_fails_closed_when_it_is_broken(self):
        tokens = AccessTokens(self.path)
        self.assertIsNone(tokens.check("lmt_anything"))  # no file: no tokens
        token = add_token(self.path, "ci", "propose")
        self.assertEqual(tokens.check(token), ("ci", "propose"))
        for wrong in (token + "x", token[4:], "", None, "lmt_" + "a" * 300):
            self.assertIsNone(tokens.check(wrong))
        revoke_token(self.path, "ci")
        self.assertIsNone(tokens.check(token))
        token = add_token(self.path, "ci", "write")
        self.path.write_text("{not json")
        self.assertIsNone(tokens.check(token))
        self.assertIn("not valid JSON", tokens.error)
        self.path.write_text(json.dumps({"tokens": {"ci": {"role": "root", "sha256": access_tokens.digest(token)}}}))
        self.assertIsNone(tokens.check(token))
        with self.assertRaises(TokenError):
            read_tokens(self.path)


    def test_a_token_file_others_can_write_accepts_no_token(self):
        tokens = AccessTokens(self.path)
        token = add_token(self.path, "ci", "write")
        self.assertEqual(tokens.check(token), ("ci", "write"))
        os.chmod(self.path, 0o620)  # group-writable: someone else could add a token of their own
        self.assertIsNone(tokens.check(token))
        self.assertIn("can be changed by other users", tokens.error)
        os.chmod(self.path, 0o644)  # readable only: it holds hashes, so that is fine
        self.assertEqual(tokens.check(token), ("ci", "write"))
        self.assertIsNone(tokens.error)
        with patch("os.getuid", return_value=os.getuid() + 1):
            self.assertIn("belongs to another user", access_tokens.unsafe_file(self.path))

    def test_tokens_made_at_the_same_time_are_all_kept(self):
        names = [f"agent-{n}" for n in range(12)]
        threads = [threading.Thread(target=add_token, args=(self.path, name, "read")) for name in names]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertEqual(sorted(t["name"] for t in list_tokens(self.path)), sorted(names))


class TagAndConfigTests(unittest.TestCase):
    def test_whois_keeps_a_tagged_devices_tags_and_tag_entries_give_roles(self):
        tagged = parse_whois({"UserProfile": {"LoginName": "tagged-devices"},
                              "Node": {"Tags": ["tag:server", "tag:ci", 7], "ComputedName": "builder"}})
        self.assertEqual((tagged.login, tagged.tags, tagged.node), (TAGGED, ("tag:ci", "tag:server"), "builder"))
        self.assertEqual(tagged.label, "builder (tag:ci, tag:server)")
        self.assertEqual(tagged.author, tagged.label)
        crowded = Identity(TAGGED, node="nas-backup-01", tags=tuple(f"tag:backup-target-{n}" for n in range(20)))
        self.assertGreater(len(crowded.label), 80)
        self.assertEqual(len(crowded.author), 80)
        self.assertTrue(crowded.author.startswith("nas-backup-01 (tag:backup-target-0") and crowded.author.endswith("..."))
        self.assertLessEqual(len(Identity("a" * 200 + "@example.com").author), 80)
        policy = AccessPolicy(((ALICE, "write"), ("*", "read"), ("tag:ci", "write"), ("tag:server", "read")))
        self.assertEqual(policy.role_for(tagged), "write")  # the highest of its tags
        self.assertEqual(policy.role_for(Identity(TAGGED, node="kiosk", tags=("tag:wall",))), None)  # "*" never covers a tag
        self.assertEqual(policy.role_for(Identity(TAGGED)), None)
        self.assertEqual(AccessPolicy((("tag:wall", "read"),)).role_for(Identity(TAGGED, tags=("tag:wall",))), "read")
        # A user can never pick up a tag's role, and a token's role never comes from the table.
        self.assertIsNone(AccessPolicy((("tag:wall", "read"),)).role_for(Identity("tag:wall")))
        self.assertIsNone(AccessPolicy((("token:ci", "write"),)).role_for(Identity("token:ci")))

    def test_access_accepts_tags_tokens_and_tailscale_serve_strictly(self):
        access = parse_config({**BASE, "access": {"users": {ALICE: "write", "tag:ci": "write"}}}, Path("/srv/labmon")).access
        self.assertEqual(dict(access.users), {ALICE: "write", "tag:ci": "write"})
        self.assertEqual(access.tokens_file, "/srv/labmon/access-tokens.json")  # default, next to the config
        self.assertFalse(access.tailscale_serve)
        custom = parse_config({**BASE, "access": {"users": {ALICE: "read"}, "tokens": "secret/t.json"}}, Path("/srv")).access
        self.assertEqual(custom.tokens_file, "/srv/secret/t.json")
        served = parse_config({**BASE, "bind": "127.0.0.1", "access": {"users": {ALICE: "write"}, "tailscale_serve": True}}, Path("/srv")).access
        self.assertTrue(served.tailscale_serve)
        for bad, bind in (({"users": {"tag:": "read"}}, "tailscale"), ({"users": {"tag:has space": "read"}}, "tailscale"),
                          ({"users": {"token:ci": "write"}}, "tailscale"), ({"users": {"tag:ci": "admin"}}, "tailscale"),
                          ({"tokens": "t.json"}, "tailscale"), ({"users": {ALICE: "read"}, "tokens": ""}, "tailscale"),
                          ({"users": {ALICE: "read"}, "tailscale_serve": "yes"}, "127.0.0.1"),
                          ({"users": {ALICE: "read"}, "tailscale_serve": True}, "tailscale"),
                          ({"users": {ALICE: "read"}, "tailscale_serve": True}, "192.168.1.10")):
            with self.subTest(bad=bad, bind=bind), self.assertRaises(ConfigError):
                parse_config({**BASE, "bind": bind, "access": bad}, Path("/tmp"))

    def test_tailscale_serve_identifies_callers_and_local_is_reported(self):
        self.assertTrue(identifies_callers("127.0.0.1", tailscale_serve=True))
        self.assertFalse(identifies_callers("127.0.0.1"))
        with tempfile.TemporaryDirectory() as temp:
            document = {**BASE, "bind": "127.0.0.1", "state_dir": temp, "public_origins": [f"https://hub.{TAILNET}"],
                        "access": {"users": {ALICE: "write", "local": "write"}, "tailscale_serve": True}}
            config = parse_config(document, Path(temp))
            found = access_problems(config)
            self.assertEqual(len(found), 1)
            self.assertIn('"local" never matches', found[0][0])
            document["access"]["users"].pop("local")
            self.assertEqual(access_problems(parse_config(document, Path(temp))), [])
            # Without public_origins the serve address is refused and agents get a URL they cannot reach.
            document.pop("public_origins")
            found = access_problems(parse_config(document, Path(temp)))
            self.assertEqual(len(found), 1)
            self.assertIn("public_origins is empty", found[0][0])
            self.assertIn(f"https://hub.{TAILNET}", found[0][1])
            # Another proxy on the hub passes a client's own Tailscale-User-Login on unless told not to.
            document["public_origins"] = [f"https://hub.{TAILNET}", "https://labmon.lan"]
            found = access_problems(parse_config(document, Path(temp)))
            self.assertEqual(len(found), 1)
            self.assertIn("https://labmon.lan", found[0][0])
            self.assertIn("Tailscale-User-Login", found[0][1])

    def test_public_origins_on_a_hub_bound_to_tailscale_are_reported(self):
        with tempfile.TemporaryDirectory() as temp:
            document = {**BASE, "state_dir": temp, "public_origins": [f"https://hub.{TAILNET}"], "access": {"users": {ALICE: "write"}}}
            found = access_problems(parse_config(document, Path(temp)))
            self.assertEqual(len(found), 1)
            self.assertIn("127.0.0.1", found[0][1])
            document.pop("public_origins")
            self.assertEqual(access_problems(parse_config(document, Path(temp))), [])

    def test_a_lan_hub_with_tokens_is_an_agents_only_hub_and_not_reported(self):
        with tempfile.TemporaryDirectory() as temp:
            document = {**BASE, "tailnet_domain": None, "bind": "192.168.1.10", "state_dir": temp, "access": {"users": {"local": "read"}}}
            document.pop("tailnet_domain")
            found = access_problems(parse_config(document, Path(temp)))
            self.assertEqual(len(found), 1)
            self.assertIn("access tokens", found[0][1])
            (Path(temp) / "access-tokens.json").write_text("{broken")  # a broken file has no tokens: still reported
            self.assertEqual(len(access_problems(parse_config(document, Path(temp)))), 1)
            add_token(Path(temp) / "access-tokens.json.new", "ci", "write")
            os.replace(Path(temp) / "access-tokens.json.new", Path(temp) / "access-tokens.json")
            self.assertEqual(access_problems(parse_config(document, Path(temp))), [])

    def test_public_origins_are_validated_and_normalised(self):
        config = parse_config({**BASE, "public_origins": ["https://Hub.Example-Tailnet.ts.net/", "https://example.com/labmon/",
                                                          "http://192.168.1.5:8080", "https://hub.example-tailnet.ts.net"]}, Path("/tmp"))
        self.assertEqual(config.public_origins, ("https://hub.example-tailnet.ts.net", "https://example.com/labmon", "http://192.168.1.5:8080"))
        self.assertEqual(parse_config(BASE, Path("/tmp")).public_origins, ())
        for bad in ("hub.example", "ftp://hub.example", "https://user@hub.example", "https://hub.example/?q=1", "https://hub.example/#x",
                    "https://hub.example:99999", "https://hub.example/a b", 7):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                parse_config({**BASE, "public_origins": [bad]}, Path("/tmp"))
        with self.assertRaises(ConfigError):
            parse_config({**BASE, "public_origins": "https://hub.example"}, Path("/tmp"))


class AccessHTTPTests(unittest.TestCase):
    """A real hub on loopback. ``self.caller`` stands in for tailscale whois; ``self.loopback`` for where a caller connects from."""

    def start(self, users, tailscale_serve=False, public_origins=(), tokens=True):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        config = base / "config.json"
        document = {"tailnet_domain": TAILNET, "hub_node": "hub", "node_user": "labmon", "bind": "127.0.0.1",
                    "state_dir": str(base / "state"), "registry": "nodes.json"}
        if users:
            document["access"] = {"users": users, **({"tailscale_serve": True} if tailscale_serve else {})}
        config.write_text(json.dumps(document))
        (base / "nodes.json").write_text(json.dumps(registry(node("alpha", 1))))
        (base / "public").mkdir()
        (base / "public" / "index.html").write_text("<!doctype html><title>LabMon</title>")
        self.tokens = base / "access-tokens.json"
        policy = AccessPolicy(tuple(sorted(users.items())), tokens_file=str(self.tokens) if tokens else "",
                              tailscale_serve=tailscale_serve) if users else AccessPolicy()
        self.caller = Identity(ALICE, "Alice", "laptop")
        self.loopback = True
        self.server = make_server("127.0.0.1", 0, base / "state", base / "public", fetcher=lambda url: {}, start_collector=False,
                                  node_config=build_node_config(registry(node("alpha", 1)), TAILNET, 61208), access=policy,
                                  identify=lambda address: self.caller, config_path=config, public_origins=public_origins)
        patcher = patch.object(serve.OverviewHandler, "_from_hub_machine", lambda handler: self.loopback)
        patcher.start()
        self.addCleanup(patcher.stop)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (self.server.shutdown(), self.server.server_close(), thread.join(timeout=2)))
        self.port = self.server.server_address[1]
        self.origin = {"Origin": f"http://127.0.0.1:{self.port}"}

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request(method, path, json.dumps(body) if body is not None else None, {"Content-Type": "application/json", **(headers or {})})
        response = conn.getresponse()
        raw = response.read()
        conn.close()
        try:
            document = json.loads(raw) if raw else None
        except ValueError:
            document = raw.decode()
        return response.status, document, response

    def rpc(self, method, params=None, headers=None):
        message = {"jsonrpc": "2.0", "id": 1, "method": method, **({"params": params} if params is not None else {})}
        return self.request("POST", "/mcp", message, {"MCP-Protocol-Version": "2025-06-18", **(headers or {})})

    @staticmethod
    def bearer(token):
        return {"Authorization": f"Bearer {token}"}

    # ---- access tokens -------------------------------------------------------------

    def test_a_token_gives_its_role_before_whois_and_a_wrong_one_is_refused(self):
        self.start({ALICE: "write"})
        writer, reader = add_token(self.tokens, "ci", "write"), add_token(self.tokens, "wall", "read")
        self.caller = Identity("")  # Tailscale knows nothing about this caller
        self.assertEqual(self.rpc("ping")[0], 403)
        names = {t["name"] for t in self.rpc("tools/list", headers=self.bearer(writer))[1]["result"]["tools"]}
        self.assertIn("agent_report", names)
        names = {t["name"] for t in self.rpc("tools/list", headers=self.bearer(reader))[1]["result"]["tools"]}
        self.assertNotIn("project_add", names)
        status, viewer, _ = self.request("GET", "/api/overview", headers=self.bearer(reader))
        self.assertEqual((status, viewer["viewer"]["login"], viewer["viewer"]["role"]), (200, "token:wall", "read"))
        # A wrong token never falls back to the whois identity, even one with write.
        self.caller = Identity(ALICE)
        for headers in (self.bearer("lmt_wrong"), self.bearer(writer + "x")):
            status, body, response = self.rpc("ping", headers=headers)
            self.assertEqual((status, body["error"]["code"]), (401, "invalid_token"), headers)
            self.assertEqual(response.getheader("WWW-Authenticate"), 'Bearer error="invalid_token"')
            self.assertNotIn(writer, json.dumps(body))
            self.assertNotIn("token file", body["error"]["message"])
        self.assertEqual(self.request("GET", "/api/overview", headers=self.bearer("lmt_wrong"))[0], 401)
        # Another scheme (a proxy's Basic login) is not LabMon's: the caller is identified as usual.
        self.assertEqual(self.rpc("ping", headers={"Authorization": "Basic dXNlcjpwdw=="})[0], 200)
        revoke_token(self.tokens, "ci")
        self.assertEqual(self.rpc("ping", headers=self.bearer(writer))[0], 401)
        # A broken token file accepts no token, and the refusal says the file is the problem.
        self.tokens.write_text("{broken")
        status, body, _ = self.rpc("ping", headers=self.bearer(reader))
        self.assertEqual(status, 401)
        self.assertIn("token file has an error", body["error"]["message"])

    def test_token_writes_need_the_role_and_may_skip_the_origin(self):
        self.start({ALICE: "write"})
        writer, reader = add_token(self.tokens, "ci", "write"), add_token(self.tokens, "wall", "read")
        self.caller = Identity("")
        status, created, _ = self.request("POST", "/api/projects", {"name": "From CI"}, self.bearer(writer))
        self.assertEqual(status, 201)
        _, activity, _ = self.request("GET", "/api/activity", headers=self.bearer(writer))
        self.assertIn("token:ci", json.dumps(activity))
        status, body, _ = self.request("POST", "/api/projects", {"name": "Nope"}, self.bearer(reader))
        self.assertEqual((status, body["error"]["message"]), (403, "token:wall may not change this LabMon (role: read)."))
        # A foreign Origin is still refused, and without a token the Origin is still required.
        self.assertEqual(self.request("POST", "/api/projects", {"name": "Nope"}, {**self.bearer(writer), "Origin": "https://evil.example"})[0], 403)
        self.caller = Identity(ALICE)
        self.assertEqual(self.request("POST", "/api/projects", {"name": "Nope"})[0], 403)

    def test_alert_mutes_take_the_same_token_and_role_checks(self):
        # Integration seam: the alerts group's /api/alerts/mutes goes through the central auth hook.
        self.start({ALICE: "write"})
        writer, proposer = add_token(self.tokens, "ci", "write"), add_token(self.tokens, "bot", "propose")
        self.caller = Identity("")
        self.assertEqual(self.request("POST", "/api/alerts/mutes", {"node": "alpha", "hours": 1}, self.origin)[0], 403)
        status, body, _ = self.request("POST", "/api/alerts/mutes", {"node": "alpha", "hours": 1}, self.bearer(proposer))
        self.assertEqual((status, body["error"]["message"]), (403, "token:bot may not change this LabMon (role: propose)."))
        self.assertEqual(self.request("POST", "/api/alerts/mutes", {"node": "alpha", "hours": 1}, self.bearer("lmt_wrong"))[0], 401)
        status, made, _ = self.request("POST", "/api/alerts/mutes", {"node": "alpha", "hours": 1}, self.bearer(writer))
        self.assertEqual((status, made["mute"]["author"]), (201, "token:ci"))
        self.assertEqual(self.request("DELETE", f"/api/alerts/mutes/{made['mute']['id']}", None, self.bearer(proposer))[0], 403)
        self.assertEqual(self.request("DELETE", f"/api/alerts/mutes/{made['mute']['id']}", None, self.bearer(writer))[0], 200)

    def test_tokens_mean_nothing_without_a_policy_and_cannot_be_made_there(self):
        self.start({})
        self.assertEqual(self.rpc("ping", headers=self.bearer("lmt_x"))[0], 403)  # remote MCP stays off
        self.assertIsNone(self.server.tokens)
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp) / "config.json"
            config.write_text(json.dumps({**BASE, "state_dir": temp, "registry": "nodes.json"}))
            (Path(temp) / "nodes.json").write_text(json.dumps(registry()))
            ctx = ops.Context(config, "tester")
            with self.assertRaises(ops.OpError):
                ops.token_add(ctx, "ci", "write")
            config.write_text(json.dumps({**BASE, "state_dir": temp, "registry": "nodes.json", "access": {"users": {ALICE: "write"}}}))
            ctx = ops.Context(config, "tester")
            made = ops.token_add(ctx, "ci", "read")
            self.assertEqual(AccessTokens(Path(temp) / "access-tokens.json").check(made["token"]), ("ci", "read"))
            self.assertEqual([t["name"] for t in ops.token_list(ctx)["tokens"]], ["ci"])
            self.assertNotIn(made["token"], json.dumps(ops.token_list(ctx)))
            with tarfile.open(ops.backup(ctx, str(Path(temp) / "backup.tar.gz"))["backup"]) as archive:
                member = next(m for m in archive.getmembers() if m.name.endswith("/access-tokens.json"))
                self.assertNotIn(made["token"], archive.extractfile(member).read().decode())  # only its hash
            self.assertEqual(ops.token_revoke(ctx, "ci")["revoked"], "ci")
            with self.assertRaises(ops.OpError):
                ops.token_revoke(ctx, "ci")

    # ---- tagged devices -----------------------------------------------------------

    def test_a_tag_entry_lets_a_tagged_device_in_and_the_refusal_names_it(self):
        self.start({ALICE: "write", "*": "read", "tag:ci": "write"})
        self.caller = Identity(TAGGED, "Tagged Devices", "builder", ("tag:ci",))
        status, overview, _ = self.request("GET", "/api/overview")
        self.assertEqual((status, overview["viewer"]["role"], overview["viewer"]["tags"]), (200, "write", ["tag:ci"]))
        self.assertEqual(self.request("POST", "/api/projects", {"name": "From the builder"}, self.origin)[0], 201)
        _, activity, _ = self.request("GET", "/api/activity")
        self.assertIn("builder (tag:ci)", json.dumps(activity))
        self.caller = Identity(TAGGED, "Tagged Devices", "kiosk", ("tag:wall",))
        status, body, _ = self.request("GET", "/api/overview")
        self.assertEqual(status, 403)
        message = body["error"]["message"]
        self.assertTrue(message.startswith("kiosk (tag:wall) may not view this LabMon."), message)
        self.assertIn('"tag:wall": "read"', message)
        self.assertEqual(self.rpc("ping")[0], 403)

    def test_a_device_with_many_tags_can_still_propose(self):
        tags = tuple(sorted(f"tag:backup-target-{n}" for n in range(20)))
        self.start({ALICE: "write", "tag:backup-target-3": "propose"})
        self.caller = Identity(TAGGED, "Tagged Devices", "nas-backup-01", tags)
        status, reply, _ = self.rpc("tools/call", {"name": "dashboard_propose", "arguments": {"spec": default_spec(), "note": "From the NAS"}})
        self.assertEqual(status, 200)
        self.assertFalse(reply["result"]["isError"], reply)
        proposal = reply["result"]["structuredContent"]["id"]
        _, shown, _ = self.rpc("tools/call", {"name": "dashboard_show", "arguments": {"proposal_id": proposal}})
        author = shown["result"]["structuredContent"]["author"]
        self.assertTrue(author.startswith("nas-backup-01 (tag:") and len(author) <= 80, author)

    # ---- tailscale serve --------------------------------------------------------------

    def test_tailscale_serve_login_is_trusted_only_on_loopback_and_only_when_on(self):
        login = {"Tailscale-User-Login": ALICE, "Tailscale-User-Name": "Alice"}
        self.start({ALICE: "write", BOB: "read", "local": "write"}, tailscale_serve=True)
        self.caller = Identity(LOCAL, "This machine", "localhost")  # what whois would say for loopback; never asked
        status, overview, _ = self.request("GET", "/api/overview", headers=login)
        self.assertEqual((status, overview["viewer"]["login"], overview["viewer"]["role"]), (200, ALICE, "write"))
        self.assertEqual(self.request("GET", "/api/overview", headers={"Tailscale-User-Login": BOB})[1]["viewer"]["role"], "read")
        # No login header (a tagged device or Funnel through serve): not "local", refused.
        status, body, _ = self.request("GET", "/api/overview")
        self.assertEqual(status, 403)
        self.assertIn("tailscale serve", body["error"]["message"])
        for forged in ("local", "tagged-devices", "tag:ci", "token:ci", "*", "  "):
            self.assertEqual(self.request("GET", "/api/overview", headers={"Tailscale-User-Login": forged})[0], 403, forged)
        # A long login still fits the author field of a proposal.
        long_login = "a" * 200 + "@example.com"
        self.server.access = AccessPolicy(((ALICE, "write"), (long_login, "propose")), tailscale_serve=True)
        status, created, _ = self.request("POST", "/api/dashboard/proposals", {"spec": default_spec(), "note": "Long login", "baseVersion": 0},
                                          {"Tailscale-User-Login": long_login, **self.origin})
        self.assertEqual(status, 201, created)
        self.server.access = AccessPolicy(((ALICE, "write"), (BOB, "read"), ("local", "write")), tailscale_serve=True)
        # Off loopback the header means nothing: whois decides.
        self.loopback = False
        self.caller = Identity(BOB)
        self.assertEqual(self.request("GET", "/api/overview", headers=login)[1]["viewer"]["login"], BOB)

    def test_serve_and_funnel_headers_are_not_trusted_and_not_identified_when_tailscale_serve_is_off(self):
        # tailscale serve in front of a hub that does not read its header: every caller would get "local"
        # (or whois of the hub's own address). The login is never trusted, and the caller is not identified.
        self.start({ALICE: "write", "local": "read"})
        self.caller = Identity(LOCAL, "This machine", "localhost")
        self.assertEqual(self.request("GET", "/api/overview")[1]["viewer"]["role"], "read")
        for headers in ({"Tailscale-User-Login": ALICE}, {"Tailscale-Funnel-Request": "?1"}):
            status, body, _ = self.request("GET", "/api/overview", headers=headers)
            self.assertEqual(status, 403, headers)
            self.assertIn("access.tailscale_serve", body["error"]["message"])

    def test_a_proxy_on_the_hubs_own_tailscale_address_gets_no_identity(self):
        # bind "tailscale" with `tailscale serve http://<hub-tailscale-ip>:8187`: tailscaled connects from the hub's
        # own address, and whois of that address names the owner. Such requests must not get the owner's role.
        self.start({ALICE: "write", "*": "read"}, public_origins=("https://hub.example-tailnet.ts.net",))
        own = patch.object(serve.OverviewHandler, "_from_own_address", lambda handler: True)
        own.start()
        self.addCleanup(own.stop)
        self.loopback = False
        public = {"Host": "hub.example-tailnet.ts.net", "Origin": "https://hub.example-tailnet.ts.net"}
        status, body, _ = self.request("POST", "/api/alerts/mutes", {"match": "*", "hours": 700}, public)
        self.assertEqual(status, 403)
        self.assertIn("127.0.0.1", body["error"]["message"])
        self.assertEqual(self.request("POST", "/api/projects", {"name": "Nope"}, {**public, "Tailscale-Funnel-Request": "?1"})[0], 403)
        self.assertEqual(self.request("GET", "/api/overview", headers={"Host": "hub.example-tailnet.ts.net"})[0], 403)
        # The hub machine opening its own name and port directly is still identified as usual.
        status, overview, _ = self.request("GET", "/api/overview")
        self.assertEqual((status, overview["viewer"]["role"]), (200, "write"))
        # Another machine through the same public origin is identified by whois as before.
        own.stop()
        self.assertEqual(self.request("GET", "/api/overview", headers={"Host": "hub.example-tailnet.ts.net"})[1]["viewer"]["role"], "write")
        own.start()

    def test_a_proxys_own_bearer_token_is_ignored_and_the_caller_identified_as_before(self):
        self.start({"local": "write"})
        self.caller = Identity(LOCAL, "This machine", "localhost")
        foreign = {"Authorization": "Bearer eyJhbGciOiJSUzI1NiJ9.x.y"}
        status, overview, _ = self.request("GET", "/api/overview", headers=foreign)
        self.assertEqual((status, overview["viewer"]["login"], overview["viewer"]["role"]), (200, LOCAL, "write"))
        self.assertEqual(self.rpc("ping", headers=foreign)[0], 200)
        # Without a LabMon token a write still needs the dashboard's Origin.
        self.assertEqual(self.request("POST", "/api/projects", {"name": "Nope"}, foreign)[0], 403)
        self.assertEqual(self.request("POST", "/api/projects", {"name": "Via proxy"}, {**foreign, **self.origin})[0], 201)

    # ---- public origins --------------------------------------------------------------

    def test_public_origins_pass_the_host_and_origin_checks(self):
        self.start({ALICE: "write"}, public_origins=("https://hub.example-tailnet.ts.net", "https://example.com/labmon"))
        public = {"Host": "hub.example-tailnet.ts.net"}
        self.assertEqual(self.request("GET", "/api/overview", headers=public)[0], 200)
        self.assertEqual(self.request("GET", "/api/overview", headers={"Host": "hub.example-tailnet.ts.net:443"})[0], 200)
        self.assertEqual(self.request("GET", "/api/overview", headers={"Host": "hub.example-tailnet.ts.net:8443"})[0], 403)
        status, body, _ = self.request("GET", "/api/overview", headers={"Host": "evil.example"})
        self.assertEqual(status, 403)
        self.assertIn("public_origins", body["error"]["message"])
        write = {**public, "Origin": "https://hub.example-tailnet.ts.net"}
        self.assertEqual(self.request("POST", "/api/projects", {"name": "Through serve"}, write)[0], 201)
        # A proxy that sends its own Host upstream: the Origin is still one of ours.
        self.assertEqual(self.request("POST", "/api/projects", {"name": "Through nginx"}, {"Origin": "https://example.com"})[0], 201)
        for origin in ("http://hub.example-tailnet.ts.net", "https://evil.example", "https://example.com:8443"):
            self.assertEqual(self.request("POST", "/api/projects", {"name": "Nope"}, {**public, "Origin": origin})[0], 403, origin)

    def test_the_root_redirect_is_relative_for_a_path_prefix(self):
        self.start({ALICE: "read"})
        status, _, response = self.request("GET", "/")
        self.assertEqual((status, response.getheader("Location")), (302, "index.html"))

    # ---- an open hub's settings ---------------------------------------------------------

    def test_an_open_hub_says_settings_change_only_from_the_hub_machine(self):
        self.start({})
        self.loopback = False
        _, view, _ = self.request("GET", "/api/settings")
        self.assertFalse(view["canEdit"])
        self.assertIn("http://127.0.0.1:", view["editNote"])
        status, refused, _ = self.request("PATCH", "/api/settings", {"changes": {"poll_seconds": 20}, "revision": view["revision"]}, self.origin)
        self.assertEqual((status, refused["error"]["message"]), (403, view["editNote"]))
        self.assertEqual(self.request("POST", "/api/settings/test-notification", {}, self.origin)[0], 403)
        _, overview, _ = self.request("GET", "/api/overview")
        self.assertEqual(overview["viewer"]["settingsNote"], view["editNote"])  # the page hides mute buttons
        self.loopback = True
        _, view, _ = self.request("GET", "/api/settings")
        self.assertEqual((view["canEdit"], view["editNote"]), (True, None))
        self.assertIsNone(self.request("GET", "/api/overview")[1]["viewer"]["settingsNote"])

    def test_the_settings_note_on_a_lan_hub_points_to_the_config_file(self):
        note = serve.open_hub_settings_note(("192.168.1.10", 8187))
        self.assertIn("config.json", note)
        self.assertNotIn("127.0.0.1", note)


class AgentSetupOffTailscaleTests(unittest.TestCase):
    def context(self, **overrides):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        document = {"hub_node": "hub", "node_user": "labmon", "state_dir": str(base / "state"), "registry": "nodes.json", **overrides}
        (base / "config.json").write_text(json.dumps(document))
        (base / "nodes.json").write_text(json.dumps(registry()))
        return ops.Context(base / "config.json", "tester")

    def test_a_loopback_hub_without_tailscale_names_this_machine_for_ssh(self):
        with patch("getpass.getuser", return_value="pat"), patch("socket.gethostname", return_value="homebox"):
            ctx = self.context(bind="127.0.0.1", access={"users": {"local": "write"}})
            result = ops.mcp_config(ctx)
        self.assertEqual(result["over_ssh"]["claude_code"], "claude mcp add labmon -- ssh pat@homebox labmon mcp")
        self.assertIn("labmon mcp", result["over_ssh"]["note"])
        self.assertNotIn("over_tailnet", result)
        http = result["over_http"]
        self.assertEqual(http["url"], "http://127.0.0.1:8187/mcp")
        self.assertIn("SSH tunnel", http["note"])
        self.assertNotIn("Tailscale login", http["note"])
        self.assertIn("Authorization: Bearer", http["with_token"]["claude_code"])

    def test_tailnet_and_lan_hubs_keep_their_names(self):
        ctx = self.context(tailnet_domain=TAILNET, access={"users": {ALICE: "write"}})
        result = ops.mcp_config(ctx)
        self.assertIn(f"ssh hub.{TAILNET} labmon mcp", result["over_ssh"]["claude_code"])
        self.assertNotIn("note", result["over_ssh"])
        self.assertIn("Tailscale login", result["over_http"]["note"])
        lan = ops.mcp_config(self.context(bind="192.168.1.10", access={"users": {"local": "write"}}))
        self.assertIn("ssh 192.168.1.10 labmon mcp", lan["over_ssh"]["claude_code"])
        self.assertIn("access token", lan["over_http"]["note"])
        self.assertIn("Off", ops.mcp_config(self.context(bind="192.168.1.10"))["over_http"]["note"])

    def test_public_origins_become_the_links_agents_get(self):
        ctx = self.context(tailnet_domain=TAILNET, public_origins=["https://example.com/labmon"], access={"users": {ALICE: "write"}})
        self.assertEqual(ops.mcp_config(ctx)["over_http"]["url"], "https://example.com/labmon/mcp")
        self.assertEqual(ctx.base_url(), "https://example.com/labmon")

    def test_settings_setup_matches(self):
        from hub_settings import SettingsService
        from tracker_backend import TrackerApp
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        path = base / "config.json"
        path.write_text(json.dumps({"hub_node": "hub", "node_user": "labmon", "bind": "127.0.0.1", "state_dir": str(base / "state"),
                                    "registry": "nodes.json", "access": {"users": {"local": "write"}}}))
        os.chmod(path, 0o600)
        (base / "nodes.json").write_text(json.dumps(registry()))
        app = TrackerApp(base / "state", node_config=[], fetcher=lambda url: {}, alerts=load_config(path).alerts)
        with patch("getpass.getuser", return_value="pat"), patch("socket.gethostname", return_value="homebox"):
            view = SettingsService(app, path).view()
        mcp = view["setup"]["mcp"]
        self.assertIn("ssh pat@homebox labmon mcp", mcp["overSsh"])
        self.assertIn("SSH tunnel", mcp["overHttpNote"])
        self.assertIn("Authorization: Bearer $LABMON_TOKEN", mcp["overHttpToken"])
        access = next(c for c in view["health"]["checks"] if c["title"] == "Access policy")
        self.assertEqual(access["detail"], "1 entry")
        (base / "access-tokens.json").write_text("{broken")
        titles = [c["title"] for c in SettingsService(app, path).view()["health"]["checks"]]
        self.assertTrue(any("access token file has an error" in t for t in titles), titles)
        os.chmod(base / "access-tokens.json", 0o666)
        titles = [c["title"] for c in SettingsService(app, path).view()["health"]["checks"]]
        self.assertTrue(any("can be changed by other users" in t for t in titles), titles)


class HookTokenTests(unittest.TestCase):
    """The agent hooks send LABMON_TOKEN as a bearer token, and nothing when it is not set."""

    def sent_headers(self, module, call, env):
        import importlib.util
        spec = importlib.util.spec_from_file_location(module, Path(__file__).resolve().parents[1] / "integrations" / "hooks" / f"{module}.py")
        hook = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(hook)
        seen = []

        class Reply:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self, *args):
                return b'{"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text": "{}"}]}}'

        def urlopen(request, timeout=None):
            seen.append({k.lower(): v for k, v in request.header_items()})
            return Reply()

        with patch("urllib.request.urlopen", urlopen), patch.dict(os.environ, env, clear=False):
            if "LABMON_TOKEN" not in env:
                os.environ.pop("LABMON_TOKEN", None)
            try:
                call(hook)
            except Exception:  # only the request matters here
                pass
        return seen[0]

    def test_both_hooks_send_the_token(self):
        calls = {"labmon_context": lambda hook: hook.ask_hub("http://hub:8187/mcp", {"path": "/tmp"}),
                 "labmon_agent_state": lambda hook: hook.send("http://hub:8187/mcp", {"state": "idle"})}
        for module, call in calls.items():
            with self.subTest(module=module):
                headers = self.sent_headers(module, call, {"LABMON_TOKEN": " lmt_abc\n"})
                self.assertEqual(headers["authorization"], "Bearer lmt_abc")
                self.assertNotIn("authorization", self.sent_headers(module, call, {}))


if __name__ == "__main__":
    unittest.main()
