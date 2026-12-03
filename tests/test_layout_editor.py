"""The browser's layout editor: the widget catalog and layout proposals over HTTP (never applying them)."""
import unittest

from dashboard_spec import default_spec
from tailnet_identity import Identity
import test_remote_access as remote

ALICE, BOB = remote.ALICE, remote.BOB


class LayoutEditorHTTPTests(unittest.TestCase):
    # The same loopback hub as the access tests (borrowed, so those tests do not run twice).
    start = remote.RemoteAccessTests.start
    request = remote.RemoteAccessTests.request

    def post(self, body, origin=True):
        headers = {"Origin": f"http://127.0.0.1:{self.port}"} if origin else {}
        return self.request("POST", "/api/dashboard/proposals", body, headers)[:2]

    def spec_with_page(self, widgets):
        spec = default_spec()
        spec["pages"].append({"id": "lab", "title": "Lab", "widgets": widgets})
        spec["nav"].append("lab")
        return spec

    def test_catalog_lists_widgets_and_options(self):
        self.start({ALICE: "read"})
        status, catalog, _ = self.request("GET", "/api/dashboard/catalog")
        self.assertEqual(status, 200)
        self.assertEqual(catalog["widgets"]["metric-chart"]["options"]["node"]["type"], "node")
        self.assertIn("width", catalog["common_widget_options"])
        self.assertIn("alpha", catalog["checkHosts"])

    def test_a_proposal_is_stored_but_never_applied(self):
        self.start({ALICE: "write"})
        spec = self.spec_with_page([{"type": "metric-chart", "node": "alpha", "metric": "temperatureC", "width": "half"}])
        status, result = self.post({"spec": spec, "note": "Temperature chart", "baseVersion": 0})
        self.assertEqual(status, 201, result)
        self.assertEqual(result["apply"], f"labmon dashboard apply {result['id']}")
        self.assertEqual(result["preview"], f"/index.html?proposal={result['id']}")
        _, shown, _ = self.request("GET", f"/api/dashboard?proposal={result['id']}")
        self.assertEqual((shown["author"], shown["note"], shown["status"]), (ALICE, "Temperature chart", "open"))
        self.assertEqual(self.request("GET", "/api/dashboard")[1]["version"], 0)  # the live layout did not change

    def test_problems_come_back_with_paths(self):
        self.start({ALICE: "write"})
        spec = self.spec_with_page([{"type": "links", "items": [{"label": "x", "url": "javascript:alert(1)"}]}])
        status, result = self.post({"spec": spec, "note": "bad", "baseVersion": 0})
        self.assertEqual((status, result["error"]["code"]), (400, "invalid_spec"))
        self.assertEqual(result["problems"][0]["path"], "pages[1].widgets[0].items[0].url")

    def test_a_draft_from_an_older_layout_is_refused(self):
        self.start({ALICE: "write"})
        status, result = self.post({"spec": default_spec(), "note": "old", "baseVersion": 3})
        self.assertEqual((status, result["error"]["code"]), (409, "stale_proposal"))
        status, result = self.post({"spec": default_spec(), "note": "x", "baseVersion": 0, "apply": True})
        self.assertEqual(status, 400)  # no other fields, so nothing can ask to apply

    def test_roles_and_origin(self):
        self.start({ALICE: "propose", BOB: "read"})
        status, _ = self.post({"spec": default_spec(), "note": "propose role", "baseVersion": 0})
        self.assertEqual(status, 201)  # proposing needs only the propose role...
        status, _, _ = self.request("POST", "/api/projects", {"name": "nope"}, {"Origin": f"http://127.0.0.1:{self.port}"})
        self.assertEqual(status, 403)  # ...which still cannot change projects
        self.assertEqual(self.post({"spec": default_spec(), "note": "x", "baseVersion": 0}, origin=False)[0], 403)  # CSRF guard
        self.caller = Identity(BOB)
        self.assertEqual(self.post({"spec": default_spec(), "note": "x", "baseVersion": 0})[0], 403)


if __name__ == "__main__":
    unittest.main()
