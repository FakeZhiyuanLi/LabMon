// Widgets: the fixed catalog a dashboard spec can place on a page.
// Each renderer reads the hub's existing data and escapes every value.
// The catalog and its options are defined (and validated) by
// scripts/dashboard_spec.py; keep the two in step.

import { esc, pct, rate, ago, label, shortDate, isOverdue, isNum, num, safeURL, hostOf, temp, dateTime } from "./format.js";
import { attentionItems, nodeLevel, NODE_TEXT, serviceCounts, serviceLevel, serviceText, fullDisks, DISK_WARN, asleepText, muteScope } from "./health.js";
import { dot, pill, meter, sparkline, isHourlyRange, empty, sectionHead, linkButtons, placeChip, projectPill, NO_NODES_HINT, environmentRow, sortEnvironments, envLevel, historyAttrs } from "./ui.js";
import { collapseRepeats, repeatBadge, activityTag, activityText, who } from "./activity.js";
import { clusterTotals, totalsStrip, nodeTable } from "./nodes.js";
import { deviceTable, keyState } from "./tailnet.js";
import { metricAttrs, METRIC_OF_KEY } from "./metric.js";
import { selectNodes, problemsFirst, nodeFilters, filterNodes, nodeFilterBar, isFiltering, NODE_FILTER_MIN } from "./nodefilter.js";

const PROJECT_ORDER = { active: 0, review: 1, blocked: 2, planned: 3, paused: 4, done: 5, archived: 6 };
const PRIORITY_ORDER = { urgent: 0, high: 1, medium: 2, low: 3 };
const SERVICE_ORDER = { problem: 0, unknown: 1, ok: 2, idle: 3 };
export const METRICS = {
  cpuPercent: { text: "CPU", percent: true },
  memoryPercent: { text: "Memory", percent: true },
  diskPercent: { text: "Disk", percent: true },
  networkRxBytesPerSec: { text: "Network in", percent: false },
  networkTxBytesPerSec: { text: "Network out", percent: false },
  temperatureC: { text: "Temperature", format: (v) => temp(v), max: 110 },
  cpuFreqPercent: { text: "CPU clock", percent: true },
  throttleEvents: { text: "Throttle events", unit: "events" },
};
const RANGE_TEXT = { "1h": "last hour", "6h": "last 6 hours", "24h": "last 24 hours", "7d": "last 7 days, hourly", "30d": "last 30 days, hourly", "90d": "last 90 days, hourly" };

const panel = (title, body, opts = {}) => `<section class="panel">${title ? sectionHead(title, opts) : ""}${body}</section>`;
const pickNodes = (data, ids) => (data.nodes || []).filter((n) => !ids || ids.includes(n.id));

function summary(data) {
  const items = attentionItems(data);
  const nodes = data.nodes || [];
  const online = nodes.filter((n) => n.status === "online").length;
  const running = nodes.reduce((sum, n) => sum + serviceCounts(n).ok, 0);
  const live = (data.projects || []).filter((p) => p.status === "active").length;
  const problems = items.filter((i) => i.level === "problem").length;
  if (!nodes.length) {
    // With nothing monitored there is nothing to call healthy.
    return `<section class="hero hero-idle">${dot("idle")}<div><h1>No nodes yet</h1><p>${esc(NO_NODES_HINT)}</p></div></section>`;
  }
  const level = problems ? "problem" : items.length ? "warn" : "ok";
  const title = !items.length ? "Everything is running" : `${items.length} ${items.length === 1 ? "thing needs" : "things need"} attention`;
  return (
    `<section class="hero hero-${level}">${dot(level)}<div><h1>${esc(title)}</h1>` +
    `<p>${online} of ${nodes.length} nodes online · ${running} services running · ${live} live projects</p></div></section>`
  );
}

function attention(data, w) {
  const all = attentionItems(data);
  if (!all.length) return "";
  const rows = all.slice(0, w.limit || all.length).map((item) => {
    const detail = item.since ? "Last seen " + ago(item.since) : item.detail || "";
    const inner = `${dot(item.level)}<span><strong>${esc(item.text)}</strong>${detail ? `<small>${esc(detail)}</small>` : ""}</span><span class="chev" aria-hidden="true">›</span>`;
    // A failed service opens its history; a resource opens its chart on the node's page.
    if (item.service && item.node) return `<button type="button" class="attention-row" data-history="${esc(`service|${item.node}|${item.service}`)}">${inner}</button>`;
    const href = item.node
      ? `#nodes/${encodeURIComponent(item.node)}${item.metric ? "/" + item.metric : ""}`
      : item.agent ? "#agents" : item.project ? `#projects/${encodeURIComponent(item.project)}` : item.task ? "#tasks" : item.check ? "#" : "#tasks";
    if (item.task) return `<button type="button" class="attention-row" data-action="edit-task" data-id="${esc(item.task)}">${inner}</button>`;
    return `<a class="attention-row" href="${href}">${inner}</a>`;
  });
  return panel(w.title || "Needs attention", `<div class="attention">${rows.join("")}</div>`, { count: all.length });
}

// Other file systems on the card only when they fill up: at most two, the fullest first.
const CARD_DISKS = 2;
function diskRows(node) {
  const full = fullDisks(node);
  const rows = full.slice(0, CARD_DISKS).map((d) => {
    const name = d.mount.split("/").filter(Boolean).pop() || d.mount;
    return `<div class="meter-row meter-mount" title="${esc(d.mount)}"><span>${esc(name)}</span>${meter(d.percent)}<span class="num">${pct(d.percent)}</span></div>`;
  });
  const more = full.length - CARD_DISKS;
  if (more > 0) rows.push(`<p class="meter-more">${more} more disk${more === 1 ? "" : "s"} over ${DISK_WARN}%</p>`);
  return rows.join("");
}

function nodeCard(node) {
  const level = nodeLevel(node);
  const m = node.metrics || {};
  const counts = serviceCounts(node);
  const services = (node.services || []).length
    ? `${counts.ok} running${counts.problem ? ` · <span class="text-problem">${counts.problem} failed</span>` : ""}`
    : "No service list";
  const reachable = node.status === "online" || node.status === "stale";
  return (
    `<a class="node-card level-${level}" href="#nodes/${encodeURIComponent(node.id)}">` +
    `<div class="node-card-head"><strong>${esc(node.name || node.id)}</strong>${pill(level, NODE_TEXT[level])}</div>` +
    `<p class="node-role">${node.transport === "ssh" ? '<span class="tag" title="Read over SSH, not Tailscale">SSH</span>' : ""}${esc(node.role || "")}</p>` +
    (reachable
      ? `<div class="node-meters">` +
        [["CPU", m.cpuPercent], ["Memory", m.memoryPercent], ["Disk", m.diskPercent]]
          .map(([name, value]) => `<div class="meter-row"><span>${name}</span>${meter(value)}<span class="num">${pct(value)}</span></div>`)
          .join("") +
        diskRows(node) +
        `</div>`
      : `<p class="node-down">${esc(node.asleep ? asleepText(node) : `No data since ${node.lastSuccess ? ago(node.lastSuccess) : "it was added"}`)}</p>`) +
    `<div class="node-card-foot"><span>${services}</span><span>${esc(ago(node.lastSuccess || node.checkedAt))}</span></div></a>`
  );
}

// Problems first; a long grid gets a filter bar (its filters are kept per widget while the page is open).
function nodeGrid(data, w, ctx = {}) {
  const nodes = problemsFirst(selectNodes(data.nodes || [], { ids: w.nodes, tags: w.tags, role: w.role }));
  const scope = `grid-${ctx.slot ?? w.title ?? "nodes"}`;
  const f = nodeFilters(scope);
  const long = nodes.length > NODE_FILTER_MIN;
  const shown = long ? filterNodes(nodes, f) : nodes;
  const none = !(data.nodes || []).length
    ? empty("No nodes registered", NO_NODES_HINT)
    : empty("No nodes match", long && isFiltering(f) ? "Try another filter or clear the search." : "No registered node has these tags or this role.");
  return (
    `<section class="panel panel-flush">${sectionHead(w.title || "Nodes", { count: nodes.length, action: '<a class="text-link" href="#nodes">Details</a>' })}` +
    (long ? nodeFilterBar(nodes, f, scope, shown.length) : "") +
    `<div class="node-grid">${shown.map(nodeCard).join("") || none}</div></section>`
  );
}

function nodeTableWidget(data, w) {
  const nodes = pickNodes(data, w.nodes);
  if (!nodes.length) return panel(w.title || "Nodes", empty("No nodes registered", NO_NODES_HINT));
  return (w.title ? `<h2 class="widget-title">${esc(w.title)}</h2>` : "") + nodeTable(nodes);
}

function clusterTotalsWidget(data, w) {
  const nodes = pickNodes(data, w.nodes);
  return (w.title ? `<h2 class="widget-title">${esc(w.title)}</h2>` : "") + totalsStrip(clusterTotals(nodes), w.nodes?.length ? nodes.map((n) => n.id) : null);
}

function metricChart(data, w, ctx) {
  const node = (data.nodes || []).find((n) => n.id === w.node);
  const metric = METRICS[w.metric] || { text: w.metric, percent: false };
  const range = w.range || "1h";
  if (!node) return panel(w.title || metric.text, `<p class="muted-note">Node "${esc(w.node)}" is not registered.</p>`);
  const value = (node.metrics || {})[w.metric];
  const shown = metric.format ? metric.format(value) : metric.percent ? pct(value, 1) : metric.unit ? (isNum(value) ? `${num(value)} ${metric.unit}` : "—") : rate(value);
  const points = ctx.history(node.id, range);
  const open = metricAttrs(METRIC_OF_KEY[w.metric], node.id, { range, label: `${metric.text} on ${node.name || node.id}: open the larger chart` });
  return (
    `<section class="panel metric-widget${open ? " tile-open" : ""}"${open}><div class="tile-head"><span>${esc(w.title || `${node.name || node.id} · ${metric.text}`)}</span>` +
    `<strong class="num">${esc(shown)}</strong></div><small>${esc(RANGE_TEXT[range] || range)}</small>` +
    sparkline(points, w.metric, { height: 64, max: metric.percent ? 100 : metric.max ?? null, node, hourly: isHourlyRange(range), range }) +
    `</section>`
  );
}

function keepService(level, status) {
  if (!status || status === "all") return true;
  return status === "problem" ? level === "problem" || level === "unknown" : level === status;
}

function serviceList(data, w) {
  const nodes = pickNodes(data, w.nodes);
  const rows = nodes
    .flatMap((n) => (n.services || []).map((s) => ({ s, n, level: serviceLevel(s) })))
    .filter((r) => keepService(r.level, w.status))
    .sort((a, b) => SERVICE_ORDER[a.level] - SERVICE_ORDER[b.level] || a.s.name.localeCompare(b.s.name))
    .slice(0, w.limit || 50);
  const body = rows.length
    ? `<ul class="svc-rows">` +
      rows
        .map(
          ({ s, n, level }) =>
            `<li class="svc-row level-${level}"${historyAttrs("service", n.id, s.name)}>${dot(level)}<span class="svc-name">${esc(s.name)}<small>${esc(n.name || n.id)}</small></span>` +
            `<span class="svc-state${level === "problem" ? " text-problem" : ""}">${esc(serviceText(s))}</span></li>`,
        )
        .join("") +
      `</ul>`
    : `<p class="muted-note">${w.status === "problem" ? "No problems." : "No services match."}</p>`;
  return panel(w.title || "Services", body, { action: '<a class="text-link" href="#services">All services</a>' });
}

function projectLinks(data, w) {
  const projects = (data.projects || [])
    .filter((p) => (p.links || []).length && p.status !== "done")
    .sort((a, b) => (PROJECT_ORDER[a.status] ?? 9) - (PROJECT_ORDER[b.status] ?? 9) || a.name.localeCompare(b.name));
  if (!projects.length) return "";
  const rows = projects
    .map(
      (p) =>
        `<div class="launch-row"><a class="launch-name" href="#projects/${encodeURIComponent(p.id)}">${esc(p.name)}</a>` +
        `${placeChip(p.node, data.nodes || [])}${linkButtons(p.links, { max: 3, compact: true })}</div>`,
    )
    .join("");
  return panel(w.title || "Open", `<div class="launch">${rows}</div>`, {
    sub: "Sites, desktops and dashboards for your projects",
    action: '<a class="text-link" href="#projects">All projects</a>',
  });
}

function projectList(data, w) {
  const projects = (data.projects || [])
    .filter((p) => (!w.status || w.status.includes(p.status)) && (!w.nodes || w.nodes.includes(p.node)))
    .sort((a, b) => (PROJECT_ORDER[a.status] ?? 9) - (PROJECT_ORDER[b.status] ?? 9) || a.name.localeCompare(b.name))
    .slice(0, w.limit || 10);
  const body = projects.length
    ? `<div class="launch">` +
      projects
        .map(
          (p) =>
            `<div class="launch-row"><a class="launch-name" href="#projects/${encodeURIComponent(p.id)}">${esc(p.name)}</a>` +
            `${projectPill(p.status)}${placeChip(p.node, data.nodes || [])}` +
            `${isNum(p.taskProgress) ? `<span class="row-meta">${p.taskProgress}% of tasks done</span>` : ""}</div>`,
        )
        .join("") +
      `</div>`
    : `<p class="muted-note">No projects match.</p>`;
  return panel(w.title || "Projects", body, { action: '<a class="text-link" href="#projects">All projects</a>' });
}

function taskList(data, w) {
  const names = Object.fromEntries((data.projects || []).map((p) => [p.id, p.name]));
  const statuses = w.status || ["todo", "in_progress", "review"];
  const tasks = (data.tasks || [])
    .filter((t) => statuses.includes(t.status) && (!w.project || t.projectId === w.project))
    .sort((a, b) => (PRIORITY_ORDER[a.priority] ?? 9) - (PRIORITY_ORDER[b.priority] ?? 9) || (a.dueDate || "9").localeCompare(b.dueDate || "9"))
    .slice(0, w.limit || 10);
  const body = tasks.length
    ? `<ul class="feed">` +
      tasks
        .map((t) => {
          const meta = [esc(names[t.projectId] || "Unknown project"), esc(label(t.status))];
          if (t.priority === "high" || t.priority === "urgent") meta.push(`<span class="text-warn">${esc(label(t.priority))}</span>`);
          if (t.dueDate) meta.push(`<span class="${isOverdue(t.dueDate, t.status) ? "text-problem" : ""}">Due ${esc(shortDate(t.dueDate))}</span>`);
          return `<li><button class="task-title" type="button" data-action="edit-task" data-id="${esc(t.id)}">${esc(t.title)}</button><span class="feed-meta">${meta.join(" · ")}</span></li>`;
        })
        .join("") +
      `</ul>`
    : `<p class="muted-note">No open tasks.</p>`;
  return panel(w.title || "Tasks", body, { action: '<a class="text-link" href="#tasks">All tasks</a>' });
}

function recentActivity(data, w) {
  const items = collapseRepeats((data.activity || []).filter((a) => !w.project || a.projectId === w.project)).slice(0, w.limit || 6);
  const names = Object.fromEntries((data.projects || []).map((p) => [p.id, p.name]));
  const body = items.length
    ? `<ul class="feed">` +
      items
        .map(
          (a) =>
            `<li><div class="feed-text">${activityTag(a)}${activityText(a)}${repeatBadge(a)}</div>` +
            `<span class="feed-meta">${esc([names[a.projectId], ago(a.createdAt), a.author && "by " + who(a.author)].filter(Boolean).join(" · "))}</span></li>`,
        )
        .join("") +
      `</ul>`
    : empty("No activity yet");
  return panel(w.title || "Recent activity", body, { action: '<a class="text-link" href="#activity">All activity</a>' });
}

const links = (data, w) => panel(w.title || "Links", linkButtons(w.items || [], { max: 20 }) || `<p class="muted-note">No valid links.</p>`);

const text = (data, w) => panel(w.title || "", `<p class="text-widget">${esc(w.body || "")}</p>`);

function environmentList(data, w) {
  const rows = pickNodes(data, w.nodes)
    .flatMap((n) => (n.environments || []).map((e) => ({ e, place: n.name || n.id, node: n.id })))
    .filter(({ e }) => !w.state || w.state === "all" || (w.state === "running") === (envLevel(e) === "ok"));
  const sorted = sortEnvironments(rows.map((r) => ({ ...r.e, _place: r.place, _node: r.node }))).slice(0, w.limit || 50);
  const body = sorted.length
    ? `<ul class="svc-rows">${sorted.map((e) => environmentRow(e, e._place, e._node)).join("")}</ul>`
    : `<p class="muted-note">No containers or VMs match.</p>`;
  return panel(w.title || "Environments", body, { action: '<a class="text-link" href="#services">All services</a>' });
}

const CHECK_TEXT = { up: "Up", down: "Down", blocked: "Not allowed", skipped: "Not checked" };

// Results come from the hub, which probes only registered nodes and check_hosts.
function httpCheck(data, w) {
  const results = data.checks || {};
  const rows = (w.checks || []).map((check) => {
    const r = results[check.url];
    const level = !r ? "unknown" : r.status === "up" ? "ok" : r.status === "blocked" || r.status === "skipped" ? "warn" : "problem";
    const cert = r && isNum(r.certificateDaysLeft) ? `certificate ${Math.floor(r.certificateDaysLeft)} days` : "";
    const detail = !r
      ? "Waiting for the first check"
      : r.status === "up"
        ? [r.httpStatus, isNum(r.latencyMs) ? `${num(r.latencyMs)} ms` : "", cert].filter(Boolean).join(" · ")
        : r.error || "";
    const up = r?.uptime || {};
    const uptime = ["24h", "30d"].filter((k) => isNum(up[k])).map((k) => `${up[k]}% ${k}`).join(", ");
    const href = safeURL(check.url);
    const name = href ? `<a href="${esc(href)}" target="_blank" rel="noopener noreferrer">${esc(check.label)}</a>` : esc(check.label);
    const where = /^(tcp|tls):/.test(check.url) ? check.url : hostOf(check.url);
    return (
      `<li class="svc-row level-${level}">${dot(level)}<span class="svc-name">${name}<small>${esc(where)}${uptime ? ` · <span class="uptime">uptime ${esc(uptime)}</span>` : ""}</small></span>` +
      `<span class="svc-state${level === "problem" ? " text-problem" : ""}">${esc(r ? CHECK_TEXT[r.status] || r.status : "Waiting")}` +
      `${detail ? `<small>${esc(detail)}</small>` : ""}</span></li>`
    );
  });
  return panel(w.title || "Health checks", `<ul class="svc-rows">${rows.join("")}</ul>`);
}

const ALERT_LEVEL = { problem: "problem", warn: "warn" };
// What an alert is about, from its key (scripts/alerts.py): a resource chart, a service's history, a node or the tailnet.
const ALERT_METRIC = { disk: "disk", memory: "memory", hot: "temperature" };
export function alertTarget(key, nodes = []) {
  const [scope, id, kind, ...rest] = String(key || "").split(":");
  if (scope === "tailnet") return { href: "#tailnet" };
  if (scope !== "node" || !id) return {};
  const node = nodes.find((n) => n.id === id);
  if (!node) return {};
  const page = `#nodes/${encodeURIComponent(id)}`;
  if (kind === "service" && rest.length) return { history: `service|${id}|${rest.join(":")}`, service: rest.join(":") };
  if (ALERT_METRIC[kind]) return { href: `${page}/${ALERT_METRIC[kind]}` };
  if (kind === "throttle") {
    const m = node.metrics || {};
    return { href: `${page}/${isNum(m.throttleCount) || isNum(m.throttleEvents) ? "throttle" : isNum(m.cpuFreqPercent) ? "clock" : "temperature"}` };
  }
  return { href: page };
}

function alertList(data, w) {
  const a = data.alerts || {};
  const open = [...(a.firing || []).map((x) => ({ ...x, state: "Firing" })), ...(a.pending || []).map((x) => ({ ...x, state: "Waiting" }))];
  const limit = w.limit || 10;
  // Mutes count against the limit; the rest are one line (the CLI lists them all: labmon alerts mutes).
  const allMutes = a.mutes || [];
  const shownMutes = allMutes.slice(0, limit);
  const done = (a.resolved || []).slice(0, Math.max(0, limit - shownMutes.length - open.length));
  const row = (x, level, state, when) => {
    const target = alertTarget(x.key, data.nodes || []);
    const name = target.href ? `<a class="strong-link" href="${esc(target.href)}">${esc(x.text)}</a>` : esc(x.text);
    return `<li class="svc-row level-${level}"${target.history ? ` data-history="${esc(target.history)}" tabindex="0" title="History of ${esc(target.service)}"` : ""}>${dot(level)}<span class="svc-name">${name}<small>${esc(when)}</small></span>` +
      `<span class="svc-state">${esc(state)}</span></li>`;
  };
  // Mutes first: what is kept quiet, until when, and a way to end it.
  const mutes = shownMutes.map((m) =>
    `<li class="svc-row level-idle">${dot("idle")}<span class="svc-name">Muted: ${esc(muteScope(m))}` +
    `<small>until ${esc(dateTime(m.until))}${m.note ? ` · ${esc(m.note)}` : ""}${m.author ? ` · by ${esc(m.author)}` : ""}</small></span>` +
    `<span class="svc-state"><button type="button" class="btn small" data-action="unmute" data-id="${esc(m.id)}">Unmute</button></span></li>`);
  if (allMutes.length > shownMutes.length) {
    mutes.push(`<li class="svc-row level-idle">${dot("idle")}<span class="svc-name">and ${allMutes.length - shownMutes.length} more mutes` +
      `<small>labmon alerts mutes lists them all</small></span></li>`);
  }
  const rows = [
    ...mutes,
    ...open.map((x) => x.muted ? row(x, "idle", "Muted", `since ${ago(x.since)}`)
      : row(x, x.state === "Firing" ? ALERT_LEVEL[x.severity] || "warn" : "unknown", x.state, `since ${ago(x.since)}`)),
    ...done.map((x) => row(x, "ok", "Resolved", `resolved ${ago(x.resolvedAt)}`)),
  ];
  const body = rows.length ? `<ul class="svc-rows">${rows.join("")}</ul>` : `<p class="muted-note">No alerts. Rules and notification targets are in the hub config.</p>`;
  return panel(w.title || "Alerts", body, { action: '<a class="text-link" href="#activity">History</a>' });
}

function tailnetDevices(data, w) {
  const devices = data.tailnet?.devices || [];
  if (!devices.length) return panel(w.title || "Tailnet", `<p class="muted-note">No tailnet devices to show.</p>`);
  const rank = (d) => ({ problem: 0, warn: 1 })[keyState(d).level] ?? 2;
  const sorted = [...devices].sort((a, b) => rank(a) - rank(b) || Number(b.online) - Number(a.online));
  return panel(w.title || "Tailnet", deviceTable(sorted, w.limit || 10, data.nodes || []), { action: '<a class="text-link" href="#tailnet">All devices</a>' });
}

export const WIDGETS = {
  summary,
  attention,
  "node-grid": nodeGrid,
  "node-table": nodeTableWidget,
  "cluster-totals": clusterTotalsWidget,
  "metric-chart": metricChart,
  "service-list": serviceList,
  "project-links": projectLinks,
  "project-list": projectList,
  "task-list": taskList,
  "recent-activity": recentActivity,
  links,
  text,
  "http-check": httpCheck,
  "environment-list": environmentList,
  "alert-list": alertList,
  "tailnet-devices": tailnetDevices,
};

export function renderWidget(widget, data, ctx) {
  const render = WIDGETS[widget?.type];
  if (!render) return panel("", `<p class="muted-note">Unknown widget "${esc(widget?.type)}".</p>`);
  try {
    return render(data, widget, ctx);
  } catch {
    // One bad widget must not blank the whole page.
    return panel(widget.title || "", `<p class="muted-note">This widget could not be shown.</p>`);
  }
}
