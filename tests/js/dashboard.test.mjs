// Run with: node --test tests/js/
import test from "node:test";
import assert from "node:assert/strict";
import { resolveRoute, renderPage, historyNeeds, navHTML, previewBanner, landingId } from "../../assets/js/dashboard.js";
import { renderWidget, WIDGETS } from "../../assets/js/widgets.js";

const spec = {
  schema: 1,
  title: "Lab",
  nav: ["home", "nodes"],
  pages: [
    { id: "home", title: "Home", widgets: [] },
    { id: "hidden", title: "Hidden", widgets: [] },
  ],
};
const data = {
  nodes: [{ id: "alpha", name: "alpha", status: "online", metrics: { cpuPercent: 12.5 }, services: [{ name: "web", state: "failed" }] }],
  projects: [{ id: "p1", name: "Backups", status: "active", node: "alpha", links: [{ label: "Docs", url: "https://example.org/" }] }],
  tasks: [{ id: "t1", projectId: "p1", title: "Check", status: "todo", priority: "urgent" }],
  activity: [],
};
const ctx = { history: () => [] };

test("routes resolve to built-ins, spec pages, or the landing page", () => {
  assert.equal(resolveRoute(spec, "nodes"), "nodes");
  assert.equal(resolveRoute(spec, "tasks"), "tasks"); // built-in, even when not in the nav
  assert.equal(resolveRoute(spec, "hidden"), "hidden");
  assert.equal(resolveRoute(spec, "nope"), "home");
  assert.equal(landingId(spec), "home");
});

test("nav lists the spec's pages in order with escaped titles", () => {
  const html = navHTML({ ...spec, pages: [{ id: "home", title: "<b>Home</b>", widgets: [] }] });
  assert.match(html, /href="#home".*href="#nodes"/s);
  assert.ok(html.includes("&lt;b&gt;Home&lt;/b&gt;"));
});

test("two half widgets share a row; a lone half spans the page", () => {
  const page = { widgets: [{ type: "text", body: "a", width: "half" }, { type: "text", body: "b", width: "half" }, { type: "text", body: "c", width: "half" }] };
  const html = renderPage(page, data, ctx);
  assert.equal((html.match(/split-even/g) || []).length, 1);
  assert.ok(html.indexOf(">c<") > html.indexOf("</div>"));
});

test("every catalog widget renders, and text is escaped", () => {
  for (const type of Object.keys(WIDGETS)) {
    const widget = { type, node: "alpha", metric: "cpuPercent", items: [{ label: "x", url: "https://example.org/" }], body: "<script>alert(1)</script>" };
    const html = renderWidget(widget, data, ctx);
    assert.equal(typeof html, "string", type);
    assert.ok(!html.includes("<script>"), type);
  }
});

test("unknown widgets and missing nodes degrade to a note", () => {
  assert.match(renderWidget({ type: "iframe" }, data, ctx), /Unknown widget/);
  assert.match(renderWidget({ type: "metric-chart", node: "ghost", metric: "cpuPercent" }, data, ctx), /not registered/);
  assert.equal(renderWidget({ type: "links", items: [{ label: "x", url: "javascript:alert(1)" }] }, data, ctx).includes("javascript:"), false);
});

test("filters: failed services and urgent tasks first", () => {
  assert.match(renderWidget({ type: "service-list", status: "problem" }, data, ctx), /web/);
  assert.match(renderWidget({ type: "task-list" }, data, ctx), /Check.*Urgent/s);
});

test("the summary never calls an empty lab healthy", () => {
  const html = renderWidget({ type: "summary" }, { nodes: [], projects: [], tasks: [], activity: [] }, ctx);
  assert.match(html, /No nodes yet/);
  assert.doesNotMatch(html, /Everything is running|restart the hub/);
});

test("charts request the history they need, deduplicated by the caller", () => {
  const page = { widgets: [{ type: "metric-chart", node: "alpha", metric: "cpuPercent" }, { type: "metric-chart", node: "alpha", metric: "diskPercent", range: "24h" }, { type: "summary" }] };
  assert.deepEqual(historyNeeds(page), [["alpha", "1h"], ["alpha", "24h"]]);
});

test("health checks show results from the hub and failures need attention", async () => {
  const { attentionItems } = await import("../../assets/js/health.js");
  const widget = { type: "http-check", checks: [{ label: "Web", url: "http://alpha:8080/" }, { label: "API", url: "http://alpha:9000/" }, { label: "New", url: "http://alpha:7000/" }] };
  const withChecks = { ...data, checks: { "http://alpha:8080/": { status: "up", httpStatus: 200, latencyMs: 12 }, "http://alpha:9000/": { status: "down", error: "timeout" } } };
  const html = renderWidget(widget, withChecks, ctx);
  assert.match(html, /Up.*200 · 12 ms/s);
  assert.match(html, /Down.*timeout/s);
  assert.match(html, /Waiting for the first check/);
  assert.ok(attentionItems(withChecks).some((i) => i.level === "problem" && /Health check failed: alpha/.test(i.text)));
});

test("a check the hub skipped says why instead of waiting forever", async () => {
  const { attentionItems } = await import("../../assets/js/health.js");
  const widget = { type: "http-check", checks: [{ label: "Late", url: "http://alpha:7000/" }] };
  const skipped = { ...data, checks: { "http://alpha:7000/": { status: "skipped", error: "not checked: the hub runs at most 130 health checks" } } };
  const html = renderWidget(widget, skipped, ctx);
  assert.match(html, /level-warn/);
  assert.match(html, /Not checked.*at most 130/s);
  assert.doesNotMatch(html, /Waiting/);
  assert.ok(attentionItems(skipped).some((i) => i.level === "warn" && /Health check not run: alpha/.test(i.text) && /at most 130/.test(i.detail)));
});

test("environments render as a widget and readiness rows read as installed", async () => {
  const { serviceLevel, serviceText, serviceCounts } = await import("../../assets/js/health.js");
  const withEnvs = { ...data, nodes: [{ ...data.nodes[0], environments: [
    { id: "a", name: "proj-web", state: "Running", kind: "Incus", memoryBytes: 1048576, memoryLimit: "4GiB", url: "http://node:6080/vnc.html" },
    { id: "b", name: "proj-db", state: "Stopped", kind: "Incus" },
  ] }] };
  const html = renderWidget({ type: "environment-list" }, withEnvs, ctx);
  assert.ok(html.indexOf("proj-web") < html.indexOf("proj-db"));
  assert.match(html, /Desktop/);
  assert.match(renderWidget({ type: "environment-list", state: "stopped" }, withEnvs, ctx), /proj-db/);
  assert.doesNotMatch(renderWidget({ type: "environment-list", state: "stopped" }, withEnvs, ctx), /proj-web/);
  const tool = { name: "Claude Code", state: "installed", subState: "readiness" };
  assert.equal(serviceLevel(tool), "ok");
  assert.equal(serviceText({ ...tool, state: "unavailable" }), "Not installed");
  assert.equal(serviceCounts({ services: [tool, { state: "active" }] }).ok, 1);
});

test("the preview banner says how to apply and escapes the note", () => {
  const html = previewBanner({ id: "abcd1234", status: "open", author: "claude-code", note: "<i>x</i>" });
  assert.match(html, /labmon dashboard apply abcd1234/);
  assert.ok(html.includes("&lt;i&gt;x&lt;/i&gt;"));
  assert.equal(previewBanner(null), "");
});

test("alert and tailnet widgets render from the overview", () => {
  const withAlerts = { ...data, alerts: { firing: [{ key: "a", severity: "problem", text: "Disk on alpha is 95% full", since: "2026-01-01T00:00:00Z" }], pending: [], resolved: [] } };
  assert.match(renderWidget({ type: "alert-list" }, withAlerts, ctx), /Disk on alpha is 95% full.*Firing/s);
  assert.match(renderWidget({ type: "alert-list" }, data, ctx), /No alerts/);
  const soon = new Date(Date.now() + 3 * 86400000).toISOString();
  const withTailnet = { ...data, tailnet: { devices: [{ name: "phone", dnsName: "phone.x", os: "iOS", owner: "", tags: [], online: false, keyExpiry: soon, addresses: [] }] } };
  assert.match(renderWidget({ type: "tailnet-devices" }, withTailnet, ctx), /phone.*days left/s);
});

test("a project is flagged when a service it depends on fails", async () => {
  const { attentionItems } = await import("../../assets/js/health.js");
  const linked = { ...data, projects: [{ ...data.projects[0], services: ["alpha/web"] }] };
  assert.ok(attentionItems(linked).some((i) => /Backups is affected: web on alpha is down/.test(i.text)));
});
