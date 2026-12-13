// The panel behind each total on the home page (nodes, CPU, memory, disk, network,
// services, environments): what makes up the number, node by node, from live data.

import { esc, isNum, num, pct, bytes, rate, ago, temp } from "./format.js";
import { dot, meter, sparkline, sparkSummary, empty, envLevel, environmentRow, sortEnvironments, historyAttrs, lifeNote } from "./ui.js";
import { nodeLevel, nodeIssues, NODE_TEXT, serviceLevel, serviceText, serviceCounts, temperatureLevel } from "./health.js";
import { groupByName } from "./processes.js";
import { metricAttrs, METRIC_OF_KEY } from "./metric.js";

export const TOTAL_KINDS = ["nodes", "cpu", "memory", "disk", "network", "services", "environments"];
// The totals whose panel shows each node's last 24 hours, and the history key it charts.
export const TREND_KEY = { cpu: "cpuPercent", memory: "memoryPercent", disk: "diskPercent", network: "networkRxBytesPerSec" };
// The totals whose panel lists the busiest programs across nodes.
export const PROCESS_SORT = { cpu: "cpuPercent", memory: "memoryBytes" };
const TOP_PROGRAMS = 10;

const live = (n) => n.status === "online" || n.status === "stale";
const sum = (values) => values.filter(isNum).reduce((a, b) => a + b, 0);
const m = (n) => n.metrics || {};

const stat = (label, value, sub = "") =>
  `<div class="stat"><span class="stat-label">${esc(label)}</span><strong class="num">${esc(value)}</strong><small>${sub}</small></div>`;

const head = (level, title, sub) =>
  `<header class="detail-head">${dot(level)}<div><h2 id="detail-title">${esc(title)}</h2><p class="detail-sub">${sub}</p></div></header>`;

const section = (title, body, count = null) =>
  `<section class="detail-section"><h3 class="sub-head">${esc(title)}${count != null ? ` <span class="count">${esc(count)}</span>` : ""}</h3>${body}</section>`;

const footer = (href, text) => `<p class="detail-foot"><a class="text-link" href="${href}">${esc(text)} →</a></p>`;

// One node in a per-node list: its name links to the node's page; value, detail, bar and trend on the right.
function nodeRow(node, { value, sub = "", bar = "", trend = "", level = nodeLevel(node) }) {
  return (
    `<li class="bd-row"><a class="bd-node" href="#nodes/${encodeURIComponent(node.id)}">${dot(level)}<span>${esc(node.name || node.id)}<small>${esc(node.role || "")}</small></span></a>` +
    `<div class="bd-value"><div class="bd-top"><strong class="num">${esc(value)}</strong><small>${sub}</small></div>${bar}</div>` +
    (trend ? `<div class="bd-trend">${trend}</div>` : "") +
    `</li>`
  );
}

const unreachableRow = (node) =>
  nodeRow(node, { value: "—", sub: esc(node.lastSuccess ? `no data since ${ago(node.lastSuccess)}` : "no data yet"), level: "problem" });

// A node's last 24 hours; selecting it opens that node's larger chart (metric.js).
const trendOf = (history, node, key, max) => {
  const points = history(node.id);
  if (!points.length) return `<div class="spark-empty">Loading 24 hours…</div>`;
  const summary = sparkSummary(points, key);
  const open = metricAttrs(METRIC_OF_KEY[key], node.id, { range: "24h", label: `${node.name || node.id}: open the larger chart` });
  return `<div class="bd-open"${open}>` + sparkline(points, key, { height: 28, max, node, range: "24h" }) + (summary ? `<p class="bd-summary">24 h · ${esc(summary)}</p>` : "") + `</div>`;
};

// A node named in a summary figure, as a button that opens its chart for that resource.
const nodeButton = (node, kind, text = node.name || node.id) =>
  `<button type="button" class="link-btn-plain" data-metric="${kind}" data-metric-node="${esc(node.id)}" data-metric-range="24h" title="${esc(`${node.name || node.id}: open the chart`)}">${esc(text)}</button>`;

// The busiest programs across the given nodes, grouped by name on each node.
export function topPrograms(nodes, processes, key) {
  const rows = [];
  for (const node of nodes) {
    const data = processes.get(node.id);
    if (!data?.available || !Array.isArray(data.items)) continue;
    for (const group of groupByName(data.items)) rows.push({ ...group, node });
  }
  return rows.filter((r) => isNum(r[key]) && r[key] > 0).sort((a, b) => b[key] - a[key]).slice(0, TOP_PROGRAMS);
}

function programs(nodes, processes, kind) {
  const key = PROCESS_SORT[kind];
  const reachable = nodes.filter(live);
  const loaded = reachable.filter((n) => processes.has(n.id)).length;
  if (!reachable.length) return "";
  if (!loaded) return section("Busiest programs", `<div class="loading" aria-busy="true">Loading process lists…</div>`);
  const rows = topPrograms(reachable, processes, key);
  const body = rows.length
    ? `<ul class="svc-rows">` +
      rows
        .map((r) => {
          const value = kind === "cpu" ? pct(r.cpuPercent, 1) : bytes(r.memoryBytes);
          const other = kind === "cpu" ? bytes(r.memoryBytes) + " memory" : pct(r.cpuPercent, 1) + " CPU";
          return (
            `<li class="svc-row"><span class="svc-name">${esc(r.name)}<small>${r.count > 1 ? `${r.count} processes · ` : ""}${esc(other)}</small></span>` +
            `<a class="chip" href="#nodes/${encodeURIComponent(r.node.id)}">${esc(r.node.name || r.node.id)}</a><span class="svc-state num">${esc(value)}</span></li>`
          );
        })
        .join("") +
      `</ul>`
    : `<p class="muted-note">No process lists reported yet.</p>`;
  const missing = reachable.length - reachable.filter((n) => processes.get(n.id)?.available).length;
  const note = (kind === "cpu" ? "CPU is per core: 100% is one core busy. " : "") +
    (missing ? `${missing} node${missing === 1 ? "" : "s"} did not send a process list. ` : "") + "Program names only, never arguments.";
  return section(kind === "cpu" ? "Busiest programs by CPU" : "Busiest programs by memory", body + `<p class="muted-note">${esc(note)}</p>`);
}

function busiest(nodes, pick) {
  const ranked = nodes.filter((n) => live(n) && isNum(pick(n))).sort((a, b) => pick(b) - pick(a));
  return ranked[0] || null;
}

function nodesPanel(nodes) {
  const order = { problem: 0, unknown: 1, warn: 2, ok: 3, idle: 4 };
  const online = nodes.filter((n) => n.status === "online").length;
  const stale = nodes.filter((n) => n.status === "stale").length;
  const ssh = nodes.filter((n) => n.transport === "ssh").length;
  const rows = [...nodes]
    .sort((a, b) => (order[nodeLevel(a)] ?? 9) - (order[nodeLevel(b)] ?? 9) || (a.name || a.id).localeCompare(b.name || b.id))
    .map((n) => {
      const level = nodeLevel(n);
      const issues = nodeIssues(n).map((i) => i.text).slice(0, 2).join(" · ");
      const seen = n.status === "online" ? `data ${ago(n.lastSuccess)}` : n.lastSuccess ? `no data since ${ago(n.lastSuccess)}` : "no data yet";
      const sub = [seen, isNum(n.latencyMs) && n.status === "online" ? `${num(n.latencyMs)} ms` : "", n.transport === "ssh" ? "SSH" : "Tailscale"].filter(Boolean).join(" · ");
      return nodeRow(n, { value: NODE_TEXT[level] || level, sub: esc(sub) + (issues ? `<span class="block text-${level === "problem" ? "problem" : "warn"}">${esc(issues)}</span>` : ""), level });
    })
    .join("");
  return (
    head(online === nodes.length ? "ok" : "problem", "Nodes online", `${online} of ${nodes.length} reporting`) +
    `<div class="stats detail-stats">` +
    stat("Online", `${online} / ${nodes.length}`, online === nodes.length ? "all reachable" : `<span class="text-problem">${nodes.length - online} not reporting</span>`) +
    stat("Stale", String(stale), "reachable, but data is late") +
    stat("Tailscale nodes", String(nodes.length - ssh), "read through Glances") +
    stat("SSH nodes", String(ssh), "read over SSH") +
    `</div>` +
    section("Every node", `<ul class="bd-rows">${rows}</ul>`, nodes.length) +
    footer("#nodes", "Open the Nodes page")
  );
}

function cpuPanel(nodes, extra) {
  const reachable = nodes.filter(live);
  const cores = sum(reachable.map((n) => m(n).cpuCores));
  const busy = sum(reachable.map((n) => (isNum(m(n).cpuPercent) && isNum(m(n).cpuCores) ? (m(n).cpuPercent * m(n).cpuCores) / 100 : null)));
  const total = cores ? (busy / cores) * 100 : null;
  const top = busiest(nodes, (n) => m(n).cpuPercent);
  const hot = busiest(nodes, (n) => m(n).temperatureC);
  const rows = [...reachable]
    .sort((a, b) => (m(b).cpuPercent ?? -1) - (m(a).cpuPercent ?? -1))
    .map((n) => {
      const x = m(n);
      const sub = [isNum(x.cpuCores) ? `${x.cpuCores} cores` : "", isNum(x.load1) ? `load ${num(x.load1, 2)}` : "",
        isNum(x.temperatureC) ? `<span class="temp-${temperatureLevel(x.temperatureC)}">${esc(temp(x.temperatureC))}</span>` : ""].filter(Boolean).join(" · ");
      return nodeRow(n, { value: pct(x.cpuPercent, 1), sub, bar: meter(x.cpuPercent), trend: trendOf(extra.history, n, "cpuPercent", 100) });
    })
    .join("");
  return (
    head(isNum(total) && total >= 90 ? "problem" : isNum(total) && total >= 80 ? "warn" : "ok", "CPU", `${pct(total, 1)} of ${num(cores)} cores across ${reachable.length} nodes`) +
    `<div class="stats detail-stats">` +
    stat("In use", pct(total, 1), `${num(busy, 1)} of ${num(cores)} cores busy`) +
    stat("Busiest node", top ? pct(m(top).cpuPercent, 1) : "—", top ? nodeButton(top, "cpu") : "") +
    stat("Hottest node", hot ? temp(m(hot).temperatureC) : "—", hot ? nodeButton(hot, "temperature") : "no temperature reported") +
    (() => { const l = busiest(nodes, (n) => m(n).load1); return stat("Highest load", l ? num(m(l).load1, 2) : "—", l ? `1-minute average on ${nodeButton(l, "cpu")}` : "1-minute load average"); })() +
    `</div>` +
    section("By node, last 24 hours", `<ul class="bd-rows">${rows}${nodes.filter((n) => !live(n)).map(unreachableRow).join("")}</ul>`) +
    programs(nodes, extra.processes, "cpu") +
    footer("#nodes", "Open the Nodes page")
  );
}

function usagePanel(nodes, extra, kind) {
  const memory = kind === "memory";
  const [usedKey, totalKey, pctKey] = memory ? ["memoryUsedBytes", "memoryTotalBytes", "memoryPercent"] : ["diskUsedBytes", "diskTotalBytes", "diskPercent"];
  const reachable = nodes.filter(live);
  const used = sum(reachable.map((n) => m(n)[usedKey]));
  const total = sum(reachable.map((n) => m(n)[totalKey]));
  const share = total ? (used / total) * 100 : null;
  const fullest = busiest(nodes, (n) => m(n)[pctKey]);
  const free = busiest(nodes, (n) => (isNum(m(n)[totalKey]) && isNum(m(n)[usedKey]) ? m(n)[totalKey] - m(n)[usedKey] : null));
  const rows = [...reachable]
    .sort((a, b) => (m(b)[pctKey] ?? -1) - (m(a)[pctKey] ?? -1))
    .map((n) => {
      const x = m(n);
      const sub = `${esc(bytes(x[usedKey]))} of ${esc(bytes(x[totalKey]))}` + (!memory && x.diskMount ? ` · ${esc(x.diskMount)}` : "");
      return nodeRow(n, { value: pct(x[pctKey], 0), sub, bar: meter(x[pctKey]), trend: trendOf(extra.history, n, pctKey, 100) });
    })
    .join("");
  const level = isNum(share) && share >= 90 ? "problem" : isNum(share) && share >= 80 ? "warn" : "ok";
  return (
    head(level, memory ? "Memory" : "Disk", `${pct(share, 0)} used: ${esc(bytes(used))} of ${esc(bytes(total))}`) +
    `<div class="stats detail-stats">` +
    stat("Used", pct(share, 0), `${esc(bytes(used))} of ${esc(bytes(total))}`) +
    stat("Free", bytes(total - used), "across all nodes") +
    stat(memory ? "Fullest node" : "Fullest disk", fullest ? pct(m(fullest)[pctKey], 0) : "—", fullest ? nodeButton(fullest, kind) : "") +
    stat("Most room", free ? bytes(m(free)[totalKey] - m(free)[usedKey]) : "—", free ? `free on ${nodeButton(free, kind)}` : "") +
    `</div>` +
    section("By node, last 24 hours", `<ul class="bd-rows">${rows}${nodes.filter((n) => !live(n)).map(unreachableRow).join("")}</ul>`) +
    (memory ? programs(nodes, extra.processes, "memory") : `<p class="muted-note">Each node's main data volume. A node's page shows its mount point and trend over longer ranges.</p>`) +
    footer("#nodes", "Open the Nodes page")
  );
}

function networkPanel(nodes, extra) {
  const reachable = nodes.filter(live);
  const rx = sum(reachable.map((n) => m(n).networkRxBytesPerSec));
  const tx = sum(reachable.map((n) => m(n).networkTxBytesPerSec));
  const traffic = (n) => (m(n).networkRxBytesPerSec || 0) + (m(n).networkTxBytesPerSec || 0);
  const peak = Math.max(...reachable.map(traffic), 1);
  const top = busiest(nodes, traffic);
  const rows = [...reachable]
    .sort((a, b) => traffic(b) - traffic(a))
    .map((n) => {
      const x = m(n);
      const sub = `in · ${esc(rate(x.networkTxBytesPerSec))} out` + (x.networkInterface ? ` · ${esc(x.networkInterface)}` : "");
      return nodeRow(n, { value: rate(x.networkRxBytesPerSec), sub, bar: meter((traffic(n) / peak) * 100, { warn: 101, danger: 101 }), trend: trendOf(extra.history, n, "networkRxBytesPerSec") });
    })
    .join("");
  return (
    head("ok", "Network", `${esc(rate(rx))} in · ${esc(rate(tx))} out across ${reachable.length} nodes`) +
    `<div class="stats detail-stats">` +
    stat("In", rate(rx), "all nodes together") +
    stat("Out", rate(tx), "all nodes together") +
    stat("Busiest node", top ? rate(traffic(top)) : "—", top ? `${nodeButton(top, "network")}, in and out` : "") +
    stat("Reporting", `${reachable.length} / ${nodes.length}`, "nodes with network data") +
    `</div>` +
    section("By node, last 24 hours in", `<ul class="bd-rows">${rows}${nodes.filter((n) => !live(n)).map(unreachableRow).join("")}</ul>`) +
    `<p class="muted-note">Bars compare each node with the busiest one, in and out together.</p>` +
    footer("#nodes", "Open the Nodes page")
  );
}

const LEVEL_RANK = { problem: 0, unknown: 1, warn: 2, idle: 3, ok: 4 };

function serviceItem(s, node) {
  const level = serviceLevel(s);
  const life = lifeNote(s, level === "ok");
  return (
    `<li class="svc-row level-${level}"${historyAttrs("service", node.id, s.name)}>${dot(level)}` +
    `<span class="svc-name">${esc(s.name)}<small>${esc([node.name || node.id, life.text].filter(Boolean).join(" · "))}</small></span>` +
    `<span class="svc-state${level === "problem" ? " text-problem" : ""}">${esc(serviceText(s))}</span></li>`
  );
}

function servicesPanel(nodes) {
  const counts = { ok: 0, idle: 0, problem: 0, unknown: 0 };
  for (const n of nodes) for (const [k, v] of Object.entries(serviceCounts(n))) counts[k] += v;
  const all = nodes.flatMap((n) => (n.services || []).filter((s) => s.subState !== "readiness").map((s) => ({ s, n })));
  const attention = all.filter(({ s }) => serviceLevel(s) !== "ok").sort((a, b) => LEVEL_RANK[serviceLevel(a.s)] - LEVEL_RANK[serviceLevel(b.s)] || a.s.name.localeCompare(b.s.name));
  const byNode = nodes
    .filter((n) => (n.services || []).length)
    .map((n) => {
      const c = serviceCounts(n);
      const rows = [...n.services].filter((s) => serviceLevel(s) === "ok").sort((a, b) => a.name.localeCompare(b.name)).map((s) => serviceItem(s, n)).join("");
      return rows ? `<h4 class="bd-group"><a href="#nodes/${encodeURIComponent(n.id)}">${esc(n.name || n.id)}</a> <span class="count">${c.ok}</span></h4><ul class="svc-rows">${rows}</ul>` : "";
    })
    .join("");
  const level = counts.problem ? "problem" : counts.idle || counts.unknown ? "warn" : "ok";
  const silent = nodes.filter((n) => !(n.services || []).length);
  return (
    head(level, "Services", `${counts.ok} running · ${counts.problem} failed · ${counts.idle} not running`) +
    `<div class="stats detail-stats">` +
    stat("Running", String(counts.ok)) +
    stat("Failed", String(counts.problem), counts.problem ? `<span class="text-problem">needs a look</span>` : "none") +
    stat("Not running", String(counts.idle), "stopped or finished") +
    stat("Unknown", String(counts.unknown), "state not reported") +
    `</div>` +
    (attention.length ? section("Not running", `<ul class="svc-rows">${attention.map(({ s, n }) => serviceItem(s, n)).join("")}</ul>`, attention.length) : "") +
    (byNode ? section("Running, by node", byNode, counts.ok) : !attention.length ? empty("No services reported", "List them in services.json on each node.") : "") +
    (silent.length ? `<p class="muted-note">${esc(silent.map((n) => n.name || n.id).join(", "))} report${silent.length === 1 ? "s" : ""} no services.</p>` : "") +
    `<p class="muted-note">Select a service for its history.</p>` +
    footer("#services", "Open the Services page")
  );
}

function environmentsPanel(nodes) {
  const all = nodes.flatMap((n) => n.environments || []);
  const running = all.filter((e) => envLevel(e) === "ok").length;
  const unknown = all.filter((e) => envLevel(e) === "unknown").length;
  const kinds = [...new Set(all.map((e) => e.kind).filter(Boolean))];
  const groups = nodes
    .filter((n) => (n.environments || []).length)
    .map((n) => {
      const list = sortEnvironments(n.environments);
      const up = list.filter((e) => envLevel(e) === "ok").length;
      return `<h4 class="bd-group"><a href="#nodes/${encodeURIComponent(n.id)}">${esc(n.name || n.id)}</a> <span class="count">${up} / ${list.length}</span></h4>` +
        `<ul class="svc-rows">${list.map((e) => environmentRow(e, "", n.id)).join("")}</ul>`;
    })
    .join("");
  return (
    head(unknown ? "warn" : "ok", "Containers and VMs", `${running} of ${all.length} running`) +
    `<div class="stats detail-stats">` +
    stat("Running", `${running} / ${all.length}`) +
    stat("Stopped", String(all.length - running - unknown)) +
    stat("Unknown", String(unknown), "not reported lately") +
    stat("Kinds", String(kinds.length), esc(kinds.join(", "))) +
    `</div>` +
    (groups ? section("By node", groups, all.length) : empty("No containers or VMs", "Nodes report Incus, Podman and Docker guests when services.json lists them.")) +
    `<p class="muted-note">Select one for its history.</p>` +
    footer("#services", "Open the Services page")
  );
}

/** The panel for one total. extra: { processes: Map(node id -> process data), history: (node id) -> points }. */
export function renderBreakdown(kind, nodes, extra = {}) {
  const context = { processes: extra.processes || new Map(), history: extra.history || (() => []) };
  if (!nodes.length) return empty("No nodes yet", "Enroll a node and its numbers appear here.");
  switch (kind) {
    case "nodes": return nodesPanel(nodes);
    case "cpu": return cpuPanel(nodes, context);
    case "memory": return usagePanel(nodes, context, "memory");
    case "disk": return usagePanel(nodes, context, "disk");
    case "network": return networkPanel(nodes, context);
    case "services": return servicesPanel(nodes);
    case "environments": return environmentsPanel(nodes);
    default: return empty("Unknown total", String(kind));
  }
}

