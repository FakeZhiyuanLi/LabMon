"""The stdio MCP server: protocol handshake, tool listing and tool calls."""
import io
import json
from pathlib import Path
import tempfile
import unittest

from support import TAILNET, node, registry

import mcp_server
from dashboard_spec import default_spec
from mcp_server import Server, serve


def request(ident, method, params=None):
    message = {"jsonrpc": "2.0", "id": ident, "method": method}
    if params is not None:
        message["params"] = params
    return message


class McpTestBase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.config = base / "config.json"
        self.config.write_text(json.dumps({"tailnet_domain": TAILNET, "hub_node": "hub", "node_user": "labmon",
                                           "state_dir": str(base / "state"), "registry": "nodes.json"}))
        (base / "nodes.json").write_text(json.dumps(registry(node("alpha", 1))))
        self.server = Server(str(self.config))

    def initialize(self, version="2025-06-18", client="claude-code"):
        return self.server.handle(request(1, "initialize", {"protocolVersion": version, "capabilities": {},
                                                            "clientInfo": {"name": client, "version": "1.0"}}))

    def call(self, name, arguments=None, ident=7):
        reply = self.server.handle(request(ident, "tools/call", {"name": name, "arguments": arguments or {}}))
        self.assertEqual(reply["id"], ident)
        result = reply["result"]
        return result, json.loads(result["content"][0]["text"])


class HandshakeTests(McpTestBase):
    def test_initialize_negotiates_a_supported_version(self):
        reply = self.initialize("2025-06-18")
        self.assertEqual(reply["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(reply["result"]["serverInfo"]["name"], "labmon")
        self.assertIn("tools", reply["result"]["capabilities"])
        self.assertIn("dashboard_propose", reply["result"]["instructions"])
        self.assertEqual(self.initialize("1999-01-01")["result"]["protocolVersion"], mcp_server.PROTOCOL_VERSIONS[0])

    def test_notifications_get_no_reply_and_ping_works(self):
        self.assertIsNone(self.server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        self.assertEqual(self.server.handle(request(2, "ping"))["result"], {})

    def test_errors_use_json_rpc_codes(self):
        self.assertEqual(self.server.handle(request(3, "resources/list"))["error"]["code"], -32601)
        self.assertEqual(self.server.handle({"id": 4, "method": "ping"})["error"]["code"], -32600)
        self.assertEqual(self.server.handle(request(5, "tools/call", {"name": "rm_rf"}))["error"]["code"], -32602)
        self.assertEqual(self.server.handle([request(6, "ping")])["error"]["code"], -32600)


class ToolTests(McpTestBase):
    def test_tools_list_has_schemas_and_hints_without_internals(self):
        tools = self.server.handle(request(2, "tools/list"))["result"]["tools"]
        by_name = {tool["name"]: tool for tool in tools}
        self.assertEqual(set(by_name), set(mcp_server.TOOLS_BY_NAME))
        self.assertTrue(by_name["describe"]["annotations"]["readOnlyHint"])
        self.assertTrue(by_name["dashboard_apply"]["annotations"]["destructiveHint"])
        self.assertEqual(by_name["dashboard_propose"]["inputSchema"]["required"], ["spec", "note"])
        self.assertFalse(any(key.startswith("_") for tool in tools for key in tool))
        json.dumps(tools)  # everything is serializable

    def test_describe_lists_registered_nodes(self):
        self.initialize()
        result, envelope = self.call("describe")
        self.assertFalse(result["isError"])
        self.assertEqual([n["id"] for n in envelope["nodes"]], ["alpha"])
        self.assertEqual(result["structuredContent"], envelope)

    def test_propose_then_apply_records_the_client_as_author(self):
        self.initialize(client="claude-code")
        spec = default_spec()
        spec["pages"][0]["widgets"].append({"type": "metric-chart", "node": "alpha", "metric": "diskPercent"})
        _, proposed = self.call("dashboard_propose", {"spec": spec, "note": "Disk chart"})
        self.assertTrue(proposed["ok"])
        self.assertIn(f"?proposal={proposed['id']}", proposed["preview"])
        _, live = self.call("dashboard_get")
        self.assertEqual(live["version"], 0)  # proposing changes nothing
        _, applied = self.call("dashboard_apply", {"proposal_id": proposed["id"]})
        self.assertEqual(applied["version"], 1)
        _, history = self.call("dashboard_history")
        self.assertEqual(history["versions"][0]["author"], "claude-code")

    def test_spec_given_as_json_text_is_accepted(self):
        self.initialize()
        _, result = self.call("dashboard_validate", {"spec": json.dumps(default_spec())})
        self.assertTrue(result["valid"])

    def test_problems_come_back_as_tool_errors_the_model_can_read(self):
        self.initialize()
        result, envelope = self.call("dashboard_validate", {"spec": {"schema": 1}})
        self.assertTrue(result["isError"])
        self.assertEqual(envelope["error"], "invalid_spec")
        result, envelope = self.call("dashboard_apply", {"proposal_id": "deadbeef"})
        self.assertEqual((result["isError"], envelope["error"]), (True, "not_found"))
        result, envelope = self.call("dashboard_propose", {"spec": default_spec()})
        self.assertIn("missing: note", envelope["message"])
        crowded = default_spec()
        crowded["pages"][0]["widgets"] += [{"type": "http-check", "checks": [
            {"label": "Port", "url": f"tcp://alpha:{10000 + 20 * widget + index}"} for index in range(20)]} for widget in range(6)]
        result, envelope = self.call("dashboard_propose", {"spec": crowded, "note": "Many checks"})
        self.assertTrue(result["isError"])
        self.assertIn("at most 100", json.dumps(envelope))
        result, envelope = self.call("describe", {"surprise": 1})
        self.assertIn("unknown: surprise", envelope["message"])

    def test_tracker_tools(self):
        self.initialize()
        _, project = self.call("project_add", {"fields": {"name": "Backups", "node": "alpha"}})
        ident = project["project"]["id"]
        _, updated = self.call("project_update", {"project_id": ident, "fields": {"status": "active"}})
        self.assertEqual(updated["project"]["status"], "active")
        _, task = self.call("task_add", {"fields": {"projectId": ident, "title": "Check retention"}})
        _, note = self.call("note_add", {"project_id": ident, "text": "Ran fine"})
        self.assertEqual(note["note"]["text"], "Ran fine")
        _, deleted = self.call("task_delete", {"task_id": task["task"]["id"]})
        self.assertEqual(deleted["deleted"], task["task"]["id"])
        _, context = self.call("project_context", {"project": "Backups"})
        texts = [entry["text"] for entry in context["recentChanges"]]
        self.assertIn("Created task: Check retention (by claude-code)", texts)
        self.assertIn("Deleted task: Check retention (by claude-code)", texts)

    def test_older_protocol_gets_no_structured_content(self):
        self.initialize("2024-11-05")
        result, _ = self.call("describe")
        self.assertNotIn("structuredContent", result)


class StdioTests(McpTestBase):
    def test_serve_answers_each_request_line_and_skips_notifications(self):
        lines = [
            json.dumps(request(1, "initialize", {"protocolVersion": "2025-06-18", "clientInfo": {"name": "test"}})),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            "",
            "{not json",
            json.dumps(request(2, "tools/list")),
        ]
        out = io.StringIO()
        self.assertEqual(serve(str(self.config), stdin=io.StringIO("\n".join(lines) + "\n"), stdout=out), 0)
        replies = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual([r.get("id") for r in replies], [1, None, 2])
        self.assertEqual(replies[1]["error"]["code"], -32700)
        self.assertTrue(all("\n" not in line for line in out.getvalue().splitlines()))


if __name__ == "__main__":
    unittest.main()
