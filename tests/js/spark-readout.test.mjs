// Run with: node --test tests/js/
import test from "node:test";
import assert from "node:assert/strict";
import { sparkline, sparkReadout, sparkSummary, isHourlyRange } from "../../assets/js/ui.js";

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
