// Turns raw observations into a judgement the user can act on.
// Levels: "ok" | "idle" | "warn" | "problem" | "unknown".

import { isNum, isOverdue, hostOf, temp, ago } from "./format.js";

export const DISK_WARN = 80;
export const DISK_PROBLEM = 90;
const MEMORY_WARN = 90;
export const TEMPERATURE_WARN = 90;
export const TEMPERATURE_WARM = 80;

// Hot enough to flag (the hub's default alert is 90 °C), or worth a glance.
export const temperatureLevel = (celsius) =>
  !isNum(celsius) ? "neutral" : celsius >= TEMPERATURE_WARN ? "problem" : celsius >= TEMPERATURE_WARM ? "warn" : "ok";

// systemd units: "inactive/dead" is a finished oneshot or a deliberately
// disabled unit, which is normal; "failed" or a missing unit needs a look.
export function serviceLevel(service) {
  if (service.stale) return "unknown";
  // Readiness rows report whether a tool is installed, not a running process.
  if (service.subState === "readiness") return service.state === "installed" ? "ok" : "idle";
  const state = service.state || "unavailable";
  if (state === "active" || state === "activating" || state === "reloading") return "ok";
  if (state === "inactive") return "idle";
  if (state === "failed" || state === "not-found") return "problem";
  return "unknown";
}

export const SERVICE_TEXT = { ok: "Running", idle: "Not running", problem: "Failed", unknown: "Unknown", warn: "Check" };

export function serviceText(service) {
  if (service.subState === "readiness") return service.state === "installed" ? "Installed" : "Not installed";
  return SERVICE_TEXT[serviceLevel(service)];
}

// The node's file systems ({mount, fsType, usedBytes, totalBytes, percent}), the main disk first.
// A node from an older hub has only its main disk, in the metrics.
export function nodeDisks(node) {
  const m = node.metrics || {};
  const listed = (Array.isArray(node.disks) ? node.disks : []).filter((d) => d && d.mount && isNum(d.percent));
  if (listed.length) return listed;
  return isNum(m.diskPercent) ? [{ mount: m.diskMount || "", usedBytes: m.diskUsedBytes, totalBytes: m.diskTotalBytes, percent: m.diskPercent }] : [];
}

// File systems other than the main disk that are at least this full, fullest first.
export const fullDisks = (node, from = DISK_WARN) =>
  nodeDisks(node).slice(1).filter((d) => d.percent >= from).sort((a, b) => b.percent - a.percent);

// Issues on a node that is reachable (resource pressure and services).
export function nodeIssues(node) {
  const issues = [];
  const m = node.metrics || {};
  const disks = nodeDisks(node);
  for (const d of [...disks].sort((a, b) => b.percent - a.percent)) {
    if (d.percent < DISK_WARN || d.readOnly) continue; // a sealed, read-only "/" cannot fill up
    issues.push({
      level: d.percent >= DISK_PROBLEM ? "problem" : "warn",
      // Name the mount only when the node has more than one.
      text: disks.length > 1 && d.mount ? `Disk ${d.mount} ${Math.round(d.percent)}% full` : `Disk ${Math.round(d.percent)}% full`,
      metric: "disk",
    });
  }
  if (isNum(m.temperatureC) && m.temperatureC >= TEMPERATURE_WARN) {
    issues.push({ level: "warn", text: `CPU at ${temp(m.temperatureC)}`, metric: "temperature" });
  }
  if (isNum(m.gpuTemperatureC) && m.gpuTemperatureC >= TEMPERATURE_WARN) {
    issues.push({ level: "warn", text: `GPU at ${temp(m.gpuTemperatureC)}` });
  }
  issues.push(...storageIssues(node));
  if ((isNum(m.throttleEvents) && m.throttleEvents > 0) || (isNum(m.cpuSpeedLimitPercent) && m.cpuSpeedLimitPercent < 100) || m.throttledNow === true) {
    // The throttle counter's chart where there is one, else the clock or temperature.
    const metric = isNum(m.throttleCount) || isNum(m.throttleEvents) ? "throttle" : isNum(m.cpuFreqPercent) ? "clock" : isNum(m.temperatureC) ? "temperature" : undefined;
    issues.push({ level: "warn", text: "Thermal throttling", metric });
  }
  // Raspberry Pi: the firmware's own power warning. Since-boot means it happened earlier and may again.
  if (m.undervoltageNow === true) issues.push({ level: "problem", text: "Under-voltage: check the power supply" });
  else if (m.undervoltageSinceBoot === true) issues.push({ level: "warn", text: "Under-voltage happened since boot" });
  if (isNum(m.memoryPercent) && m.memoryPercent >= MEMORY_WARN) {
    issues.push({ level: "warn", text: `Memory ${Math.round(m.memoryPercent)}% used`, metric: "memory" });
  }
  for (const service of node.services || []) {
    if (serviceLevel(service) === "problem") {
      issues.push({ level: "problem", text: `${service.name} ${service.state === "not-found" ? "is missing" : "failed"}`, service: service.name });
    }
  }
  if ((node.services || []).length && node.servicesStale) {
    issues.push({ level: "warn", text: "Service list is out of date" });
  }
  return issues;
}

// Storage health from the node's storage reader: ZFS pools and RAID arrays, and drives' SMART checks.
export const POOL_TEXT = { ok: "Healthy", degraded: "Degraded", failed: "Failed", unknown: "Unknown" };
export const poolLevel = (pool, stale = false) =>
  stale ? "unknown" : pool.health === "ok" ? "ok" : pool.health === "degraded" || pool.health === "failed" ? "problem" : "unknown";
export const smartLevel = (drive, stale = false) =>
  stale || !drive.smart ? "neutral" : drive.smart === "passed" ? "ok" : drive.smart === "failed" ? "problem" : "unknown";

function storageIssues(node) {
  const storage = node.storage;
  if (!storage || storage.stale) return [];
  return [
    ...(storage.pools || []).filter((p) => poolLevel(p) === "problem").map((p) => ({ level: "problem", text: `${p.kind === "md" ? "RAID" : "Pool"} ${p.name} ${p.health}` })),
    ...(storage.drives || []).filter((d) => d.smart === "failed").map((d) => ({ level: "problem", text: `Drive ${d.device} failed its SMART check` })),
  ];
}

export function nodeLevel(node) {
  // The hub marks a node that may sleep (offline_alert in the registry) and is not reporting as asleep: grey, not red.
  if (node.asleep) return "idle";
  if (node.status === "offline") return "problem";
  if (node.status === "stale") return "warn";
  if (node.status !== "online") return "unknown";
  const issues = nodeIssues(node);
  if (issues.some((i) => i.level === "problem")) return "problem";
  return issues.length ? "warn" : "ok";
}

export const NODE_TEXT = { ok: "Healthy", warn: "Needs a look", problem: "Problem", unknown: "Waiting", idle: "Asleep" };

export const asleepText = (node) => `Asleep, last seen ${node.lastSuccess ? ago(node.lastSuccess) : "before the hub started"}`;

// What a mute covers, in words: "alerts on nas", "alerts matching check:*", or both.
export const muteScope = (mute) =>
  "alerts" + (mute.node ? ` on ${mute.node}` : "") + (mute.match ? ` matching ${mute.match}` : "");

// An SSH node whose forced command found no reader or no python3: an appliance lost it at reboot (or its Python
// plugin is not back yet), or someone removed it.
export const READER_MISSING = "its reader is missing (rebooted?) - run ssh-add again";

// Everything that needs the user's attention, most severe first.
export function attentionItems(data) {
  const items = [];
  for (const node of data.nodes || []) {
    const name = node.name || node.id;
    if (node.asleep) continue; // shown grey on its card, not as something to fix
    if (node.status === "offline") {
      const text = node.error === "host_key_changed" ? `${name}: SSH host key changed; LabMon will not connect until you check it`
        : node.error === "password_refused" ? `${name}: its collector refused LabMon's password`
        : node.error === "reader_missing" ? `${name}: ${READER_MISSING}` : `${name} is unreachable`;
      items.push({ level: "problem", node: node.id, text, since: node.lastSuccess });
    } else if (node.status === "stale") {
      const text = node.error === "reader_missing" ? `${name}: ${READER_MISSING}` : `${name} stopped reporting`;
      items.push({ level: "warn", node: node.id, text, since: node.lastSuccess });
    } else {
      for (const issue of nodeIssues(node)) items.push({ ...issue, node: node.id, text: `${name}: ${issue.text}` });
    }
  }
  for (const [url, result] of Object.entries(data.checks || {})) {
    if (result.status === "down") items.push({ level: "problem", check: url, text: `Health check failed: ${hostOf(url)}`, detail: result.error || "" });
    if (result.status === "blocked") items.push({ level: "warn", check: url, text: `Health check not allowed: ${hostOf(url)}`, detail: "Add the host to check_hosts or register it" });
    if (result.status === "skipped") items.push({ level: "warn", check: url, text: `Health check not run: ${hostOf(url)}`, detail: result.error || "" });
  }
  const services = new Map();
  for (const node of data.nodes || []) for (const s of node.services || []) services.set(`${node.id}/${s.name}`, { node, s });
  for (const project of data.projects || []) {
    if (project.status === "done") continue;
    for (const ref of project.services || []) {
      const found = services.get(ref);
      if (found && !found.node.asleep && (serviceLevel(found.s) === "problem" || found.node.status === "offline")) {
        items.push({ level: "problem", project: project.id, text: `${project.name} is affected: ${ref.split("/").slice(1).join("/")} on ${found.node.name || found.node.id} is down` });
      }
    }
  }
  for (const project of data.projects || []) {
    if (project.status === "blocked") {
      items.push({ level: "warn", project: project.id, text: `${project.name} is blocked`, detail: project.nextAction || "" });
    }
  }
  for (const task of data.tasks || []) {
    if (isOverdue(task.dueDate, task.status)) {
      items.push({ level: "warn", task: task.id, text: `Overdue: ${task.title}`, detail: "Due " + task.dueDate });
    }
  }
  for (const session of (data.agents || {}).sessions || []) {
    if (session.state !== "needs-you") continue;
    const tool = { claude: "Claude Code", codex: "Codex" }[session.tool] || "An agent";
    const project = (data.projects || []).find((p) => p.id === session.projectId);
    items.push({ level: "warn", agent: session.id, text: `${tool} on ${session.host}${project ? ` (${project.name})` : ""} needs you`, detail: session.detail || "" });
  }
  const rank = { problem: 0, warn: 1 };
  return items.sort((a, b) => rank[a.level] - rank[b.level]);
}

export function serviceCounts(node) {
  const counts = { ok: 0, idle: 0, problem: 0, unknown: 0 };
  for (const service of node.services || []) {
    if (service.subState !== "readiness") counts[serviceLevel(service)] += 1;
  }
  return counts;
}
