// Run with: node --test tests/js/
// Sleeping nodes (offline_alert in the registry) and alert mutes.
import test from "node:test";
import assert from "node:assert/strict";
import { attentionItems, nodeLevel, NODE_TEXT, muteScope } from "../../assets/js/health.js";
import { renderNodes } from "../../assets/js/nodes.js";
import { renderWidget } from "../../assets/js/widgets.js";
import { renderProjectPanel } from "../../assets/js/projects.js";

const laptop = { id: "laptop", name: "laptop", status: "offline", error: "timeout", lastSuccess: "2026-12-01T00:00:00Z", offlineAlert: false, asleep: true, services: [] };
const nas = { id: "nas", name: "nas", status: "online", metrics: {}, services: [{ name: "web", state: "active" }] };

test("an asleep node is grey and stays out of Needs attention", () => {
  assert.equal(nodeLevel(laptop), "idle");
  assert.equal(NODE_TEXT[nodeLevel(laptop)], "Asleep");
  const data = { nodes: [laptop, nas], projects: [{ id: "p", name: "P", status: "active", services: ["laptop/web"] }] };
  assert.deepEqual(attentionItems(data), []);
  // Without the hub's "asleep" mark (its offline alert fired, or it may not sleep) it is a problem again.
  const awake = { ...laptop, asleep: undefined };
  assert.equal(nodeLevel(awake), "problem");
  assert.deepEqual(attentionItems({ nodes: [awake] }).map((i) => i.text), ["laptop is unreachable"]);
});

test("the node page says it is asleep and offers mute buttons, or shows the mute", () => {
  const page = renderNodes({ nodes: [laptop], projects: [], alerts: { mutes: [] } }, { nodeId: "laptop", range: "1h", points: [], processes: null });
  assert.match(page, /asleep or switched off/);
  assert.match(page, /Asleep, last seen/);
  assert.match(page, /data-action="mute-node" data-id="laptop" data-hours="8"/);
  const mute = { id: "abc123", node: "laptop", match: null, until: "2026-12-02T08:00:00Z", note: "patching" };
  const muted = renderNodes({ nodes: [laptop], projects: [], alerts: { mutes: [mute] } }, { nodeId: "laptop", range: "1h", points: [], processes: null });
  assert.doesNotMatch(muted, /data-action="mute-node"/);
  assert.match(muted, /muted until .*\(patching\)/);
  assert.match(muted, /data-action="unmute" data-id="abc123"/);
});

test("the alert list shows mutes first and marks muted alerts", () => {
  const data = {
    nodes: [nas],
    alerts: {
      firing: [{ key: "node:nas:service:web", severity: "problem", text: "web on nas failed", since: "2026-12-01T00:00:00Z", muted: true }],
      pending: [],
      resolved: [{ key: "node:nas:disk", severity: "problem", text: "Disk on nas is back below 90%", resolvedAt: "2026-12-01T00:00:00Z" }],
      mutes: [{ id: "m1", node: "nas", match: "node:nas:service:*", until: "2026-12-02T08:00:00Z", note: "<b>upgrade</b>", author: "alice" }],
    },
  };
  const html = renderWidget({ type: "alert-list" }, data, { history: () => [] });
  assert.ok(html.indexOf("Muted: alerts on nas matching node:nas:service:*") < html.indexOf("web on nas failed"));
  assert.match(html, /level-idle[^]*web on nas failed[^]*>Muted</);
  assert.match(html, /back below 90%/);
  assert.ok(html.includes("&lt;b&gt;upgrade&lt;/b&gt;"));
  assert.equal(muteScope({ match: "check:*" }), "alerts matching check:*");
});

test("a project's services on an asleep node are grey, not unreachable", () => {
  const data = { nodes: [laptop], projects: [{ id: "p", name: "P", status: "active", services: ["laptop/web"] }], tasks: [], activity: [] };
  data.nodes = [{ ...laptop, services: [{ name: "web", state: "active" }] }];
  const html = renderProjectPanel(data, "p");
  assert.match(html, /level-idle[^]*>Node asleep</);
  assert.doesNotMatch(html, /Node unreachable/);
});

test("mutes count against the alert list's limit", () => {
  const mutes = Array.from({ length: 5 }, (_, i) => ({ id: `m${i}`, node: "nas", match: null, until: "2026-12-02T08:00:00Z" }));
  const resolved = [{ key: "node:nas:disk", severity: "problem", text: "Disk on nas is back below 90%", resolvedAt: "2026-12-01T00:00:00Z" }];
  const html = renderWidget({ type: "alert-list", limit: 3 }, { nodes: [nas], alerts: { firing: [], pending: [], resolved, mutes } }, { history: () => [] });
  assert.equal((html.match(/data-action="unmute"/g) || []).length, 3);
  assert.match(html, /and 2 more mutes/);
  assert.doesNotMatch(html, /back below 90%/);
  const roomy = renderWidget({ type: "alert-list", limit: 10 }, { nodes: [nas], alerts: { firing: [], pending: [], resolved, mutes } }, { history: () => [] });
  assert.doesNotMatch(roomy, /more mutes/);
  assert.match(roomy, /back below 90%/);
});
