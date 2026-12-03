// Run with: node --test tests/js/
import test from "node:test";
import assert from "node:assert/strict";
import { groupByName, sortProcesses, nextProcessSort, visibleProcesses, renderProcesses, defaultProcessView } from "../../assets/js/processes.js";
import { hourStrip, renderDetail, parseHistoryKey, historyUrl } from "../../assets/js/detail.js";
import { historyAttrs } from "../../assets/js/ui.js";

const items = [
  { pid: 1, name: "python3", user: "alice", cpuPercent: 50, memoryPercent: 1, memoryBytes: 100, threads: 2, state: "R" },
  { pid: 2, name: "python3", user: "alice", cpuPercent: 30, memoryPercent: 2, memoryBytes: 300, threads: 3, state: "S" },
  { pid: 3, name: "<nginx>", user: "www", cpuPercent: 60, memoryPercent: 0.5, memoryBytes: 50, threads: null, state: "S" },
];

test("processes sort, group by program and filter", () => {
  assert.deepEqual(sortProcesses(items, { key: "cpuPercent", dir: "desc" }).map((p) => p.pid), [3, 1, 2]);
  assert.deepEqual(sortProcesses(items, { key: "threads", dir: "desc" }).map((p) => p.pid), [2, 1, 3]); // missing values last
  const grouped = groupByName(items);
  assert.equal(grouped.find((g) => g.name === "python3").cpuPercent, 80);
  assert.equal(grouped.find((g) => g.name === "python3").count, 2);
  assert.deepEqual(nextProcessSort({ key: "cpuPercent", dir: "desc" }, "name"), { key: "name", dir: "asc" });
  assert.deepEqual(nextProcessSort({ key: "name", dir: "asc" }, "name"), { key: "name", dir: "desc" });
  const view = { ...defaultProcessView(), data: { available: true, items }, q: "alice", group: true };
  assert.deepEqual(visibleProcesses(view).map((p) => p.name), ["python3"]);
});

test("the process panel escapes names and says when a node does not report", () => {
  const html = renderProcesses({ ...defaultProcessView(), data: { available: true, total: 3, items, checkedAt: new Date().toISOString() } }, 8);
  assert.ok(html.includes("&lt;nginx&gt;") && !html.includes("<nginx>"));
  assert.match(html, /goes up to 800%/);
  assert.match(renderProcesses({ ...defaultProcessView(), data: { available: false, items: [], hint: "Add read_processes" } }, 4), /Add read_processes/);
});

test("history keys round-trip and the hour strip always has 168 slots", () => {
  const attrs = historyAttrs("service", "rack1", "Web / API|v2");
  const key = attrs.match(/data-history="([^"]+)"/)[1].replace(/&#39;/g, "'");
  assert.deepEqual(parseHistoryKey(key), { kind: "service", node: "rack1", name: "Web / API|v2" });
  assert.equal(historyUrl({ kind: "service", node: "rack1", name: "Web / API" }), "/api/history/service/rack1/Web%20%2F%20API");
  const now = Date.UTC(2026, 11, 3, 12, 30);
  const strip = hourStrip([{ at: new Date(Date.UTC(2026, 11, 3, 12)).toISOString(), ratio: 1 }], now);
  assert.equal((strip.match(/class="hour /g) || []).length, 168);
  assert.equal((strip.match(/hour-ok/g) || []).length, 1);
});

test("the detail panel shows uptime, changes and related projects, escaped", () => {
  const html = renderDetail({ kind: "service", node: "a", nodeName: "a", name: "<web>", current: { state: "active", subState: "running" },
    uptime: { "24h": 99.5, "7d": 100, "30d": null }, events: [{ state: "active", at: new Date().toISOString(), running: true }], hours: [],
    projects: [{ id: "p1", name: "Site", status: "active" }], alerts: [], stateSince: new Date().toISOString(), stateSinceExact: true, firstSeen: new Date().toISOString() });
  assert.ok(html.includes("&lt;web&gt;"));
  assert.match(html, /99.5%/);
  assert.match(html, /#projects\/p1/);
  assert.match(renderDetail({ error: "gone" }), /gone/);
});
