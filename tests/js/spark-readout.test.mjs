// Run with: node --test tests/js/
import test from "node:test";
import assert from "node:assert/strict";
import { sparkline, sparkReadout, sparkSummary, isHourlyRange, sparkLayout, sparkSpan, sparkIndexAt } from "../../assets/js/ui.js";

// The wrapper's data attributes, as the browser's dataset would show them.
function dataset(html) {
  const data = {};
  for (const [, name, value] of html.matchAll(/ data-([a-z-]+)="([^"]*)"/g)) {
    const key = name.replace(/-([a-z])/g, (_, c) => c.toUpperCase());
    data[key] = value.replace(/&quot;/g, '"').replace(/&amp;/g, "&").replace(/&#39;/g, "'").replace(/&lt;/g, "<").replace(/&gt;/g, ">");
  }
  return data;
}

const GB = 1024 ** 3;
const points = [
  { at: "2026-12-03T10:00:00Z", cpuPercent: 10, temperatureC: 45, cpuFreqPercent: 80, memoryPercent: 50, networkRxBytesPerSec: 1000, networkTxBytesPerSec: 2000 },
  { at: "2026-12-03T10:15:00Z", cpuPercent: 61.25, temperatureC: 71.5, cpuFreqPercent: null, memoryPercent: 75, networkRxBytesPerSec: 5e6, networkTxBytesPerSec: 3e5 },
  { at: "2026-12-03T10:30:00Z", cpuPercent: 2, temperatureC: null, memoryPercent: 25, networkRxBytesPerSec: 10, networkTxBytesPerSec: null },
];
const node = { id: "ms1", metrics: { cpuCores: 16, memoryTotalBytes: 64 * GB } };
const NOW = Date.parse("2026-12-03T12:30:00Z");

test("the readout shows the value, its moment and what else was happening then", () => {
  const html = sparkReadout(dataset(sparkline(points, "cpuPercent", { max: 100, node })), 1, NOW);
  assert.match(html, /<em>CPU<\/em> 61\.3%/);
  assert.match(html, /Busy<\/em> ≈ 9\.8 of 16 cores/);
  assert.match(html, /Temperature<\/em> 71\.5 °C/);
  assert.doesNotMatch(html, /Clock/); // no clock reading at that moment
  assert.match(html, /2 h ago/);
  assert.match(html, /highest in view/);
  assert.match(sparkReadout(dataset(sparkline(points, "cpuPercent", { max: 100, node })), 2, NOW), /lowest in view/);
});

test("memory shows bytes from the node's size, network shows the other direction", () => {
  const memory = sparkReadout(dataset(sparkline(points, "memoryPercent", { max: 100, node })), 1, NOW);
  assert.match(memory, /Used<\/em> ≈ 48\.0 GB of 64\.0 GB/);
  const network = sparkReadout(dataset(sparkline(points, "networkRxBytesPerSec", { node })), 1, NOW);
  assert.match(network, /<em>In<\/em> 4\.8 MB\/s/);
  assert.match(network, /<em>Out<\/em> 293\.0 KB\/s/);
  // Without a node there is nothing to work amounts out from.
  assert.doesNotMatch(sparkReadout(dataset(sparkline(points, "memoryPercent")), 1, NOW), /Used/);
});

test("longer ranges say each point is an hourly average", () => {
  const html = sparkReadout(dataset(sparkline(points, "cpuPercent", { hourly: true })), 0, NOW);
  assert.match(html, /Average of .*–/);
  assert.ok(isHourlyRange("7d") && isHourlyRange("90d") && !isHourlyRange("24h"));
});

test("the summary gives the average, peak with its time, and low", () => {
  assert.match(sparkSummary(points, "cpuPercent"), /^avg 24\.4% · peak 61\.3% \(.+\) · low 2\.0%$/);
  assert.equal(sparkSummary(points.slice(0, 1), "cpuPercent"), "");
});

// Readings a minute apart from 10:00, with the given minutes missing or null.
function minutes(list) {
  return list.map(([m, v]) => ({ at: new Date(Date.parse("2026-12-03T10:00:00Z") + m * 60000).toISOString(), cpuPercent: v }));
}
const pathOf = (html) => html.match(/class="spark-line" d="([^"]*)"/)[1];

test("sparklines place points by time and break the line across a gap", () => {
  // 10:00-10:03, then nothing until 10:30 (asleep), then 10:30-10:32.
  const points = minutes([[0, 10], [1, 20], [2, 30], [3, 40], [30, 50], [31, 60], [32, 70]]);
  const layout = sparkLayout(points, "cpuPercent");
  assert.deepEqual(layout.map((k) => k.start), [true, false, false, false, true, false, false]);
  assert.equal(layout[4].x.toFixed(4), (30 / 32).toFixed(4)); // by time, not by index (4 of 6)
  const html = sparkline(points, "cpuPercent", { max: 100 });
  assert.equal((pathOf(html).match(/M/g) || []).length, 2);
  assert.match(html, /data-x="0,0\.0313,0\.0625,0\.0938,0\.9375,0\.9688,1"/);
  // The area is filled under each piece only, not across the gap.
  assert.equal((html.match(/class="spark-area" d="([^"]*)"/)[1].match(/Z/g) || []).length, 2);
});

test("a missing reading breaks the line; a lone reading is a dot", () => {
  const points = minutes([[0, 10], [1, 20], [2, null], [3, 40], [4, null], [5, 50], [6, 60]]);
  const layout = sparkLayout(points, "cpuPercent");
  assert.deepEqual(layout.map((k) => k.start), [true, false, true, true, false]);
  const d = pathOf(sparkline(points, "cpuPercent", { max: 100 }));
  assert.equal((d.match(/M/g) || []).length, 3);
  assert.match(d, /h0/); // the reading at 10:03 stands alone
});

test("steady polls stay one line; a range spans up to now", () => {
  const points = minutes([[0, 1], [1, 2], [2, 3], [3, 4], [5, 5], [6, 6]]); // one late poll is not a gap
  assert.equal(sparkLayout(points, "cpuPercent").filter((k) => k.start).length, 1);
  const now = Date.parse("2026-12-03T11:00:00Z");
  const span = sparkSpan(points, "1h", now);
  assert.equal(span.end, now);
  assert.equal(span.start, now - 3600000);
  // The node reported only for the first few minutes of the hour: the line sits at the left.
  const layout = sparkLayout(points, "cpuPercent", { range: "1h", now });
  assert.equal(layout[0].x, 0);
  assert.ok(layout[layout.length - 1].x < 0.11);
  assert.deepEqual(sparkSpan(points), { start: Date.parse(points[0].at), end: Date.parse(points[5].at) });
});

test("the hover finds the reading nearest the pointer by position", () => {
  const xs = [0, 0.1, 0.2, 0.9, 1];
  assert.equal(sparkIndexAt(xs, 0), 0);
  assert.equal(sparkIndexAt(xs, 0.5), 2); // in the gap, the nearer side
  assert.equal(sparkIndexAt(xs, 0.6), 3);
  assert.equal(sparkIndexAt(xs, 1), 4);
});
