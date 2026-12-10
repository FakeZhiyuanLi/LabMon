"""The service catalog: card checks, proposals and approval, health checks, MCP tools and the CLI."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from support import TAILNET, node, registry

from catalog_store import MAX_HEALTH_CHECKS, CatalogError, CatalogStore, find_secret, validate_card
import labmon
import mcp_server
from mcp_server import Server
from tracker_backend import TrackerApp, TrackerStore, build_node_config

NOW = 1793245063.0
PLACES = {"alpha", "beta", "external", "unassigned"}
HOSTS = frozenset({"alpha", f"alpha.{TAILNET}", "192.0.2.1"})
NODES = build_node_config(registry(node("alpha", 1)), TAILNET, 61208)


def card(**overrides):
    value = {"id": "artifact-portal", "name": "Artifact portal", "summary": "Upload screenshots and reports; get a link back.",
             "kind": "http-api", "node": "alpha", "endpoint": "http://alpha:8190/api", "health": "http://alpha:8190/healthz",
             "requirements": ["Upload token in ~/.config/homelab-artifacts/client.json"], "limits": ["50 MB per file"],
             "usage": "# Upload\n\ncurl -F file=@shot.png http://alpha:8190/api/upload\n", "tags": ["artifacts", "files"]}
    value.update(overrides)
    return value


class CardValidationTests(unittest.TestCase):
    def check(self, value, **kwargs):
        return validate_card(value, places=PLACES, check_hosts=HOSTS, **kwargs)

    def test_a_good_card_is_cleaned_and_kept(self):
        clean, warnings = self.check(card(tags=["files", "artifacts", "files"]))
        self.assertEqual(clean["tags"], ["artifacts", "files"])
        self.assertEqual(clean["project"], "")
        self.assertEqual(warnings, [])

    def test_every_problem_is_reported(self):
        with self.assertRaises(CatalogError) as caught:
            self.check(card(id="Bad Id", kind="daemon", node="nowhere", endpoint="ftp://alpha/", extra=1, summary=""))
        text = " ".join(caught.exception.problems)
        for expected in ("unknown fields: extra", "id must be", "kind must be", "node must be", "endpoint must be", "summary is required"):
            self.assertIn(expected, text)

    def test_health_checks_only_trusted_hosts(self):
        with self.assertRaises(CatalogError) as caught:
            self.check(card(health="http://example.org/"))
        self.assertIn("not example.org", caught.exception.message)
        with self.assertRaises(CatalogError):
            self.check(card(health="tcp://alpha"))  # no port
        clean, _ = self.check(card(health="tcp://alpha:5432"))
        self.assertEqual(clean["health"], "tcp://alpha:5432")

    def test_credentials_are_refused(self):
        for leak in ("token=abcdef0123456789abcdef", "Authorization: Bearer abcdefghijklmnopqrstuvwxyz012345",
                     "ghp_" + "a" * 36, "tskey-auth-abcdef123456", "-----BEGIN OPENSSH PRIVATE KEY-----"):
            with self.subTest(leak=leak[:10]), self.assertRaises(CatalogError) as caught:
                self.check(card(usage="Use it like this:\n" + leak))
            self.assertIn("looks like a credential", caught.exception.message)
        with self.assertRaises(CatalogError):
            self.check(card(requirements=["password: hunter2hunter2hunter2"]))
        # Saying where a secret is kept, or a placeholder, is fine.
        self.assertIsNone(find_secret("Authorization: Bearer $PORTAL_TOKEN; token in ~/.config/portal/token"))

    def test_helpful_warnings(self):
        _, warnings = self.check(card(endpoint="", usage="", project="nope"), project_ids={"p1"})
        self.assertEqual(len(warnings), 3)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.tracker = TrackerStore(self.temp.name, lambda: NOW, node_ids={"alpha"})
        self.catalog = CatalogStore(self.tracker)

    def publish(self, value=None, author="claude-code"):
        return self.catalog.propose_publish(value or card(), note="Built it", author=author, places={"alpha"}, check_hosts=HOSTS)

    def test_a_card_is_listed_only_after_approval(self):
        proposal = self.publish()
        self.assertEqual((proposal["action"], proposal["baseRevision"]), ("publish", 0))
        self.assertEqual(self.catalog.services(), [])
        self.assertEqual([p["id"] for p in self.catalog.proposals()], [proposal["id"]])
        result = self.catalog.approve(proposal["id"], approver="owner@example.com")
        self.assertEqual((result["status"], result["revision"]), ("active", 1))
        entry = self.catalog.service("artifact-portal")
        self.assertEqual((entry["publishedBy"], entry["approvedBy"]), ("claude-code", "owner@example.com"))
        self.assertEqual(self.catalog.proposals(), [])
        self.assertIn("Catalog: published Artifact portal (by claude-code)", self.tracker.activity()[0]["text"])

    def test_updates_show_a_diff_and_stale_proposals_are_refused(self):
        self.catalog.approve(self.publish()["id"])
        first = self.publish(card(summary="Uploads and links."))
        second = self.publish(card(limits=["100 MB per file"]))
        self.assertEqual(first["action"], "update")
        self.assertIn("+  \"summary\": \"Uploads and links.\"", first["diff"])
        self.catalog.approve(first["id"])
        with self.assertRaises(CatalogError) as caught:
            self.catalog.approve(second["id"])
        self.assertEqual(caught.exception.code, "stale_proposal")
        with self.assertRaises(CatalogError) as caught:
            self.publish(card(summary="Uploads and links."))
        self.assertEqual(caught.exception.code, "no_change")

    def test_retire_discard_and_republish(self):
        self.catalog.approve(self.publish()["id"])
        with self.assertRaises(CatalogError):
            self.catalog.propose_retire("artifact-portal", note="")  # a reason is required
        retire = self.catalog.propose_retire("artifact-portal", note="Moved to rack2", author="codex")
        extra = self.publish(card(summary="Something else."))
        self.catalog.discard(extra["id"])
        with self.assertRaises(CatalogError):
            self.catalog.discard(extra["id"])
        self.catalog.approve(retire["id"])
        self.assertEqual(self.catalog.services(), [])
        self.assertEqual(self.catalog.services(include_retired=True)[0]["status"], "retired")
        again = self.publish()
        self.assertEqual((again["action"], again["baseRevision"]), ("publish", 2))
        self.catalog.approve(again["id"])
        self.assertEqual(self.catalog.service("artifact-portal")["revision"], 3)

    def test_approval_rechecks_the_card(self):
        proposal = self.publish()
        with self.assertRaises(CatalogError):  # the host is no longer trusted
            self.catalog.approve(proposal["id"], places={"alpha"}, check_hosts=frozenset())
        self.assertEqual(self.catalog.proposal(proposal["id"])["status"], "open")

    def test_health_checks_beyond_the_limit_are_refused_not_ignored(self):
        for index in range(MAX_HEALTH_CHECKS):
            self.catalog.approve(self.publish(card(id=f"svc-{index:02d}", health=f"http://alpha:{8000 + index}/"))["id"])
        self.assertEqual(len(self.catalog.health_checks()), MAX_HEALTH_CHECKS)
        self.assertTrue(all(value is None for value in self.catalog.health_checks().values()))
        with self.assertRaises(CatalogError) as caught:
            self.publish(card(id="one-more", health="http://alpha:7999/"))
        self.assertEqual(caught.exception.code, "too_many_checks")
        self.assertIn(str(MAX_HEALTH_CHECKS), caught.exception.message)
        # Without a health URL, with a URL already checked, or updating a card that has one, there is room.
        self.catalog.approve(self.publish(card(id="no-health", health=""))["id"])
        self.catalog.approve(self.publish(card(id="shared", health="http://alpha:8000/"))["id"])
        self.catalog.approve(self.publish(card(id="svc-01", health="http://alpha:7998/"))["id"])
        self.assertEqual(len(self.catalog.health_checks()), MAX_HEALTH_CHECKS)

    def test_cards_of_a_catalog_already_over_the_limit_can_still_be_edited(self):
        # An older version only ignored the extra health URLs, so a catalog can hold more than the limit.
        with mock.patch("catalog_store.MAX_HEALTH_CHECKS", MAX_HEALTH_CHECKS + 2):
            for index in range(MAX_HEALTH_CHECKS + 2):
                self.catalog.approve(self.publish(card(id=f"svc-{index:02d}", health=f"http://alpha:{8000 + index}/"))["id"])
        self.assertEqual(len(self.catalog.health_checks()), MAX_HEALTH_CHECKS + 2)
        same = self.publish(card(id="svc-05", health="http://alpha:8005/", summary="The same URL, a new summary."))
        self.catalog.approve(same["id"])
        self.assertEqual(self.catalog.service("svc-05")["summary"], "The same URL, a new summary.")
        self.catalog.approve(self.publish(card(id="svc-06", health=""))["id"])
        self.assertEqual(len(self.catalog.health_checks()), MAX_HEALTH_CHECKS + 1)
        with self.assertRaises(CatalogError) as caught:
            self.publish(card(id="svc-07", health="http://alpha:7999/"))
        self.assertEqual(caught.exception.code, "too_many_checks")
        self.assertIn(f"already has {MAX_HEALTH_CHECKS} health checks", caught.exception.message)
        with self.assertRaises(CatalogError) as caught:
            self.publish(card(id="new-card", health="http://alpha:7999/"))
        self.assertIn(f"already has {MAX_HEALTH_CHECKS + 1} health checks", caught.exception.message)
        self.assertIn(f"is {MAX_HEALTH_CHECKS})", caught.exception.message)

    def test_approval_rechecks_the_health_limit(self):
        for index in range(MAX_HEALTH_CHECKS - 1):
            self.catalog.approve(self.publish(card(id=f"svc-{index:02d}", health=f"http://alpha:{8000 + index}/"))["id"])
        first = self.publish(card(id="first", health="http://alpha:7001/"))
        second = self.publish(card(id="second", health="http://alpha:7002/"))
        self.catalog.approve(first["id"])
        with self.assertRaises(CatalogError) as caught:
            self.catalog.approve(second["id"])
        self.assertEqual(caught.exception.code, "too_many_checks")
        self.assertEqual(self.catalog.proposal(second["id"])["status"], "open")


class AppTests(unittest.TestCase):
    def test_card_health_is_checked_after_each_poll_and_reaches_the_views(self):
        seen = []

        def prober(url, expect):
            seen.append(url)
            return {"status": "up", "httpStatus": 200, "latencyMs": 4.0, "error": None}
        with tempfile.TemporaryDirectory() as temp:
            app = TrackerApp(temp, node_config=NODES, fetcher=lambda url: {}, tailnet_domain=TAILNET, prober=prober)
            proposal = app.catalog.propose_publish(card(), note="", author="claude-code", places={"alpha"}, check_hosts=app._check_hosts())
            self.assertEqual(app.overview()["catalog"], {"services": [], "pending": 1})
            app.catalog.approve(proposal["id"])
            app.run_checks()
            self.assertEqual(seen, ["http://alpha:8190/healthz"])
            listed = app.overview()["catalog"]["services"][0]
            self.assertNotIn("usage", listed)  # the overview stays small; the page loads the full catalog
            self.assertEqual(listed["healthResult"]["status"], "up")
            status, full = app.route("GET", "/api/catalog", {})
            self.assertEqual((status, full["proposals"]), (200, []))
            self.assertIn("curl", full["services"][0]["usage"])


def request(ident, method, params=None):
    return {"jsonrpc": "2.0", "id": ident, "method": method, "params": params or {}}


class McpAndCliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.config = base / "config.json"
        self.config.write_text(json.dumps({"tailnet_domain": TAILNET, "hub_node": "hub", "node_user": "labmon",
                                           "state_dir": str(base / "state"), "registry": "nodes.json"}))
        (base / "nodes.json").write_text(json.dumps(registry(node("alpha", 1))))

    def call(self, server, name, arguments=None):
        reply = server.handle(request(7, "tools/call", {"name": name, "arguments": arguments or {}}))
        return reply["result"]["isError"], json.loads(reply["result"]["content"][0]["text"])

    def cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = labmon.main(["--config", str(self.config), "--author", "owner", *argv])
        return code, json.loads(out.getvalue())

    def test_tool_roles(self):
        roles = {t["name"]: t["_role"] for t in mcp_server.TOOLS}
        self.assertEqual({roles[n] for n in ("services_catalog", "service_get", "catalog_proposals")}, {"read"})
        self.assertEqual({roles[n] for n in ("service_publish", "service_retire", "catalog_discard")}, {"propose"})
        self.assertEqual(roles["catalog_approve"], mcp_server.HUB_ONLY)

    def test_an_agent_publishes_the_owner_approves_and_another_agent_finds_it(self):
        builder = Server(str(self.config), role="write")
        builder.handle(request(1, "initialize", {"protocolVersion": "2025-06-18", "clientInfo": {"name": "claude-code"}}))
        error, published = self.call(builder, "service_publish", {"card": json.dumps(card()), "note": "Built it"})
        self.assertFalse(error, published)
        self.assertEqual(published["approve"], f"labmon catalog approve {published['id']}")
        error, refused = self.call(builder, "catalog_approve", {"proposal_id": published["id"]})
        self.assertTrue(error)
        self.assertIn("labmon catalog approve <id>", refused["message"])  # a remote agent cannot approve its own card

        code, approved = self.cli("catalog", "approve", published["id"])
        self.assertEqual((code, approved["status"]), (0, "active"))

        reader = Server(str(self.config), role="read")
        error, found = self.call(reader, "services_catalog", {"tag": "artifacts"})  # an optional argument on its own
        self.assertEqual([s["id"] for s in found["services"]], ["artifact-portal"])
        self.assertNotIn("usage", found["services"][0])
        self.assertIn("cannot grant permissions", found["about"])
        _, none = self.call(reader, "services_catalog", {"query": "kubernetes"})
        self.assertEqual(none["services"], [])
        _, full = self.call(reader, "service_get", {"service_id": "artifact-portal"})
        self.assertEqual(full["service"]["publishedBy"], "claude-code")
        self.assertIn("curl", full["service"]["usage"])
        error, denied = self.call(reader, "service_publish", {"card": card(), "note": "x"})
        self.assertTrue(error)
        self.assertEqual(denied["error"], "forbidden")

    def test_problems_come_back_as_a_list(self):
        error, result = self.call(Server(str(self.config)), "service_publish", {"card": card(usage="token=abcdef0123456789abcdef"), "note": ""})
        self.assertTrue(error)
        self.assertEqual(result["error"], "invalid_card")
        self.assertIn("looks like a credential", result["problems"][0])

    def test_cli_publish_retire_and_lists(self):
        path = Path(self.temp.name) / "card.json"
        path.write_text(json.dumps(card()))
        code, proposal = self.cli("catalog", "publish", str(path), "--note", "first")
        self.assertEqual(code, 0)
        self.assertEqual(self.cli("catalog", "pending")[1]["proposals"][0]["id"], proposal["id"])
        self.cli("catalog", "approve", proposal["id"])
        code, shown = self.cli("catalog", "show", "artifact-portal")
        self.assertEqual((code, shown["service"]["revision"]), (0, 1))
        code, retire = self.cli("catalog", "retire", "artifact-portal", "--note", "gone")
        self.cli("catalog", "approve", retire["id"])
        code, missing = self.cli("catalog", "show", "artifact-portal")
        self.assertEqual((code, missing["error"]), (2, "not_found"))
        self.assertEqual(self.cli("export")[1]["catalog"][0]["status"], "retired")


if __name__ == "__main__":
    unittest.main()
