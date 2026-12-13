// Run with: node --test tests/js/
import test from "node:test";
import assert from "node:assert/strict";
import { renderMetric, bigChart, rangeStats, diskTrend, niceTop, metricAttrs, METRIC_KINDS, METRIC_OF_KEY } from "../../assets/js/metric.js";
import { renderNodes, nodeTable } from "../../assets/js/nodes.js";
import { nodeIssues } from "../../assets/js/health.js";
import { alertTarget, renderWidget } from "../../assets/js/widgets.js";
import { nodeOfDevice, deviceRows } from "../../assets/js/tailnet.js";
import { renderBreakdown } from "../../assets/js/breakdown.js";

const GB = 1024 ** 3;
const HOUR = 3600000;
const start = Date.parse("2026-12-03T00:00:00Z");
const points = Array.from({ length: 25 }, (_, i) => ({
  at: new Date(start + i * HOUR).toISOString(),
  cpuPercent: 10 + i, memoryPercent: 50, diskPercent: 50 + i * 0.1, temperatureC: 50 + (i % 5),
  networkRxBytesPerSec: 1000 * (i + 1), networkTxBytesPerSec: 500, cpuFreqPercent: 90, throttleEvents: i === 3 ? 2 : 0, throttledSeconds: i === 3 ? 1.5 : 0,
}));
const node = {
  id: "nas", name: "nas", role: "Storage", status: "online", lastSuccess: new Date().toISOString(), source: { url: "http://100.64.0.7:61208" },
  metrics: { cpuPercent: 40, cpuCores: 4, load1: 2, temperatureC: 85, cpuFreqMhz: 2400, cpuMaxFreqMhz: 3000, cpuFreqPercent: 80, throttleCount: 7, throttleEvents: 1,
    memoryUsedBytes: 6 * GB, memoryTotalBytes: 8 * GB, memoryPercent: 75, diskUsedBytes: 950 * GB, diskTotalBytes: 1000 * GB, diskPercent: 95, diskMount: "/volume1",
    networkRxBytesPerSec: 5e6, networkTxBytesPerSec: 1e6, networkInterface: "eth0" },
  services: [{ name: "backup", state: "failed" }],
};

test("every resource panel renders its range, numbers and chart without gaps", () => {
  for (const kind of Object.keys(METRIC_KINDS)) {
    const html = renderMetric(kind, node, { range: "24h", points, processes: { available: true, items: [{ name: "python3", cpuPercent: 30, memoryBytes: GB }] } });
    assert.match(html, /id="detail-title"/, kind);
    assert.match(html, /data-metric-set-range="24h" aria-pressed="true"/, kind);
    assert.match(html, /class="mchart"/, kind);
    assert.doesNotMatch(html, /undefined|NaN/, kind);
  }
  assert.match(renderMetric("cpu", node, { range: "1h", points: [], loading: true }), /Loading the last hour/);
  assert.match(renderMetric("memory", node, { range: "1h", points }), /Loading the process list/);
  assert.match(renderMetric("cpu", node, { range: "1h", points, processes: { available: false, hint: "No processes here." } }), /No processes here/);
});

test("the panel lists the busiest programs and links to the comparison", () => {
  const processes = { available: true, items: [{ name: "a", cpuPercent: 5, memoryBytes: 1 }, { name: "<b>", cpuPercent: 50, memoryBytes: 2 }, { name: "a", cpuPercent: 10, memoryBytes: 1 }] };
  const html = renderMetric("cpu", node, { range: "24h", points, processes });
  assert.ok(html.indexOf("&lt;b&gt;") < html.indexOf(">a<small>2 processes"), "busiest first, grouped by name");
  assert.match(html, /data-total="cpu"/);
  assert.match(html, /href="#nodes\/nas"/);
  assert.doesNotMatch(renderMetric("cpu", node, { range: "24h", points, onNodePage: true }), /href="#nodes\/nas"/);
  assert.doesNotMatch(renderMetric("temperature", node, { range: "24h", points }), /data-total=/);
});

test("the large chart has value and time axes and reference lines", () => {
  // Reference lines raise the axis so they show; one above a fixed top is left out.
  const html = bigChart(points, "temperatureC", { range: "24h", marks: [{ value: 80, label: "warm" }] });
  assert.match(html, /mchart-tick" style="top:0.00%">80/);
  assert.match(html, /mchart-tick" style="top:100.00%">0/);
  assert.match(html, />warm</);
  assert.doesNotMatch(bigChart(points, "cpuPercent", { range: "24h", max: 100, marks: [{ value: 500, label: "off the chart" }] }), /off the chart/);
  assert.equal((html.match(/<span>[^<]*<\/span>/g) || []).length >= 3, true);
  assert.match(bigChart(points.slice(0, 1), "cpuPercent", { range: "1h" }), /Collecting history/);
  assert.equal(niceTop(57), 60);
  assert.equal(niceTop(0.7), 0.8);
  assert.equal(niceTop(0), 1);
});

test("range figures: average, peak with its time, totals, and the disk's pace", () => {
  const s = rangeStats(points, "cpuPercent");
  assert.equal(s.peak, 34);
  assert.equal(s.peakAt, points[24].at);
  assert.equal(s.low, 10);
  assert.equal(s.average, 22);
  assert.equal(s.seconds, 24 * 3600);
  assert.equal(rangeStats(points, "throttleEvents").sum, 2);
  assert.equal(rangeStats([], "cpuPercent"), null);
  const trend = diskTrend(rangeStats(points, "diskPercent"), 1000 * GB, 950 * GB);
  assert.ok(Math.abs(trend.change - 2.4 * 10 * GB) < 1e6); // 2.4 points of 1000 GB in a day
  assert.ok(Math.abs(trend.daysToFull - 50 / 24) < 0.01);
  assert.equal(diskTrend(rangeStats(points.slice(0, 1), "diskPercent"), 1000 * GB, 1), null);
  assert.match(renderMetric("disk", node, { range: "24h", points }), /Full in<\/dt><dd>about \d+ (hours|days) at this pace/);
});

test("resource tiles on a node's page open their panel; the chart keys map back to panels", () => {
  const html = renderNodes({ nodes: [node], projects: [] }, { nodeId: "nas", range: "1h", points, processes: null });
  for (const kind of ["cpu", "memory", "disk", "network", "temperature", "throttle"]) assert.match(html, new RegExp(`class="tile tile-open" data-metric="${kind}" data-metric-node="nas"`));
  assert.equal(metricAttrs("nope", "nas"), "");
  for (const kind of Object.values(METRIC_OF_KEY)) assert.ok(METRIC_KINDS[kind], kind);
});

test("issues name the chart or service they are about, and open it", () => {
  const issues = nodeIssues(node);
  assert.deepEqual(issues.map((i) => i.metric || i.service), ["disk", "throttle", "backup"]);
  const page = renderNodes({ nodes: [node], projects: [] }, { nodeId: "nas", range: "1h", points: [], processes: null });
  assert.match(page, /data-metric="disk" data-metric-node="nas">Disk 95% full/);
  assert.match(page, /data-history="service\|nas\|backup">backup failed/);
  const overview = renderNodes({ nodes: [node], projects: [] }, {});
  assert.match(overview, /href="#nodes\/nas\/disk">nas: Disk 95% full/);
  const clockOnly = { ...node, metrics: { cpuFreqPercent: 40, temperatureC: 95, cpuPercent: 90, cpuSpeedLimitPercent: 50 } };
  assert.equal(nodeIssues(clockOnly).find((i) => i.text === "Thermal throttling").metric, "clock");
});

test("node table metric cells link to the chart, other cells to the node", () => {
  const html = nodeTable([node], { columns: ["status", "cpu", "disk", "temperature", "uptime"], sort: {} });
  assert.match(html, /<td class="usage cell-open" data-href="#nodes\/nas\/cpu"/);
  assert.match(html, /data-href="#nodes\/nas\/temperature"/);
  assert.match(html, /<tr class="node-row level-[a-z]+" data-href="#nodes\/nas">/);
  const cool = nodeTable([{ ...node, metrics: { ...node.metrics, temperatureC: null } }], { columns: ["temperature"], sort: {} });
  assert.doesNotMatch(cool, /\/temperature"/);
});

test("alerts link to what they are about", () => {
  const nodes = [node];
  assert.deepEqual(alertTarget("node:nas:disk", nodes), { href: "#nodes/nas/disk" });
  assert.deepEqual(alertTarget("node:nas:hot", nodes), { href: "#nodes/nas/temperature" });
  assert.deepEqual(alertTarget("node:nas:throttle", nodes), { href: "#nodes/nas/throttle" });
  assert.deepEqual(alertTarget("node:nas:service:a:b", nodes), { history: "service|nas|a:b", service: "a:b" });
  assert.deepEqual(alertTarget("node:nas:down", nodes), { href: "#nodes/nas" });
  assert.deepEqual(alertTarget("node:gone:disk", nodes), {});
  assert.deepEqual(alertTarget("tailnet:pi:key", nodes), { href: "#tailnet" });
  assert.deepEqual(alertTarget("check:https://x", nodes), {});
  const html = renderWidget({ type: "alert-list" }, { nodes, alerts: { firing: [{ key: "node:nas:disk", severity: "problem", text: "Disk <full>", since: new Date().toISOString() }] } }, {});
  assert.match(html, /<a class="strong-link" href="#nodes\/nas\/disk">Disk &lt;full&gt;<\/a>/);
});

test("widgets: a chart opens its panel at the widget's range; attention rows open the right thing", () => {
  const ctx = { history: () => points };
  const chart = renderWidget({ type: "metric-chart", node: "nas", metric: "networkTxBytesPerSec", range: "7d" }, { nodes: [node] }, ctx);
  assert.match(chart, /data-metric="network" data-metric-node="nas" data-metric-range="7d"/);
  const attention = renderWidget({ type: "attention" }, { nodes: [node], tasks: [{ id: "t1", title: "Late", status: "todo", dueDate: "2020-01-01" }] }, ctx);
  assert.match(attention, /href="#nodes\/nas\/disk"/);
  assert.match(attention, /<button type="button" class="attention-row" data-history="service\|nas\|backup">/);
  assert.match(attention, /data-action="edit-task" data-id="t1"/);
});

test("tailnet rows of monitored devices open their node", () => {
  const device = { name: "nas-host", dnsName: "nas-host.example.ts.net", monitored: true, online: true, tags: [], addresses: ["100.64.0.7"] };
  assert.equal(nodeOfDevice(device, [node]).id, "nas");
  assert.equal(nodeOfDevice({ ...device, monitored: false }, [node]), null);
  assert.match(deviceRows([device], 1, [node]), /<tr data-href="#nodes\/nas"/);
  assert.doesNotMatch(deviceRows([device], 1), /data-href/);
});

test("breakdown trends and named nodes open that node's chart", () => {
  const html = renderBreakdown("cpu", [node], { history: () => points });
  assert.match(html, /class="bd-open" data-metric="cpu" data-metric-node="nas" data-metric-range="24h"/);
  assert.match(html, /data-metric="temperature" data-metric-node="nas"/);
  assert.match(renderBreakdown("disk", [node], { history: () => points }), /Most room.*data-metric="disk"/s);
});

test("the big chart's time axis is the whole range, so a gap sits where it happened", () => {
  const now = Date.parse("2026-12-03T11:00:00Z");
  const points = [0, 1, 2, 40, 41].map((m) => ({ at: new Date(now - 3600000 + m * 60000).toISOString(), cpuPercent: 10 + m }));
  const html = bigChart(points, "cpuPercent", { range: "1h", max: 100, now });
  const label = (t) => new Date(t).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
  const axis = [...html.match(/class="mchart-x"[^>]*>(.*?)<\/div>/)[1].matchAll(/<span>([^<]*)<\/span>/g)].map((m) => m[1]);
  assert.deepEqual(axis, [label(now - 3600000), label(now - 1800000), label(now)]);
  assert.equal((html.match(/class="spark-line" d="([^"]*)"/)[1].match(/M/g) || []).length, 2);
});
