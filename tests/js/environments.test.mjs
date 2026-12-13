// Run with: node --test tests/js/
import test from "node:test";
import assert from "node:assert/strict";
import { renderNodes } from "../../assets/js/nodes.js";

const base = {
  id: "pve", name: "pve", status: "online", lastSuccess: new Date().toISOString(), source: { url: "http://100.64.0.9:61208" },
  metrics: { cpuPercent: 5, memoryPercent: 30 }, disks: [], services: [],
};
const page = (node) => renderNodes({ nodes: [node], projects: [] }, { nodeId: node.id, range: "1h", points: [], processes: null });

test("invalid environments settings on the node are said, not shown as an empty list", () => {
  assert.doesNotMatch(page({ ...base, environments: [] }), /Environments/);
  const broken = page({ ...base, environments: [], environmentsError: "config" });
  assert.match(broken, /Environments/);
  assert.match(broken, /environments block in this node.{1,6}s services.json is invalid/);
  const kept = page({ ...base, environmentsError: "config", environments: [{ name: "web", kind: "Proxmox VM", state: "unknown", stale: true }] });
  assert.match(kept, /is invalid/);
  assert.match(kept, />web</);
});

test("a running container with a failing health check still counts as running", () => {
  const html = page({ ...base, environments: [{ name: "db", kind: "Docker", state: "running (unhealthy)" }, { name: "old", kind: "Docker", state: "exited" }] });
  assert.match(html, /1 of 2 running/);
  assert.match(html, /running \(unhealthy\)/);
});

test("Proxmox and libvirt guests show with their kind", () => {
  const html = page({ ...base, environments: [{ name: "media", kind: "Proxmox LXC", state: "running", memoryBytes: 2 ** 30, memoryLimit: "2GiB" },
                                              { name: "win11", kind: "libvirt VM", state: "shut off" }] });
  assert.match(html, /Proxmox LXC/);
  assert.match(html, /libvirt VM/);
  assert.match(html, /1 of 2 running/);
});
