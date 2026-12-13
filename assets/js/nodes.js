// Nodes: pick a machine, see how it's doing and what runs on it.

import { esc, pct, bytes, rate, ago, uptime, num, isNum, dateTime, temp } from "./format.js";
import { nodeLevel, NODE_TEXT, serviceLevel, serviceText, nodeIssues, serviceCounts, temperatureLevel, nodeDisks, fullDisks, poolLevel, smartLevel, POOL_TEXT, asleepText } from "./health.js";
import { prefs, NODE_COLUMNS } from "./prefs.js";
import { renderProcesses } from "./processes.js";
import { metricAttrs } from "./metric.js";
import { nodeFilters, filterNodes, nodeFilterBar, isFiltering } from "./nodefilter.js";
import { dot, pill, meter, sparkline, isHourlyRange, empty, sectionHead, linkButtons, projectPill, NO_NODES_HINT, environmentRow, sortEnvironments, envLevel, lifeNote, historyAttrs } from "./ui.js";

export const RANGES = [["1h", "1 hour"], ["6h", "6 hours"], ["24h", "24 hours"], ["7d", "7 days"], ["30d", "30 days"], ["90d", "90 days"]];
const SERVICE_ORDER = { problem: 0, unknown: 1, ok: 2, idle: 3 };

function rail(nodes, selected) {
  const online = nodes.filter((n) => n.status === "online").length;
  return (
    `<nav class="node-rail" aria-label="Nodes">` +
    `<a class="rail-item${selected ? "" : " is-active"}" href="#nodes"${selected ? "" : ' aria-current="page"'}>` +
    `<span class="rail-all" aria-hidden="true">▦</span><span><strong>All nodes</strong><small>${online} of ${nodes.length} online</small></span></a>` +
    nodes
      .map((n) => {
        const level = nodeLevel(n);
        const m = n.metrics || {};
        const sub = n.status === "online" ? `CPU ${pct(m.cpuPercent)} · Mem ${pct(m.memoryPercent)}` : n.asleep ? asleepText(n) : NODE_TEXT[level];
        return (
          `<a class="rail-item${n.id === selected ? " is-active" : ""}" href="#nodes/${encodeURIComponent(n.id)}"` +
          `${n.id === selected ? ' aria-current="page"' : ""}>${dot(level)}<span><strong>${esc(n.name || n.id)}</strong><small>${esc(sub)}</small></span></a>`
        );
      })
      .join("") +
    `</nav>`
  );
}

function metaLine(node) {
  const m = node.metrics || {};
  const parts = [`Updated ${ago(node.lastSuccess || node.checkedAt)}`];
  if (isNum(m.uptimeSeconds)) parts.push(`up ${uptime(m.uptimeSeconds)}`);
  if (isNum(m.cpuCores)) parts.push(`${m.cpuCores} cores`);
  if (isNum(m.load1)) parts.push(`load ${num(m.load1, 2)}`);
  if (isNum(m.temperatureC)) parts.push(temp(m.temperatureC));
  if (isNum(m.powerWatts)) parts.push(`${num(m.powerWatts, 1)} W (components)`);
  return parts.map(esc).join(" · ");
}

// The disk tile charts the main disk; it names the fullest other file system when one fills up, else how many more there are.
function otherDisks(node) {
  const full = fullDisks(node)[0];
  if (full) return ` · ${full.mount} ${pct(full.percent)}`;
  const more = nodeDisks(node).length - 1;
  return more > 0 ? ` · ${more} more` : "";
}

// A resource tile; with open (kind and node id) it expands into the resource panel (metric.js).
function tile(title, value, sub, chart, open = null) {
  const attrs = open ? metricAttrs(open[0], open[1], { label: `${title}: open the larger chart` }) : "";
  return `<div class="tile${open ? " tile-open" : ""}"${attrs}><div class="tile-head"><span>${esc(title)}</span><strong class="num">${esc(value)}</strong></div><small>${esc(sub)}</small>${chart}</div>`;
}

function metrics(node, points, range) {
  const m = node.metrics || {};
  const chart = { node, hourly: isHourlyRange(range), range }; // for the hover readout, and to span the whole range
  const toggle =
    `<div class="segmented" role="group" aria-label="History range">` +
    RANGES.map(([id, text]) => `<button type="button" data-range="${id}" aria-pressed="${id === range}">${text}</button>`).join("") +
    `</div>`;
  return (
    `<section class="panel">${sectionHead("Resources", { action: toggle })}<div class="tiles">` +
    tile("CPU", pct(m.cpuPercent, 1), isNum(m.load1) ? `Load ${num(m.load1, 2)}` : "", sparkline(points, "cpuPercent", { max: 100, ...chart }), ["cpu", node.id]) +
    tile("Memory", pct(m.memoryPercent, 1), `${bytes(m.memoryUsedBytes)} of ${bytes(m.memoryTotalBytes)}`, sparkline(points, "memoryPercent", { max: 100, ...chart }), ["memory", node.id]) +
    tile("Disk", pct(m.diskPercent, 1), `${bytes(m.diskUsedBytes)} of ${bytes(m.diskTotalBytes)}${m.diskMount ? " on " + m.diskMount : ""}${otherDisks(node)}`, sparkline(points, "diskPercent", { max: 100, ...chart }), ["disk", node.id]) +
    tile("Network in", rate(m.networkRxBytesPerSec), `Out ${rate(m.networkTxBytesPerSec)}`, sparkline(points, "networkRxBytesPerSec", chart), ["network", node.id]) +
    thermalTiles(m, points, chart) +
    gpuTile(node, points, chart) +
    `</div></section>`
  );
}

// Temperature, CPU clock and throttling; tiles appear only when the node reports them.
function thermalTiles(m, points, chart = {}) {
  let html = "";
  if (isNum(m.temperatureC)) {
    html += tile("Temperature", temp(m.temperatureC), m.temperatureLabel || "CPU", sparkline(points, "temperatureC", { max: 110, ...chart }), chart.node && ["temperature", chart.node.id]);
  }
  const clock = isNum(m.cpuFreqMhz) && isNum(m.cpuMaxFreqMhz) ? `${num(m.cpuFreqMhz / 1000, 1)} of ${num(m.cpuMaxFreqMhz / 1000, 1)} GHz` : "";
  const total = points.reduce((sum, p) => sum + (isNum(p.throttleEvents) ? p.throttleEvents : 0), 0);
  if (isNum(m.throttleCount) || isNum(m.throttleEvents)) {
    const sub = [clock && `clock ${clock}`, `${num(m.throttleCount ?? 0)} since boot`].filter(Boolean).join(" · ");
    html += tile("Throttling", total ? `${num(total)} in range` : "None in range", sub, sparkline(points, "throttleEvents", chart), chart.node && ["throttle", chart.node.id]);
  } else if (isNum(m.cpuSpeedLimitPercent)) {
    html += tile("CPU speed limit", pct(m.cpuSpeedLimitPercent), m.cpuSpeedLimitPercent < 100 ? "limited by heat" : "not limited", "");
  } else if (clock) {
    html += tile("CPU clock", pct(m.cpuFreqPercent), `${clock} (no throttle counter on this CPU)`, sparkline(points, "cpuFreqPercent", { max: 100, ...chart }), chart.node && ["clock", chart.node.id]);
  }
  return html;
}

// GPUs: the busiest one's load over time; the GPUs panel lists each one.
function gpuTile(node, points, chart) {
  const gpus = node.gpus || [];
  if (!gpus.length) return "";
  const m = node.metrics || {};
  const sub = [gpus.length === 1 ? gpus[0].name : `${gpus.length} GPUs, busiest`, isNum(m.gpuTemperatureC) ? temp(m.gpuTemperatureC) : ""].filter(Boolean).join(" · ");
  return tile("GPU", pct(m.gpuPercent, 1), sub, sparkline(points, "gpuPercent", { max: 100, ...chart }));
}

function gpuPanel(node) {
  const gpus = node.gpus || [];
  if (!gpus.length) return "";
  const memory = (g) => (isNum(g.memoryUsedBytes) ? (isNum(g.memoryTotalBytes) ? `${bytes(g.memoryUsedBytes)} of ${bytes(g.memoryTotalBytes)}` : `${bytes(g.memoryUsedBytes)} memory`) : "");
  const rows = gpus
    .map((g) => {
      const level = isNum(g.temperatureC) ? temperatureLevel(g.temperatureC) : "neutral";
      const facts = [isNum(g.temperatureC) ? temp(g.temperatureC) : "", memory(g), isNum(g.powerWatts) ? `${num(g.powerWatts, 0)} W` : ""].filter(Boolean).join(" · ");
      return `<li class="svc-row level-${level}">${dot(level)}<span class="svc-name">${esc(g.name)}<small>${esc(facts)}</small></span><span class="svc-state">${esc(isNum(g.percent) ? pct(g.percent) + " busy" : "")}</span></li>`;
    })
    .join("");
  return `<section class="panel">${sectionHead("GPUs", { count: gpus.length })}<ul class="svc-rows">${rows}</ul></section>`;
}

// Pool and RAID health, drive temperatures and SMART, from the node's storage reader.
function storagePanel(node) {
  const s = node.storage;
  if (!s || (!(s.pools || []).length && !(s.drives || []).length)) return "";
  const pools = (s.pools || []).map((p) => {
    const level = poolLevel(p, s.stale);
    return `<li class="svc-row level-${level}">${dot(level)}<span class="svc-name">${esc(p.name)}<small>${esc([p.kind === "md" ? "RAID array" : "ZFS pool", p.detail].filter(Boolean).join(" · "))}</small></span><span class="svc-state${level === "problem" ? " text-problem" : ""}">${esc(s.stale ? "Unknown" : POOL_TEXT[p.health] || "Unknown")}</span></li>`;
  });
  const drives = (s.drives || []).map((d) => {
    const level = smartLevel(d, s.stale);
    const state = [d.smart ? `SMART ${s.stale ? "unknown" : d.smart}` : "", isNum(d.temperatureC) ? temp(d.temperatureC) : ""].filter(Boolean).join(" · ");
    return `<li class="svc-row level-${level}">${dot(level)}<span class="svc-name">${esc(d.device)}${d.model ? `<small>${esc(d.model)}</small>` : ""}</span><span class="svc-state${level === "problem" ? " text-problem" : ""}">${esc(state)}</span></li>`;
  });
  const sub = s.stale ? "out of date" : s.checkedAt ? "checked " + ago(s.checkedAt) : "";
  return `<section class="panel">${sectionHead("Storage health", { sub })}<ul class="svc-rows">${pools.join("")}${drives.join("")}</ul></section>`;
}

// Who is logged in, recent logins and failed logins: shown only when the node opts in.
function sessionsPanel(node) {
  const sessions = node.sessions;
  const logins = node.logins;
  const failed = node.failedLogins24h;
  if (!sessions && !logins && !isNum(failed)) return "";
  const row = (who, from, when, extra = "") =>
    `<li class="svc-row level-ok">${dot("ok")}<span class="svc-name">${esc(who)}<small>${esc(from)}</small></span><span class="svc-state">${esc(when)}${extra ? `<small>${esc(extra)}</small>` : ""}</span></li>`;
  const now = sessions
    ? sessions.length
      ? `<ul class="svc-rows">${sessions.map((s) => row(s.user, s.from, `since ${s.since}`, s.terminal)).join("")}</ul>`
      : `<p class="muted-note">Nobody is logged in.</p>`
    : "";
  const recent = logins && logins.length ? `<h3 class="sub-head">Recent logins</h3><ul class="svc-rows">${logins.map((l) => row(l.user, l.from, l.when)).join("")}</ul>` : "";
  const failedLine = isNum(failed) ? `<p class="${failed ? "text-warn" : "muted-note"}">${esc(num(failed))} failed SSH login${failed === 1 ? "" : "s"} in the last 24 hours</p>` : "";
  return `<section class="panel">${sectionHead("Logins", { count: sessions ? sessions.length : null })}${now}${recent}${failedLine}</section>`;
}

// Two columns only when both have something; otherwise the one panel takes the full width.
const sideBySide = (main, side) => (side ? `<div class="split">${main}<div>${side}</div></div>` : main);

function services(node) {
  const list = [...(node.services || [])].sort(
    (a, b) => SERVICE_ORDER[serviceLevel(a)] - SERVICE_ORDER[serviceLevel(b)] || a.name.localeCompare(b.name),
  );
  if (!list.length) {
    return `<section class="panel">${sectionHead("Services")}${empty("No service list for this node", "List services in ~/.config/labmon-agent/services.json on the node to see them here.")}</section>`;
  }
  const c = serviceCounts(node);
  const summary = [c.ok && `${c.ok} running`, c.problem && `${c.problem} failed`, c.idle && `${c.idle} not running`, c.unknown && `${c.unknown} unknown`]
    .filter(Boolean)
    .join(" · ");
  const rows = list
    .map((s) => {
      const level = serviceLevel(s);
      const detail = s.subState && s.subState !== "running" && s.subState !== "readiness" ? s.subState : "";
      const life = lifeNote(s, level === "ok");
      return (
        `<li class="svc"${historyAttrs("service", node.id, s.name)}>${dot(level)}<span class="svc-name">${esc(s.name)}${life.text ? `<small>${esc(life.text)}</small>` : ""}</span>` +
        `<span class="svc-state${level === "problem" ? " text-problem" : ""}">${esc(level === "ok" && detail ? detail : serviceText(s))}</span></li>`
      );
    })
    .join("");
  return `<section class="panel">${sectionHead("Services", { sub: summary + (node.servicesCheckedAt ? " · checked " + ago(node.servicesCheckedAt) : "") })}<ul class="svc-grid">${rows}</ul></section>`;
}

// Shown when the node says its environments settings in services.json are invalid.
export const ENVIRONMENTS_CONFIG_NOTE =
  "The environments block in this node's services.json is invalid, so its containers and VMs are not read. Run read_environments.py on the node to see why.";

function environments(node) {
  const list = node.environments || [];
  const note = node.environmentsError === "config" ? `<p class="text-warn">${esc(ENVIRONMENTS_CONFIG_NOTE)}</p>` : "";
  if (!list.length && !note) return "";
  const cap = node.capacity;
  const sub = [
    `${list.filter((e) => envLevel(e) === "ok").length} of ${list.length} running`,
    cap && isNum(cap.limit) ? `limit ${cap.limit} at a time` : "",
    node.environmentsCheckedAt ? "checked " + ago(node.environmentsCheckedAt) : "",
  ].filter(Boolean).join(" · ");
  const rows = list.length ? `<ul class="svc-rows">${sortEnvironments(list).map((e) => environmentRow(e, "", node.id)).join("")}</ul>` : "";
  return `<section class="panel">${sectionHead("Environments", { sub })}${note}${rows}</section>`;
}

function projectsHere(node, projects) {
  const here = projects.filter((p) => p.node === node.id);
  if (!here.length) return "";
  const rows = here
    .map(
      (p) =>
        `<li class="proj-line" data-project-open="${esc(p.id)}"><span class="proj-line-head"><a class="strong-link" href="#projects/${encodeURIComponent(p.id)}" data-project-link>${esc(p.name)}</a>${projectPill(p.status)}</span>${linkButtons(p.links, { compact: true })}</li>`,
    )
    .join("");
  return `<section class="panel">${sectionHead("Projects", { count: here.length })}<ul class="svc-list">${rows}</ul></section>`;
}

function diagnostics(node) {
  const m = node.metrics || {};
  const rows = [
    ["Collector", node.source?.url],
    ["Last success", dateTime(node.lastSuccess)],
    ["Last attempt", dateTime(node.checkedAt)],
    ["Response time", isNum(node.latencyMs) ? num(node.latencyMs) + " ms" : "—"],
    ["Sample interval", isNum(node.sampleIntervalSeconds) ? num(node.sampleIntervalSeconds, 0) + " s" : "—"],
    ["Network interface", m.networkInterface],
    ["Error", node.error],
    ["Missing sources", (node.missingSources || []).join(", ")],
  ].filter(([, v]) => v);
  return (
    `<details class="panel diagnostics"><summary>Collector diagnostics</summary><dl>` +
    rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("") +
    `</dl></details>`
  );
}

// ---- all-nodes overview ----------------------------------------------------

const sum = (values) => values.filter(isNum).reduce((a, b) => a + b, 0);

export function clusterTotals(nodes) {
  const live = nodes.filter((n) => n.status === "online" || n.status === "stale");
  const m = (key) => live.map((n) => (n.metrics || {})[key]);
  const cores = sum(m("cpuCores"));
  const weighted = sum(live.map((n) => (isNum(n.metrics?.cpuPercent) && isNum(n.metrics?.cpuCores) ? n.metrics.cpuPercent * n.metrics.cpuCores : null)));
  const services = { ok: 0, idle: 0, problem: 0, unknown: 0 };
  for (const n of nodes) for (const [k, v] of Object.entries(serviceCounts(n))) services[k] += v;
  return {
    online: nodes.filter((n) => n.status === "online").length,
    total: nodes.length,
    cores,
    cpuPercent: cores ? weighted / cores : null,
    memUsed: sum(m("memoryUsedBytes")),
    memTotal: sum(m("memoryTotalBytes")),
    diskUsed: sum(m("diskUsedBytes")),
    diskTotal: sum(m("diskTotalBytes")),
    rx: sum(m("networkRxBytesPerSec")),
    tx: sum(m("networkTxBytesPerSec")),
    services,
    envRunning: nodes.flatMap((n) => n.environments || []).filter((e) => envLevel(e) === "ok").length,
    envTotal: nodes.reduce((sum, n) => sum + (n.environments || []).length, 0),
  };
}

const ratio = (used, total) => (total ? (used / total) * 100 : null);

// Each total opens its breakdown (breakdown.js) in the side panel; nodeIds limits it to a widget's nodes.
function summaryTile(kind, nodeIds, label, value, sub, bar = "") {
  const scope = nodeIds ? ` data-total-nodes="${esc(nodeIds.join(","))}"` : "";
  return `<button type="button" class="stat stat-open" data-total="${kind}"${scope} aria-haspopup="dialog" title="${esc(label)}: show the breakdown">` +
    `<span class="stat-label">${esc(label)}</span><strong class="num">${esc(value)}</strong>${bar}<small>${sub}</small></button>`;
}

export function totalsStrip(t, nodeIds = null) {
  const summaryTileFor = (kind, ...rest) => summaryTile(kind, nodeIds, ...rest);
  const memPct = ratio(t.memUsed, t.memTotal);
  const diskPct = ratio(t.diskUsed, t.diskTotal);
  const s = t.services;
  const serviceSub = [s.problem && `<span class="text-problem">${s.problem} failed</span>`, s.idle && `${s.idle} not running`].filter(Boolean).join(" · ") || "none failed";
  return (
    `<div class="stats">` +
    summaryTileFor("nodes", "Nodes online", `${t.online} / ${t.total}`, t.online === t.total ? "all reachable" : `<span class="text-problem">${t.total - t.online} unreachable</span>`) +
    summaryTileFor("cpu", "CPU", pct(t.cpuPercent, 1), `${num(t.cores)} cores in total`, meter(t.cpuPercent)) +
    summaryTileFor("memory", "Memory", pct(memPct, 0), `${esc(bytes(t.memUsed))} of ${esc(bytes(t.memTotal))}`, meter(memPct)) +
    summaryTileFor("disk", "Disk", pct(diskPct, 0), `${esc(bytes(t.diskUsed))} of ${esc(bytes(t.diskTotal))}`, meter(diskPct)) +
    summaryTileFor("network", "Network", rate(t.rx), `in · ${esc(rate(t.tx))} out`) +
    summaryTileFor("services", "Services", `${s.ok} running`, serviceSub) +
    (t.envTotal ? summaryTileFor("environments", "Environments", `${t.envRunning} / ${t.envTotal}`, "containers and VMs running") : "") +
    `</div>`
  );
}

function usageCell(value, used, total) {
  return `<td class="usage"><div class="usage-top"><span class="num">${pct(value)}</span><small>${isNum(total) ? esc(bytes(used)) + " / " + esc(bytes(total)) : ""}</small></div>${meter(value)}</td>`;
}

const LEVEL_ORDER = { problem: 0, unknown: 1, warn: 2, ok: 3, idle: 4, muted: 5 };

// The node table's columns: a cell for a reachable node and a value to sort by (null sorts last).
const COLUMNS = {
  status: {
    cell: (n, level) => `<td>${pill(level, NODE_TEXT[level])}</td>`,
    sort: (n) => LEVEL_ORDER[nodeLevel(n)] ?? 9,
    always: true,
  },
  cpu: {
    cell: (n, level, m) =>
      `<td class="usage"><div class="usage-top"><span class="num">${pct(m.cpuPercent)}</span><small>${isNum(m.cpuCores) ? m.cpuCores + " cores" : ""}${isNum(m.load1) ? " · load " + num(m.load1, 2) : ""}</small></div>${meter(m.cpuPercent)}</td>`,
    sort: (n) => n.metrics?.cpuPercent,
  },
  memory: { cell: (n, level, m) => usageCell(m.memoryPercent, m.memoryUsedBytes, m.memoryTotalBytes), sort: (n) => n.metrics?.memoryPercent },
  disk: { cell: (n, level, m) => usageCell(m.diskPercent, m.diskUsedBytes, m.diskTotalBytes), sort: (n) => n.metrics?.diskPercent },
  network: {
    cell: (n, level, m) => `<td class="num nowrap">${esc(rate(m.networkRxBytesPerSec))}<small class="block">out ${esc(rate(m.networkTxBytesPerSec))}</small></td>`,
    sort: (n) => n.metrics?.networkRxBytesPerSec,
  },
  temperature: {
    cell: (n, level, m) =>
      isNum(m.temperatureC)
        ? `<td class="num nowrap temp-${temperatureLevel(m.temperatureC)}">${esc(temp(m.temperatureC))}${isNum(m.throttleEvents) && m.throttleEvents > 0 ? '<small class="block text-warn">throttling</small>' : ""}</td>`
        : `<td class="num"><small title="This node reports no temperature">—</small></td>`,
    sort: (n) => n.metrics?.temperatureC,
  },
  services: {
    cell: (n) => {
      const c = serviceCounts(n);
      return `<td class="nowrap">${(n.services || []).length ? `${c.ok}<small> running</small>${c.problem ? ` <span class="text-problem">${c.problem} failed</span>` : ""}` : `<small title="This node has no service list">no list</small>`}</td>`;
    },
    // Failed services first, then the most running.
    sort: (n) => ((n.services || []).length ? serviceCounts(n).problem * 1000 + serviceCounts(n).ok : null),
  },
  uptime: { cell: (n, level, m) => `<td class="num nowrap">${esc(uptime(m.uptimeSeconds))}</td>`, sort: (n) => n.metrics?.uptimeSeconds },
};
const HEADINGS = Object.fromEntries(NODE_COLUMNS);

export function sortNodes(nodes, sort) {
  if (!sort?.key) return nodes;
  const value = sort.key === "name" ? (n) => (n.name || n.id).toLowerCase() : COLUMNS[sort.key]?.sort;
  if (!value) return nodes;
  const sign = sort.dir === "asc" ? 1 : -1;
  return [...nodes].sort((a, b) => {
    const x = value(a);
    const y = value(b);
    const xMissing = x === null || x === undefined;
    const yMissing = y === null || y === undefined;
    if (xMissing || yMissing) return xMissing === yMissing ? 0 : xMissing ? 1 : -1;
    return (x < y ? -1 : x > y ? 1 : 0) * sign;
  });
}

// Metric cells link to the node's resource panel; the rest of the row opens the node.
const CELL_METRIC = { cpu: "cpu", memory: "memory", disk: "disk", network: "network", temperature: "temperature" };
const cellLink = (html, n, column) => {
  const kind = CELL_METRIC[column];
  if (!kind || (column === "temperature" && !isNum(n.metrics?.temperatureC))) return html;
  const href = `#nodes/${encodeURIComponent(n.id)}/${kind}`;
  return html.replace(/^<td( class="([^"]*)")?/, (_, __, cls) => `<td class="${cls ? cls + " " : ""}cell-open" data-href="${href}" title="${esc(`${HEADINGS[column]} on ${n.name || n.id}: open the chart`)}"`);
};

function nodeRow(n, columns) {
  const level = nodeLevel(n);
  const m = n.metrics || {};
  const href = `#nodes/${encodeURIComponent(n.id)}`;
  const reachable = n.status === "online" || n.status === "stale";
  const metricColumns = columns.filter((c) => !COLUMNS[c].always);
  const cells = columns.includes("status") ? COLUMNS.status.cell(n, level, m) : "";
  const rest = reachable
    ? metricColumns.map((c) => cellLink(COLUMNS[c].cell(n, level, m), n, c)).join("")
    : metricColumns.length
      ? `<td colspan="${metricColumns.length}" class="down-cell">No data since ${esc(n.lastSuccess ? ago(n.lastSuccess) : "it was added")}</td>`
      : "";
  const role = n.role || "";
  return (
    `<tr class="node-row level-${level}" data-href="${href}">` +
    `<th scope="row"><a href="${href}" title="${esc((n.name || n.id) + (role ? " — " + role : ""))}">${dot(level)}<span><strong>${esc(n.name || n.id)}</strong><small>${n.transport === "ssh" ? "SSH · " : ""}${esc(role)}</small></span></a></th>` +
    `${cells}${rest}</tr>`
  );
}

// An issue opens what it is about: the resource's chart, or the failed service's history.
function issueLink(issue, node, text, onPage = false) {
  if (issue.metric) {
    return onPage
      ? `<button type="button" class="link-btn-plain" data-metric="${esc(issue.metric)}" data-metric-node="${esc(node.id)}">${esc(text)}</button>`
      : `<a class="callout-link" href="#nodes/${encodeURIComponent(node.id)}/${esc(issue.metric)}">${esc(text)}</a>`;
  }
  if (issue.service) return `<button type="button" class="link-btn-plain" data-history="${esc(`service|${node.id}|${issue.service}`)}">${esc(text)}</button>`;
  return onPage ? esc(text) : `<a class="callout-link" href="#nodes/${encodeURIComponent(node.id)}">${esc(text)}</a>`;
}

function renderOverview(data) {
  const nodes = data.nodes || [];
  const t = clusterTotals(nodes);
  const issues = nodes.flatMap((n) => (n.status === "online" ? nodeIssues(n).map((i) => ({ ...i, node: n })) : []));
  const f = nodeFilters("nodes");
  const shown = filterNodes(nodes, f);
  return (
    `<header class="page-head"><div><h1>All nodes</h1><p class="lede">Live totals across your nodes. Select a node for its history and services.</p></div></header>` +
    totalsStrip(t) +
    (issues.length
      ? `<div class="callout callout-${issues.some((i) => i.level === "problem") ? "problem" : "warn"}">${dot(issues.some((i) => i.level === "problem") ? "problem" : "warn")}<span class="callout-links">${issues.map((i) => issueLink(i, i.node, `${i.node.name || i.node.id}: ${i.text}`)).join(" · ")}</span></div>`
      : "") +
    nodeFilterBar(nodes, f, "nodes", shown.length) +
    (shown.length ? nodeTable(shown) : empty("No nodes match", isFiltering(f) ? "Try another filter or clear the search." : ""))
  );
}

// Columns and sort order come from this browser's view settings; headers are buttons that sort.
export function nodeTable(nodes, { columns = prefs().nodeColumns, sort = prefs().nodeSort } = {}) {
  const heading = (key, text) => {
    const active = sort.key === key;
    const aria = active ? (sort.dir === "asc" ? "ascending" : "descending") : "none";
    const arrow = active ? (sort.dir === "asc" ? "▲" : "▼") : "";
    return `<th scope="col" aria-sort="${aria}"><button type="button" class="sort-btn" data-sort-nodes="${key}" title="Sort by ${esc(text.toLowerCase())}">${esc(text)}<span class="sort-arrow" aria-hidden="true">${arrow}</span></button></th>`;
  };
  return (
    `<section class="panel panel-table"><div class="table-scroll"><table class="node-table"><thead><tr>` +
    heading("name", "Node") +
    columns.map((c) => heading(c, HEADINGS[c])).join("") +
    `</tr></thead><tbody>` +
    sortNodes(nodes, sort).map((n) => nodeRow(n, columns)).join("") +
    `</tbody></table></div></section>`
  );
}

const MUTE_HOURS = [[1, "1 h"], [8, "8 h"], [24, "1 day"], [168, "7 days"]];

// This node's own mutes (labmon alerts mute --node, or the buttons below), or the buttons to add one.
function muteControl(node, mutes) {
  if (mutes.length) return "";
  return (
    `<div class="mute-control" title="Keep this node's alert messages back for a while; its alerts still show here">` +
    `<span class="muted">Mute alerts</span>${MUTE_HOURS.map(([hours, text]) =>
      `<button type="button" class="btn small" data-action="mute-node" data-id="${esc(node.id)}" data-hours="${hours}">${text}</button>`).join("")}</div>`
  );
}

const muteNotes = (mutes) =>
  mutes
    .map((m) => `<div class="callout callout-idle">${dot("idle")}<span>Alerts on this node are muted until ${esc(dateTime(m.until))}` +
      `${m.note ? ` (${esc(m.note)})` : ""}: they still show here, but no message is sent.</span>` +
      `<button type="button" class="btn small" data-action="unmute" data-id="${esc(m.id)}">Unmute</button></div>`)
    .join("");

function downText(node) {
  if (node.error === "host_key_changed") return "This node's SSH host key changed, so LabMon will not connect. If you changed the key yourself, update ssh_host_key in the registry; otherwise treat it as an attack.";
  if (node.error === "password_refused") return "This node's collector refused LabMon's password. Its password file on the hub and the node's labmon.pwd no longer match: on the hub, run node_enroll.py update-bundle with --rekey, then prepare_node.py update on the node.";
  if (node.error === "reader_missing") return "LabMon's reader on this node, or the python3 that runs it, is missing (rebooted?), so it stopped reporting. If python3 comes from a plugin that installs it at boot (Unraid), wait until it is back. Otherwise, on the hub, run ssh-add again for this node: it reinstalls the readers in the folder the node was added with.";
  if (node.asleep) {
    return "This node is asleep or switched off. Its registry entry says it may sleep (offline_alert), so this is not a problem" +
      (isNum(node.offlineAlert) ? `; an alert fires if it stays away ${node.offlineAlert} minutes.` : ".");
  }
  return node.status === "offline" ? "This node is unreachable." : "This node stopped reporting; values below may be old.";
}

export function renderNodes(data, { nodeId, range, points, processes }) {
  const nodes = data.nodes || [];
  if (!nodes.length) return empty("No nodes registered", NO_NODES_HINT);
  if (!nodeId) return renderOverview(data);
  const node = nodes.find((n) => n.id === nodeId) || nodes[0];
  const level = nodeLevel(node);
  const issues = node.status === "online" ? nodeIssues(node) : [];
  const mutes = (data.alerts?.mutes || []).filter((m) => m.node === node.id && !m.match);
  const banner = node.status !== "online"
    ? `<div class="callout callout-${level}">${dot(level)}${esc(downText(node))} Last data ${esc(ago(node.lastSuccess))}.</div>`
    : issues.length
      ? `<div class="callout callout-${level}">${dot(level)}<span class="callout-links">${issues.map((i) => issueLink(i, node, i.text, true)).join(" · ")}</span></div>`
      : "";
  return (
    `<div class="nodes-layout">${rail(nodes, node.id)}<div class="node-detail">` +
    `<header class="page-head"><div><h1>${esc(node.name || node.id)} ${pill(level, NODE_TEXT[level])}</h1>` +
    `<p class="lede">${node.transport === "ssh" ? '<span class="tag" title="Read over SSH, not Tailscale">SSH</span>' : ""}${esc(node.role || "")}</p><p class="meta">${metaLine(node)}</p></div>${muteControl(node, mutes)}</header>` +
    muteNotes(mutes) +
    banner +
    metrics(node, points, range) +
    sideBySide(services(node), environments(node) + storagePanel(node) + gpuPanel(node) + sessionsPanel(node) + projectsHere(node, data.projects || [])) +
    (processes ? renderProcesses(processes, (node.metrics || {}).cpuCores) : "") +
    diagnostics(node) +
    `</div></div>`
  );
}

// null means the all-nodes overview; an unknown id falls back to it too.
export const selectedNodeId = (data, requested) =>
  (data.nodes || []).some((n) => n.id === requested) ? requested : null;
