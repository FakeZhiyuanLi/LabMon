// Run with: node --test tests/js/
import test from "node:test";
import assert from "node:assert/strict";
import { renderBreakdown, topPrograms, TOTAL_KINDS, TREND_KEY, PROCESS_SORT } from "../../assets/js/breakdown.js";
import { clusterTotals, totalsStrip } from "../../assets/js/nodes.js";

const GB = 1024 ** 3;
const nodes = [
  {
    id: "nas", name: "nas", role: "Storage", status: "online", lastSuccess: new Date().toISOString(), latencyMs: 12,
    metrics: { cpuPercent: 20, cpuCores: 4, load1: 1.5, temperatureC: 50, memoryUsedBytes: 6 * GB, memoryTotalBytes: 8 * GB, memoryPercent: 75,
      diskUsedBytes: 900 * GB, diskTotalBytes: 1000 * GB, diskPercent: 90, diskMount: "/volume1", networkRxBytesPerSec: 5e6, networkTxBytesPerSec: 1e6 },
    services: [{ name: "smbd", state: "active" }, { name: "backup", state: "failed" }],
    environments: [{ name: "jellyfin", kind: "Docker", state: "running" }, { name: "old-vm", kind: "Incus", state: "stopped" }],
  },
  {
    id: "gpu", name: "gpu", role: "Training", status: "online", transport: "ssh", lastSuccess: new Date().toISOString(),
    metrics: { cpuPercent: 80, cpuCores: 16, memoryUsedBytes: 10 * GB, memoryTotalBytes: 64 * GB, memoryPercent: 15.6,
      diskUsedBytes: 100 * GB, diskTotalBytes: 2000 * GB, diskPercent: 5, networkRxBytesPerSec: 1e5, networkTxBytesPerSec: 2e5 },
    services: [{ name: "trainer", state: "active" }],
  },
  { id: "pi", name: "pi", role: "Home", status: "offline", lastSuccess: null, metrics: {}, services: [] },
];

test("every total renders a titled panel, and an empty cluster says so", () => {
  for (const kind of TOTAL_KINDS) {
    const html = renderBreakdown(kind, nodes);
    assert.match(html, /id="detail-title"/, kind);
    assert.doesNotMatch(html, /undefined|NaN/, kind);
  }
  assert.match(renderBreakdown("cpu", []), /No nodes yet/);
});

test("CPU is weighted by cores and lists nodes busiest first, with the offline one last", () => {
  const html = renderBreakdown("cpu", nodes);
  const busy = (20 * 4 + 80 * 16) / 100; // 13.6 of 20 cores
  assert.match(html, new RegExp(`${busy} of 20 cores busy`));
  assert.ok(html.indexOf("#nodes/gpu") < html.indexOf("#nodes/nas"));
  assert.ok(html.indexOf("#nodes/nas") < html.indexOf("#nodes/pi"));
  assert.match(html, /Loading process lists/); // processes come later
});

test("the busiest programs come from every node, grouped by name", () => {
  const processes = new Map([
    ["nas", { available: true, items: [{ name: "python3", cpuPercent: 30, memoryBytes: 100 }, { name: "python3", cpuPercent: 20, memoryBytes: 50 }] }],
    ["gpu", { available: true, items: [{ name: "trainer", cpuPercent: 400, memoryBytes: 9 * GB }, { name: "<b>x</b>", cpuPercent: 1, memoryBytes: 1 }] }],
  ]);
  const top = topPrograms(nodes, processes, "cpuPercent");
  assert.deepEqual(top.map((r) => [r.name, r.node.id, r.count]), [["trainer", "gpu", 1], ["python3", "nas", 2], ["<b>x</b>", "gpu", 1]]);
  const html = renderBreakdown("memory", nodes, { processes });
  assert.match(html, /Busiest programs by memory/);
  assert.match(html, /&lt;b&gt;x&lt;\/b&gt;/); // names are escaped
  assert.doesNotMatch(html, /<b>x<\/b>/);
});

test("disk and memory flag the fullest node; services and containers list what is not running first", () => {
  assert.match(renderBreakdown("disk", nodes), /Fullest disk<\/span><strong class="num">90%/);
  const services = renderBreakdown("services", nodes);
  assert.ok(services.indexOf("backup") < services.indexOf("smbd"));
  assert.match(services, /data-history="service\|nas\|backup"/);
  assert.match(renderBreakdown("environments", nodes), /data-history="environment\|nas\|old-vm"/);
  assert.match(renderBreakdown("nodes", nodes), /2 of 3 reporting/);
});

test("trends show for the totals that have history", () => {
  const points = [{ at: "2026-12-04T00:00:00Z", cpuPercent: 10 }, { at: "2026-12-04T01:00:00Z", cpuPercent: 30 }];
  const html = renderBreakdown("cpu", nodes, { history: (id) => (id === "nas" ? points : []) });
  assert.match(html, /data-values="10,30"/);
  assert.match(html, /Loading 24 hours/);
  assert.deepEqual(Object.keys(TREND_KEY).sort(), ["cpu", "disk", "memory", "network"]);
  assert.deepEqual(Object.keys(PROCESS_SORT).sort(), ["cpu", "memory"]);
});

test("each tile is a button that names its breakdown, scoped to the widget's nodes", () => {
  const strip = totalsStrip(clusterTotals(nodes), ["nas", "gpu"]);
  for (const kind of TOTAL_KINDS) assert.match(strip, new RegExp(`<button type="button" class="stat stat-open" data-total="${kind}" data-total-nodes="nas,gpu"`));
  assert.doesNotMatch(totalsStrip(clusterTotals(nodes)), /data-total-nodes/);
});
