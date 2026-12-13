// Run with: node --test tests/js/
import test from "node:test";
import assert from "node:assert/strict";
import { nodeIssues, nodeLevel, poolLevel, smartLevel } from "../../assets/js/health.js";
import { renderNodes } from "../../assets/js/nodes.js";

const GB = 1024 ** 3;
const base = {
  id: "box", name: "box", status: "online", lastSuccess: new Date().toISOString(), source: { url: "ssh://box" },
  metrics: { cpuPercent: 5, memoryPercent: 30, diskPercent: 10 }, services: [],
};
const page = (node) => renderNodes({ nodes: [node], projects: [] }, { nodeId: node.id, range: "1h", points: [], processes: null });

test("a node with GPUs gets a GPU tile and a panel listing each one", () => {
  const node = {
    ...base,
    metrics: { ...base.metrics, gpuPercent: 87, gpuTemperatureC: 71 },
    gpus: [
      { id: "nvidia0", name: "RTX 4090", percent: 87, memoryUsedBytes: 18 * GB, memoryTotalBytes: 24 * GB, temperatureC: 71, powerWatts: 312.4 },
      { id: "gpu0", name: "Apple M5 Max", percent: 3, memoryUsedBytes: 0.7 * GB, memoryTotalBytes: null, temperatureC: null, powerWatts: null },
    ],
  };
  const html = page(node);
  assert.match(html, /<span>GPU<\/span><strong class="num">87\.0%<\/strong><\/div><small>2 GPUs, busiest · 71 °C<\/small>/);
  assert.match(html, /<h2>GPUs <span class="count">2<\/span>/);
  assert.match(html, /RTX 4090<small>71 °C · 18\.0 GB of 24\.0 GB · 312 W<\/small>/);
  assert.match(html, /Apple M5 Max<small>716\.8 MB memory<\/small>/);
  assert.doesNotMatch(page(base), /GPUs|<span>GPU<\/span>/);
});

test("a hot GPU, a degraded pool and a failed SMART check are issues", () => {
  const node = {
    ...base,
    metrics: { ...base.metrics, gpuTemperatureC: 93 },
    storage: {
      stale: false, checkedAt: new Date().toISOString(),
      pools: [{ kind: "zfs", name: "tank", health: "degraded", detail: "DEGRADED" }, { kind: "md", name: "md0", health: "ok", detail: "raid1" }],
      drives: [{ device: "sda", model: "WDC", smart: "failed", temperatureC: 36 }, { device: "sdb", model: "", smart: null, temperatureC: 34 }],
    },
  };
  assert.deepEqual(nodeIssues(node).map((i) => [i.level, i.text]), [
    ["warn", "GPU at 93 °C"],
    ["problem", "Pool tank degraded"],
    ["problem", "Drive sda failed its SMART check"],
  ]);
  assert.equal(nodeLevel(node), "problem");
  // An out-of-date reading says nothing either way.
  assert.deepEqual(nodeIssues({ ...node, metrics: base.metrics, storage: { ...node.storage, stale: true } }), []);
});

test("the storage panel shows pools, RAID arrays and drives", () => {
  const storage = {
    stale: false, checkedAt: new Date().toISOString(),
    pools: [{ kind: "zfs", name: "tank", health: "ok", detail: "ONLINE" }, { kind: "md", name: "md1", health: "degraded", detail: "raid5 [3/2] [UU_] rebuilding 8.5%" }],
    drives: [{ device: "sda", model: "WDC WD120EFBX", smart: "passed", temperatureC: 36 }, { device: "nvme0n1", model: "", smart: null, temperatureC: 48 }],
  };
  const html = page({ ...base, storage });
  assert.match(html, /<h2>Storage health<\/h2><p>checked/);
  assert.match(html, /tank<small>ZFS pool · ONLINE<\/small><\/span><span class="svc-state">Healthy/);
  assert.match(html, /level-problem">.*md1<small>RAID array · raid5 \[3\/2\] \[UU_\] rebuilding 8\.5%<\/small><\/span><span class="svc-state text-problem">Degraded/);
  assert.match(html, /sda<small>WDC WD120EFBX<\/small><\/span><span class="svc-state">SMART passed · 36 °C/);
  assert.match(html, /nvme0n1<\/span><span class="svc-state">48 °C/);
  assert.match(page({ ...base, storage: { ...storage, stale: true } }), /out of date/);
  assert.doesNotMatch(page({ ...base, storage: { stale: false, pools: [], drives: [] } }), /Storage health/);
  assert.equal(poolLevel({ health: "failed" }), "problem");
  assert.equal(poolLevel({ health: "ok" }, true), "unknown");
  assert.equal(smartLevel({ smart: "unknown" }), "unknown");
  assert.equal(smartLevel({ smart: null }), "neutral");
});
