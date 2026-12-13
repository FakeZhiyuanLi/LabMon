// Small HTML building blocks shared by the views. Every value is escaped.

import { esc, isNum, label, safeURL, hostOf, bytes, shortAge, ago, dateTime, pct, rate, temp, num } from "./format.js";

export const $ = (q, root = document) => root.querySelector(q);
export const $$ = (q, root = document) => Array.from(root.querySelectorAll(q));

export const dot = (level) => `<span class="dot dot-${esc(level)}" aria-hidden="true"></span>`;

export const pill = (level, text) => `<span class="pill pill-${esc(level)}">${dot(level)}${esc(text)}</span>`;

const PROJECT_LEVEL = { active: "ok", review: "info", blocked: "warn", planned: "neutral", paused: "neutral", done: "muted", archived: "muted" };
export const projectPill = (status) => pill(PROJECT_LEVEL[status] || "neutral", label(status));

export function linkButtons(links = [], { max = 3, compact = false } = {}) {
  const safe = links.map((l) => ({ ...l, href: safeURL(l.url) })).filter((l) => l.href);
  if (!safe.length) return "";
  const shown = safe.slice(0, max);
  const extra = safe.length - shown.length;
  return (
    `<span class="link-row">` +
    shown
      .map(
        (l) =>
          `<a class="link-btn${compact ? " compact" : ""}" href="${esc(l.href)}" target="_blank" rel="noopener noreferrer" title="${esc(l.href)}">` +
          `${esc(l.label || hostOf(l.href))}<span class="ext" aria-hidden="true">↗</span></a>`,
      )
      .join("") +
    (extra > 0 ? `<span class="link-more">+${extra}</span>` : "") +
    `</span>`
  );
}

export function meter(value, { warn = 80, danger = 90 } = {}) {
  if (!isNum(value)) return `<span class="meter"><span style="width:0"></span></span>`;
  const level = value >= danger ? "problem" : value >= warn ? "warn" : "ok";
  const width = Math.max(0, Math.min(100, value));
  return `<span class="meter meter-${level}" role="presentation"><span style="width:${width.toFixed(1)}%"></span></span>`;
}

// How a sparkline's hover readout formats each metric, and what it calls it.
export const SPARK_FORMATS = {
  cpuPercent: "pct", memoryPercent: "pct", diskPercent: "pct", cpuFreqPercent: "pct",
  networkRxBytesPerSec: "rate", networkTxBytesPerSec: "rate", temperatureC: "temp", throttleEvents: "count", throttledSeconds: "count",
  gpuPercent: "pct", gpuMemoryPercent: "pct", gpuTemperatureC: "temp",
};
export const SPARK_LABELS = {
  cpuPercent: "CPU", memoryPercent: "Memory", diskPercent: "Disk", cpuFreqPercent: "CPU clock", networkRxBytesPerSec: "In",
  networkTxBytesPerSec: "Out", temperatureC: "Temperature", throttleEvents: "Throttle events", throttledSeconds: "Throttled",
  gpuPercent: "GPU", gpuMemoryPercent: "GPU memory", gpuTemperatureC: "GPU temperature",
};
export const SPARK_TEXT = {
  pct: (v) => pct(v, 1), rate: (v) => rate(v), temp: (v) => temp(v, 1), count: (v) => num(v), num: (v) => num(v, 2),
  bytes: (v) => bytes(v), cores: (v) => num(v, 1), secs: (v) => `${num(v, 1)} s`,
};
// What else the readout shows from the same moment: [point key, label, format].
const SPARK_ALSO = {
  cpuPercent: [["temperatureC", "Temperature", "temp"], ["cpuFreqPercent", "Clock", "pct"]],
  cpuFreqPercent: [["cpuPercent", "CPU", "pct"], ["temperatureC", "Temperature", "temp"]],
  temperatureC: [["cpuPercent", "CPU", "pct"], ["cpuFreqPercent", "Clock", "pct"]],
  networkRxBytesPerSec: [["networkTxBytesPerSec", "Out", "rate"]],
  networkTxBytesPerSec: [["networkRxBytesPerSec", "In", "rate"]],
  throttleEvents: [["throttledSeconds", "Throttled", "secs"], ["temperatureC", "Temperature", "temp"]],
  gpuPercent: [["gpuTemperatureC", "Temperature", "temp"], ["gpuMemoryPercent", "Memory", "pct"]],
};
// Amounts worked out from a percentage and the node's current size: [label, size key, format, suffix].
const SPARK_AMOUNT = {
  cpuPercent: ["Busy", "cpuCores", "cores", (n) => ` of ${n} cores`],
  memoryPercent: ["Used", "memoryTotalBytes", "bytes", (n) => ` of ${bytes(n)}`],
  diskPercent: ["Used", "diskTotalBytes", "bytes", (n) => ` of ${bytes(n)}`],
};

// The hub keeps 24 hours of polls; longer ranges are hourly averages.
export const isHourlyRange = (range) => ["7d", "30d", "90d"].includes(range);

const round2 = (v) => (isNum(v) ? Math.round(v * 100) / 100 : null);

// How long each chart range is, so a chart spans the whole range even when the node was away for part of it.
export const RANGE_SECONDS = { "1h": 3600, "6h": 21600, "24h": 86400, "7d": 604800, "30d": 2592000, "90d": 7776000 };
// A step longer than this many usual steps between two readings is a gap (the node slept or was down).
export const GAP_FACTOR = 3;

/** The time a chart spans, in ms: the whole range up to now when range is given, else first to last point. */
export function sparkSpan(points, range = "", now = Date.now()) {
  const times = points.map((p) => Date.parse(p.at)).filter(Number.isFinite);
  if (!times.length) return null;
  const first = Math.min(...times);
  const last = Math.max(...times);
  const span = (RANGE_SECONDS[range] || 0) * 1000;
  if (!span) return { start: first, end: last };
  const end = Math.max(now, last);
  return { start: Math.min(end - span, first), end };
}

/**
 * Where each reading of key sits on a chart: x from 0 to 1 by its time across the span, and
 * whether it starts a new piece of line. A piece ends at a missing reading, and where the step
 * to the next reading is more than GAP_FACTOR times the usual (median) step, so an outage shows
 * as a break instead of a line joined across it. Points without times are spaced evenly.
 */
export function sparkLayout(points, key, { range = "", now = Date.now() } = {}) {
  const times = points.map((p) => Date.parse(p.at));
  const timed = points.length > 0 && times.every(Number.isFinite);
  const steps = [];
  for (let i = 1; i < times.length; i += 1) if (times[i] > times[i - 1]) steps.push(times[i] - times[i - 1]);
  steps.sort((a, b) => a - b);
  const usual = steps.length ? steps[Math.floor(steps.length / 2)] : 0;
  const span = timed ? sparkSpan(points, range, now) : null;
  const length = span ? span.end - span.start || 1 : 0;
  const kept = [];
  let broken = true;
  let previous = null;
  points.forEach((p, i) => {
    if (!isNum(p[key])) {
      broken = true;
      return;
    }
    const gap = timed && previous !== null && usual > 0 && times[i] - previous > GAP_FACTOR * usual;
    kept.push({ p, x: timed ? (times[i] - span.start) / length : 0, start: broken || gap });
    broken = false;
    previous = times[i];
  });
  if (!timed) kept.forEach((k, i) => (k.x = kept.length > 1 ? i / (kept.length - 1) : 0));
  return kept;
}

/** The index of the reading nearest to a fraction (0 to 1) across a chart, from its x positions. */
export function sparkIndexAt(xs, fraction) {
  let best = 0;
  for (let i = 1; i < xs.length; i += 1) if (Math.abs(xs[i] - fraction) < Math.abs(xs[best] - fraction)) best = i;
  return best;
}

/**
 * A 2px line over a soft gradient, placed by time, with a break wherever readings are missing.
 * The wrapper carries everything the hover readout shows: values, times and x positions, other
 * metrics from the same moment, amounts from the node's size, and whether each point is an
 * hourly average. Options: height, max, node (for amounts), hourly, range (the chart spans the
 * whole range up to now; without it, the first to the last point) and now.
 */
export function sparkline(points, key, { height = 44, max = null, node = null, hourly = false, range = "", now = Date.now() } = {}) {
  const layout = sparkLayout(points, key, { range, now });
  const kept = layout.map((k) => k.p);
  const values = kept.map((p) => p[key]);
  if (values.length < 2) return `<div class="spark-empty">Collecting history…</div>`;
  const top = max ?? Math.max(...values, 1);
  const width = 300;
  const x = (k) => (k.x * width).toFixed(1);
  const y = (v) => (height - 2 - (Math.min(v, top) / top) * (height - 4)).toFixed(1);
  // One subpath per piece; a lone reading between gaps is a dot (a zero-length line with round caps).
  const pieces = [];
  layout.forEach((k, i) => (k.start ? pieces.push([k]) : pieces[pieces.length - 1].push(k)));
  const line = pieces.map((piece) => piece.map((k, i) => `${i ? "L" : "M"}${x(k)},${y(k.p[key])}`).join("") + (piece.length === 1 ? "h0" : "")).join("");
  const area = pieces
    .filter((piece) => piece.length > 1)
    .map((piece) => piece.map((k, i) => `${i ? "L" : "M"}${x(k)},${y(k.p[key])}`).join("") + `L${x(piece[piece.length - 1])},${height}L${x(piece[0])},${height}Z`)
    .join("");
  const times = kept.map((p) => Math.round(Date.parse(p.at) / 1000) || 0);
  const also = (SPARK_ALSO[key] || [])
    .map(([other, text, format]) => ({ l: text, f: format, v: kept.map((p) => round2(p[other])) }))
    .filter((series) => series.v.some(isNum));
  const amount = SPARK_AMOUNT[key];
  const size = amount && node ? node.metrics?.[amount[1]] : null;
  if (isNum(size) && size > 0) also.unshift({ l: amount[0], f: amount[2], v: values.map((v) => round2((v / 100) * size)), s: amount[3](size) });
  return (
    `<div class="spark-wrap" data-spark-format="${SPARK_FORMATS[key] || "num"}" data-label="${esc(SPARK_LABELS[key] || "")}"` +
    ` data-values="${values.map(round2).join(",")}" data-times="${times.join(",")}" data-x="${layout.map((k) => Number(k.x.toFixed(4))).join(",")}"` +
    ` data-top="${top}" data-height="${height}"` +
    (hourly ? ` data-hourly="1"` : "") + (also.length ? ` data-also="${esc(JSON.stringify(also))}"` : "") + `>` +
    `<svg class="spark" viewBox="0 0 ${width} ${height}" preserveAspectRatio="none" aria-hidden="true" style="height:${height}px">` +
    `<path class="spark-area" d="${area}" fill="url(#spark-fill)"/><path class="spark-line" d="${line}"/></svg>` +
    `<span class="spark-cursor" hidden></span><span class="spark-dot" hidden></span><span class="spark-tip" role="tooltip" hidden></span></div>`
  );
}

const WHEN = { weekday: "short", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false };
const HOUR_ONLY = { hour: "2-digit", minute: "2-digit", hour12: false };

/** The hover readout for point i of a sparkline wrapper's data (its dataset). */
export function sparkReadout(data, i, now = Date.now()) {
  const values = data.values.split(",").map((v) => (v === "" ? null : Number(v)));
  const times = (data.times || "").split(",").map(Number);
  const value = values[i];
  if (!isNum(value)) return "";
  const fmt = (format, v) => (SPARK_TEXT[format] || SPARK_TEXT.num)(v);
  const lines = [];
  let also = [];
  try {
    also = data.also ? JSON.parse(data.also) : [];
  } catch {
    also = [];
  }
  for (const series of also) {
    const v = series.v?.[i];
    if (isNum(v)) lines.push(`<span><em>${esc(series.l)}</em> ${esc((series.s ? "≈ " : "") + fmt(series.f, v) + (series.s || ""))}</span>`);
  }
  let when = "";
  if (times[i]) {
    const at = new Date(times[i] * 1000);
    if (data.hourly) {
      const end = new Date(at.getTime() + 3600000);
      when = `Average of ${at.toLocaleString([], WHEN)}–${end.toLocaleTimeString([], HOUR_ONLY)}`;
    } else {
      when = at.toLocaleString([], WHEN);
    }
    when += ` · ${ago(at, now)}`;
  }
  const finite = values.filter(isNum);
  const peak = Math.max(...finite);
  const low = Math.min(...finite);
  const mark = value === peak && peak !== low ? "highest in view" : value === low && peak !== low ? "lowest in view" : "";
  return (
    `<b>${data.label ? `<em>${esc(data.label)}</em> ` : ""}${esc(fmt(data.sparkFormat, value))}</b>` +
    lines.join("") +
    (when ? `<small>${esc(when)}</small>` : "") +
    (mark ? `<small class="spark-mark">${esc(mark)}</small>` : "")
  );
}

/** "avg 9.8% · peak 61.2% (Thu 14:05) · low 0.4%": a text summary of what a sparkline shows. */
export function sparkSummary(points, key) {
  const kept = points.filter((p) => isNum(p[key]));
  if (kept.length < 2) return "";
  const fmt = SPARK_TEXT[SPARK_FORMATS[key] || "num"];
  const values = kept.map((p) => p[key]);
  const average = values.reduce((a, b) => a + b, 0) / values.length;
  const peakAt = kept[values.indexOf(Math.max(...values))].at;
  const peakWhen = new Date(peakAt).toLocaleString([], { weekday: "short", ...HOUR_ONLY });
  return `avg ${fmt(average)} · peak ${fmt(Math.max(...values))} (${peakWhen}) · low ${fmt(Math.min(...values))}`;
}

export const empty = (title, body = "", action = "") =>
  `<div class="empty"><p class="empty-title">${esc(title)}</p>${body ? `<p>${esc(body)}</p>` : ""}${action}</div>`;

export function sectionHead(title, { sub = "", action = "", count = null } = {}) {
  return (
    `<div class="section-head"><div><h2>${esc(title)}${count != null ? ` <span class="count">${esc(count)}</span>` : ""}</h2>` +
    (sub ? `<p>${esc(sub)}</p>` : "") +
    `</div>${action}</div>`
  );
}

export const nodeChip = (id, name) =>
  `<a class="chip" href="#nodes/${encodeURIComponent(id)}">${esc(name || id)}</a>`;

export const NON_NODE_LABELS = { external: "External", unassigned: "Unassigned" };

// Environments: containers and VMs a node reports (Incus, Podman, Docker).
export const envLevel = (e) => (e.stale ? "unknown" : /running/i.test(e.state || "") ? "ok" : "idle");
export const ENV_ORDER = { ok: 0, unknown: 1, idle: 2 };

// How long a service or container has been as it is, from what the hub observed.
// "for 3d+" means it was already like this when LabMon started tracking it.
export function lifeNote(item, running) {
  if (!item?.stateSince) return { text: "", title: "" };
  const since = `${item.stateSinceExact ? "since" : "since at least"} ${dateTime(item.stateSince)}`;
  const first = item.firstSeen ? `; first seen ${dateTime(item.firstSeen)}` : "";
  if (running) return { text: `for ${shortAge(item.stateSince)}${item.stateSinceExact ? "" : "+"}`, title: `Running ${since}${first}` };
  if (item.lastRunningAt) return { text: `last ran ${ago(item.lastRunningAt)}`, title: `Not running ${since}; last seen running ${dateTime(item.lastRunningAt)}${first}` };
  return { text: "never seen running", title: `Not running ${since}${first}` };
}

// Rows that open the detail panel (detail.js) carry data-history="kind|node|name".
export const historyAttrs = (kind, nodeId, name) =>
  nodeId ? ` data-history="${esc(`${kind}|${nodeId}|${name}`)}" tabindex="0" title="History of ${esc(name)}"` : "";

export function environmentRow(e, place = "", nodeId = "") {
  const level = envLevel(e);
  const memory = isNum(e.memoryBytes) ? bytes(e.memoryBytes) + (e.memoryLimit ? " / " + e.memoryLimit : "") : "";
  const link = e.url ? [{ label: /vnc/i.test(e.url) ? "Desktop" : "Open", url: e.url }] : [];
  const life = lifeNote(e, level === "ok");
  return (
    `<li class="svc-row level-${level}"${nodeId ? historyAttrs("environment", nodeId, e.name) : life.title ? ` title="${esc(life.title)}"` : ""}>${dot(level)}<span class="svc-name">${esc(e.name)}<small>${esc([e.kind, place].filter(Boolean).join(" · "))}</small></span>` +
    `<span class="svc-state">${esc(e.stale ? "Unknown" : e.state || "Unknown")}${life.text ? ` <span class="age">${esc(life.text)}</span>` : ""}${memory ? `<small>${esc(memory)}</small>` : ""}</span>` +
    `${linkButtons(link, { compact: true })}</li>`
  );
}

export const sortEnvironments = (list) =>
  [...list].sort((a, b) => ENV_ORDER[envLevel(a)] - ENV_ORDER[envLevel(b)] || a.name.localeCompare(b.name));

export const NO_NODES_HINT = "Enroll a node with scripts/node_enroll.py on the hub. It appears here within one poll, with no restart.";

export function placeChip(nodeId, nodes) {
  const node = nodes.find((n) => n.id === nodeId);
  if (node) return nodeChip(node.id, node.name);
  return `<span class="chip chip-plain">${esc(NON_NODE_LABELS[nodeId] || nodeId || "Unassigned")}</span>`;
}
