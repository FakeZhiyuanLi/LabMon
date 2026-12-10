// Run with: node --test tests/js/
import test from "node:test";
import assert from "node:assert/strict";
import { nodeIssues, nodeDisks, fullDisks, nodeLevel } from "../../assets/js/health.js";
import { renderMetric } from "../../assets/js/metric.js";
import { renderNodes } from "../../assets/js/nodes.js";
import { alertTarget, renderWidget } from "../../assets/js/widgets.js";

const TB = 1024 ** 4;
const disk = (mount, percent, extra = {}) => ({ mount, fsType: "ext4", usedBytes: percent * TB / 100, totalBytes: TB, percent, ...extra });
const nas = {
  id: "nas", name: "nas", status: "online", lastSuccess: new Date().toISOString(), source: { url: "http://100.64.0.7:61208" },
  metrics: { cpuPercent: 5, memoryPercent: 30, diskPercent: 8, diskUsedBytes: 0.08 * TB, diskTotalBytes: TB, diskMount: "/" },
  disks: [disk("/", 8), disk("/mnt/backup", 40), disk("/mnt/disk2", 85, { fsType: "xfs" }), disk("/mnt/tank", 97, { fsType: "zfs", device: "tank" }), disk("/mnt/disk3", 91)],
  services: [],
};

test("every file system that fills up is an issue, named by its mount", () => {
  assert.deepEqual(nodeIssues(nas).map((i) => [i.level, i.text, i.metric]), [
    ["problem", "Disk /mnt/tank 97% full", "disk"],
    ["problem", "Disk /mnt/disk3 91% full", "disk"],
    ["warn", "Disk /mnt/disk2 85% full", "disk"],
  ]);
  assert.equal(nodeLevel(nas), "problem");
  assert.deepEqual(fullDisks(nas).map((d) => d.mount), ["/mnt/tank", "/mnt/disk3", "/mnt/disk2"]);
  // One disk, or a node from an older hub: no mount in the text.
  const old = { status: "online", metrics: { diskPercent: 93, diskMount: "/" }, services: [] };
  assert.deepEqual(nodeIssues(old).map((i) => i.text), ["Disk 93% full"]);
  assert.deepEqual(nodeDisks(old).map((d) => d.mount), ["/"]);
  assert.deepEqual(nodeIssues({ ...old, disks: [disk("/", 93)] }).map((i) => i.text), ["Disk 93% full"]);
  // A read-only "/" (the hub keeps it only as the main disk) cannot fill up.
  assert.deepEqual(nodeIssues({ ...old, disks: [disk("/", 99, { readOnly: true }), disk("/mnt/data", 91)] }).map((i) => i.text), ["Disk /mnt/data 91% full"]);
});

test("the node card shows the main disk and the fullest others, not every mount", () => {
  const html = renderWidget({ type: "node-grid" }, { nodes: [nas] }, { history: () => [] });
  assert.match(html, /<div class="meter-row meter-mount" title="\/mnt\/tank"><span>tank<\/span>/);
  assert.match(html, /title="\/mnt\/disk3"/);
  assert.doesNotMatch(html, /title="\/mnt\/disk2"|title="\/mnt\/backup"/);
  assert.match(html, /1 more disk over 80%/);
  const calm = renderWidget({ type: "node-grid" }, { nodes: [{ ...nas, disks: [disk("/", 8), disk("/mnt/backup", 40)] }] }, { history: () => [] });
  assert.doesNotMatch(calm, /meter-mount|meter-more/);
});

test("the node page names the fullest disk and its disk panel lists every file system", () => {
  const page = renderNodes({ nodes: [nas], projects: [] }, { nodeId: "nas", range: "1h", points: [], processes: null });
  assert.match(page, /on \/ · \/mnt\/tank 97%/);
  const calm = renderNodes({ nodes: [{ ...nas, disks: [disk("/", 8), disk("/mnt/backup", 40)] }], projects: [] }, { nodeId: "nas", range: "1h", points: [], processes: null });
  assert.match(calm, /on \/ · 1 more/);
  const panel = renderMetric("disk", nas, { range: "24h", points: [] });
  assert.match(panel, /File systems/);
  assert.match(panel, /<li class="svc-row level-problem">.*?\/mnt\/tank<small>ZFS pool tank · /);
  assert.match(panel, /\/<small>main disk · ext4 · /);
  assert.doesNotMatch(renderMetric("disk", { ...nas, disks: [disk("/", 8)] }, { range: "24h", points: [] }), /File systems/);
});

test("a per-mount disk alert opens the node's disk panel", () => {
  assert.deepEqual(alertTarget("node:nas:disk:/mnt/tank", [nas]), { href: "#nodes/nas/disk" });
});
