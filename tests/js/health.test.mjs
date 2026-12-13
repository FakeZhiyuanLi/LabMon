// Run with: node --test tests/js/
import test from "node:test";
import assert from "node:assert/strict";
import { attentionItems, serviceLevel, nodeLevel } from "../../assets/js/health.js";
import { collapseRepeats } from "../../assets/js/activity.js";
import { clusterTotals } from "../../assets/js/nodes.js";

const data = {
  nodes: [
    { id: "a", name: "a", status: "offline", lastSuccess: "2026-12-01T00:00:00Z", services: [] },
    {
      id: "b", name: "b", status: "online", metrics: { diskPercent: 93, memoryPercent: 20 },
      services: [
        { name: "web", state: "failed" },
        { name: "backup timer", state: "inactive", subState: "dead" },
        { name: "ok", state: "active" },
      ],
    },
    { id: "c", name: "c", status: "online", metrics: { diskPercent: 40 }, services: [{ name: "x", state: "active" }] },
  ],
  projects: [{ id: "p", name: "P", status: "blocked", nextAction: "wait" }],
  tasks: [{ id: "t", title: "Old", status: "todo", dueDate: "2020-01-01" }],
};

test("attention lists problems before warnings and ignores idle units", () => {
  assert.deepEqual(
    attentionItems(data).map((i) => i.text),
    ["a is unreachable", "b: Disk 93% full", "b: web failed", "P is blocked", "Overdue: Old"],
  );
});

test("service and node levels", () => {
  assert.equal(serviceLevel({ state: "inactive", subState: "dead" }), "idle");
  assert.equal(serviceLevel({ state: "active", stale: true }), "unknown");
  assert.equal(serviceLevel({ state: "not-found" }), "problem");
  assert.equal(serviceLevel({ state: "activating", subState: "restarting" }), "ok");
  assert.equal(serviceLevel({ state: "unavailable" }), "unknown");
  assert.equal(nodeLevel(data.nodes[0]), "problem");
  assert.equal(nodeLevel(data.nodes[1]), "problem");
  assert.equal(nodeLevel(data.nodes[2]), "ok");
});

test("cluster totals weight CPU by cores and skip unreachable nodes", () => {
  const t = clusterTotals([
    { status: "online", metrics: { cpuPercent: 10, cpuCores: 24, memoryUsedBytes: 4, memoryTotalBytes: 32, diskUsedBytes: 100, diskTotalBytes: 200 }, services: [{ state: "active" }] },
    { status: "online", metrics: { cpuPercent: 50, cpuCores: 2, memoryUsedBytes: 1, memoryTotalBytes: 4 }, services: [{ state: "failed" }] },
    { status: "offline", metrics: { cpuPercent: 99, cpuCores: 8, memoryUsedBytes: 99, memoryTotalBytes: 99 }, services: [] },
  ]);
  assert.equal(t.online, 2);
  assert.equal(t.total, 3);
  assert.equal(t.cores, 26);
  assert.equal(t.cpuPercent.toFixed(2), ((10 * 24 + 50 * 2) / 26).toFixed(2));
  assert.equal(t.memUsed, 5);
  assert.equal(t.memTotal, 36);
  assert.deepEqual(t.services, { ok: 1, idle: 0, problem: 1, unknown: 0 });
  const unknown = clusterTotals([{ status: "online", metrics: {}, services: [{ state: "active" }, { state: "unavailable" }] }]);
  assert.deepEqual(unknown.services, { ok: 1, idle: 0, problem: 0, unknown: 1 });
});

test("repeated automatic entries collapse, notes never do", () => {
  const feed = collapseRepeats([
    { kind: "project", projectId: "x", text: "Updated project: X" },
    { kind: "project", projectId: "x", text: "Updated project: X" },
    { kind: "note", projectId: "x", text: "n" },
    { kind: "note", projectId: "x", text: "n" },
  ]);
  assert.deepEqual(feed.map((a) => a.repeat || 1), [2, 1, 1]);
});

test("an SSH node whose reader is gone says so and names the fix", () => {
  const nodes = [
    { id: "nas", name: "NAS", status: "stale", error: "reader_missing", lastSuccess: "2026-01-01T00:00:00Z" },
    { id: "tower", name: "Tower", status: "offline", error: "reader_missing", lastSuccess: null },
    { id: "pi", name: "Pi", status: "stale", error: "timeout", lastSuccess: "2026-01-01T00:00:00Z" },
  ];
  const texts = attentionItems({ nodes, services: {}, checks: {} }).map((i) => i.text);
  assert.ok(texts.includes("NAS: its reader is missing (rebooted?) - run ssh-add again"));
  assert.ok(texts.includes("Tower: its reader is missing (rebooted?) - run ssh-add again"));
  assert.ok(texts.includes("Pi stopped reporting"));
});
