"""Dashboard spec validation, versioned store, read-only API and the labmon CLI."""
import contextlib
import io
import json
from pathlib import Path
import re
import tempfile
import unittest

from support import TAILNET, node, registry

import labmon
from dashboard_spec import CATALOG, SpecError, default_spec, describe, validate
from dashboard_store import DashboardError, DashboardStore
from tracker_backend import APIError, TrackerApp, TrackerStore

NOW = 1793245063.0


def spec_with(*widgets, **extra):
    spec = default_spec()
    spec["pages"][0]["widgets"] = list(widgets)
    spec.update(extra)
    return spec


def problems(spec, **kwargs):
    with unittest.TestCase().assertRaises(SpecError) as caught:
        validate(spec, **kwargs)
    return {p["path"]: p["message"] for p in caught.exception.problems}


class SpecTests(unittest.TestCase):
    def test_default_spec_is_valid_and_lands_on_home(self):
        self.assertEqual(validate(default_spec()), [])
        self.assertEqual(default_spec()["nav"][0], "home")

    def test_every_catalog_widget_accepts_its_minimal_form(self):
        required = {"metric-chart": {"node": "alpha", "metric": "cpuPercent"},
                    "links": {"items": [{"label": "Docs", "url": "https://example.org/"}]},
                    "text": {"body": "Hello"},
                    "http-check": {"checks": [{"label": "Web", "url": "http://alpha:8080/health", "expect": 204}]}}
        widgets = [{"type": kind, **required.get(kind, {})} for kind in CATALOG]
        self.assertEqual(validate(spec_with(*widgets), known_nodes={"alpha"}), [])

    def test_rejects_unknown_types_options_and_bad_values(self):
        found = problems(spec_with(
            {"type": "iframe", "src": "https://evil.example"},
            {"type": "summary", "html": "<b>x</b>"},
            {"type": "metric-chart", "node": "alpha", "metric": "load"},
            {"type": "attention", "limit": 0},
            {"type": "links", "items": [{"label": "x", "url": "javascript:alert(1)"}]},
            {"type": "links", "items": [{"label": "x", "url": "https://u:p@example.org/"}]},
            {"type": "text", "body": "x" * 2001},
            {"type": "node-grid", "width": "third"},
        ))
        for path in ("pages[0].widgets[0].type", "pages[0].widgets[1].html", "pages[0].widgets[2].metric",
                     "pages[0].widgets[3].limit", "pages[0].widgets[4].items[0].url", "pages[0].widgets[5].items[0].url",
                     "pages[0].widgets[6].body", "pages[0].widgets[7].width"):
            self.assertIn(path, found)

    def test_node_grid_picks_nodes_by_tag_and_role(self):
        import dashboard_spec
        import node_registry
        self.assertEqual(dashboard_spec.TAG_RE.pattern, node_registry.TAG_RE.pattern)
        self.assertEqual(dashboard_spec.MAX_TAGS, node_registry.MAX_TAGS)
        self.assertEqual(validate(spec_with({"type": "node-grid", "tags": ["rack-a", "gpu"], "role": "Storage"},
                                            {"type": "node-grid", "nodes": ["alpha"], "tags": ["gpu"]}), known_nodes={"alpha"}), [])
        found = problems(spec_with({"type": "node-grid", "tags": []}, {"type": "node-grid", "tags": ["GPU"]},
                                   {"type": "node-grid", "tags": ["gpu", "gpu"]}, {"type": "node-grid", "tags": "gpu"},
                                   {"type": "node-grid", "role": ""}, {"type": "node-table", "tags": ["gpu"]}))
        for index in range(5):
            self.assertIn(f"pages[0].widgets[{index}].{'role' if index == 4 else 'tags'}", found)
        self.assertIn("pages[0].widgets[5].tags", found)  # only node-grid takes tags
        self.assertEqual(describe()["widgets"]["node-grid"]["options"]["tags"]["type"], "tag-list")

    def test_page_and_nav_rules(self):
        spec = default_spec()
        spec["pages"].append({"id": "nodes", "title": "Clash", "widgets": []})
        spec["pages"].append({"id": "home", "title": "Twice", "widgets": []})
        spec["nav"] = ["home", "home", "missing"]
        found = problems(spec)
        self.assertIn("built-in", found["pages[1].id"])
        self.assertIn("duplicate", found["pages[2].id"])
        self.assertIn("nav", found)
        self.assertIn("nav[2]", found)

    def test_missing_references_are_warnings_not_errors(self):
        spec = spec_with({"type": "metric-chart", "node": "ghost", "metric": "cpuPercent"}, {"type": "task-list", "project": "nope"})
        spec["pages"].append({"id": "hidden", "title": "Hidden", "widgets": []})
        warnings = validate(spec, known_nodes={"alpha"}, known_items={"p1"})
        self.assertEqual(sorted(w["path"] for w in warnings), ["nav", "pages[0].widgets[0].node", "pages[0].widgets[1].project"])

    def test_python_catalog_and_js_renderer_list_the_same_widgets(self):
        source = (Path(__file__).resolve().parents[1] / "assets/js/widgets.js").read_text()
        block = source[source.index("export const WIDGETS = {"):]
        block = block[: block.index("};")]
        rendered = set(re.findall(r'^\s+"?([a-z-]+)"?(?::|,)', block, re.M))
        self.assertEqual(rendered, set(CATALOG))

    def test_describe_lists_the_catalog_and_a_valid_default(self):
        info = describe()
        self.assertEqual(set(info["widgets"]), set(CATALOG))
        self.assertEqual(validate(info["default_spec"]), [])
        self.assertIn("nodes", info["builtin_pages"])


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.tracker = TrackerStore(self.temp.name, lambda: NOW)
        self.store = DashboardStore(self.tracker)

    def test_starts_on_the_built_in_default(self):
        current = self.store.current()
        self.assertEqual((current["version"], current["isDefault"]), (0, True))
        self.assertEqual(current["spec"], default_spec())

    def test_propose_does_not_change_the_live_layout_until_applied(self):
        new = spec_with({"type": "summary"})
        proposal = self.store.propose(new, note="Only the summary", author="claude-code")
        self.assertEqual(self.store.current()["version"], 0)
        self.assertEqual(self.store.proposal(proposal["id"])["status"], "open")
        self.assertEqual(self.store.apply(proposal["id"])["version"], 1)
        current = self.store.current()
        self.assertEqual((current["spec"], current["author"]), (new, "claude-code"))
        self.assertEqual(self.tracker.activity()[0]["text"], "Dashboard v1: Only the summary")

    def test_invalid_spec_is_never_stored(self):
        with self.assertRaises(SpecError):
            self.store.propose({"schema": 1})
        self.assertEqual(self.store.history(), [])

    def test_stale_proposal_cannot_overwrite_a_newer_layout(self):
        first = self.store.propose(spec_with({"type": "summary"}))
        second = self.store.propose(spec_with({"type": "attention"}))
        self.store.apply(first["id"])
        with self.assertRaises(DashboardError) as caught:
            self.store.apply(second["id"])
        self.assertEqual(caught.exception.code, "stale_proposal")
        with self.assertRaises(DashboardError):
            self.store.apply(first["id"])  # already applied

    def test_discarded_proposal_cannot_be_applied(self):
        proposal = self.store.propose(default_spec())
        self.store.discard(proposal["id"])
        with self.assertRaises(DashboardError):
            self.store.apply(proposal["id"])

    def test_rollback_and_reset_append_new_versions(self):
        one = spec_with({"type": "summary"})
        self.store.apply(self.store.propose(one)["id"])
        self.store.apply(self.store.propose(spec_with({"type": "attention"}))["id"])
        self.assertEqual(self.store.rollback(1)["version"], 3)
        self.assertEqual(self.store.current()["spec"], one)
        self.assertEqual(self.store.rollback(0)["version"], 4)
        self.assertEqual(self.store.current()["spec"], default_spec())
        self.assertEqual([v["version"] for v in self.store.history()], [4, 3, 2, 1])
        with self.assertRaises(DashboardError):
            self.store.rollback(99)

    def test_proposal_ids_are_checked(self):
        for bad in ("../../etc", "ZZZZZZZZ", "", None):
            with self.assertRaises(DashboardError):
                self.store.proposal(bad)


class ApiTests(unittest.TestCase):
    def test_overview_carries_the_layout_and_proposals_preview_read_only(self):
        with tempfile.TemporaryDirectory() as temp:
            app = TrackerApp(temp)
            self.assertEqual(app.overview()["dashboard"]["version"], 0)
            proposal = app.dashboard.propose(spec_with({"type": "summary"}), note="Preview me")
            status, body = app.route("GET", "/api/dashboard", {"proposal": [proposal["id"]]})
            self.assertEqual((status, body["preview"], body["status"]), (200, True, "open"))
            self.assertEqual(app.route("GET", "/api/dashboard", {})[1]["version"], 0)
            with self.assertRaises(APIError) as caught:
                app.route("GET", "/api/dashboard", {"proposal": ["deadbeef"]})
            self.assertEqual(caught.exception.status, 404)
            for method in ("POST", "PATCH", "DELETE"):
                with self.assertRaises(APIError):
                    app.route(method, "/api/dashboard", {}, {})


class CliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.config_path = base / "config.json"
        self.config_path.write_text(json.dumps({"tailnet_domain": TAILNET, "hub_node": "hub", "node_user": "labmon",
                                                "state_dir": str(base / "state"), "registry": "nodes.json"}))
        (base / "nodes.json").write_text(json.dumps(registry(node("alpha", 1))))
        self.spec_path = base / "spec.json"

    def run_cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = labmon.main(["--config", str(self.config_path), "--author", "claude-code", *argv])
        return code, json.loads(out.getvalue())

    def test_describe_includes_nodes_and_preview_template(self):
        code, result = self.run_cli("describe")
        self.assertEqual(code, 0)
        self.assertEqual([n["id"] for n in result["nodes"]], ["alpha"])
        self.assertEqual(result["preview_url_template"], f"http://hub.{TAILNET}:8187/index.html?proposal=<id>")

    def test_propose_preview_apply_and_rollback(self):
        spec = spec_with({"type": "metric-chart", "node": "alpha", "metric": "diskPercent"})
        self.spec_path.write_text(json.dumps(spec))
        code, proposed = self.run_cli("dashboard", "propose", str(self.spec_path), "--note", "Disk chart")
        self.assertEqual(code, 0)
        self.assertIn(f"?proposal={proposed['id']}", proposed["preview"])
        self.assertIn('+          "type": "metric-chart"', proposed["diff"])
        self.assertEqual(self.run_cli("dashboard", "get")[1]["version"], 0)
        self.assertEqual(self.run_cli("dashboard", "apply", proposed["id"])[1]["version"], 1)
        self.assertEqual(self.run_cli("dashboard", "get")[1]["spec"], spec)
        self.assertEqual(self.run_cli("dashboard", "reset")[1]["version"], 2)
        history = self.run_cli("dashboard", "history")[1]
        self.assertEqual([v["author"] for v in history["versions"]], ["claude-code", "claude-code"])

    def test_invalid_spec_reports_every_problem_and_fails(self):
        code, result = self.run_cli("dashboard", "validate", '{"schema": 1, "title": "x", "nav": [], "pages": []}')
        self.assertEqual((code, result["error"]), (2, "invalid_spec"))
        self.assertEqual(result["problems"][0]["path"], "nav")

    def test_tracker_commands_create_and_update_with_current_revision(self):
        code, created = self.run_cli("project", "add", '{"name": "Backups", "node": "alpha"}')
        self.assertEqual(code, 0)
        ident = created["project"]["id"]
        self.assertEqual(self.run_cli("project", "update", ident, '{"status": "active"}')[1]["project"]["revision"], 2)
        task = self.run_cli("task", "add", json.dumps({"projectId": ident, "title": "Check retention"}))[1]["task"]
        self.assertEqual(self.run_cli("task", "update", task["id"], '{"status": "done"}')[1]["task"]["status"], "done")
        self.assertEqual(self.run_cli("note", "add", ident, "Ran fine")[1]["note"]["text"], "Ran fine")
        self.assertEqual(self.run_cli("task", "delete", task["id"])[1]["deleted"], task["id"])
        code, result = self.run_cli("project", "add", '{"name": "Bad", "node": "nowhere"}')
        self.assertEqual((code, result["ok"]), (2, False))


if __name__ == "__main__":
    unittest.main()
