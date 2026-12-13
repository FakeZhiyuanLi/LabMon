// The expanded view of one node's resource (CPU, memory, disk, network, temperature,
// throttling, CPU clock): a large chart with axes over a chosen range, the numbers
// behind it, related charts, and the programs that use it. Opens in the side panel.

import { esc, isNum, num, pct, bytes, rate, temp, dateTime } from "./format.js";
import { dot, meter, sparkline, sparkSpan, isHourlyRange, SPARK_FORMATS, SPARK_TEXT } from "./ui.js";
import { temperatureLevel, nodeLevel, nodeDisks, TEMPERATURE_WARM, TEMPERATURE_WARN, DISK_WARN, DISK_PROBLEM } from "./health.js";
import { groupByName } from "./processes.js";

export const METRIC_RANGES = [["1h", "1 hour"], ["6h", "6 hours"], ["24h", "24 hours"], ["7d", "7 days"], ["30d", "30 days"], ["90d", "90 days"]];
const RANGE_WORDS = { "1h": "the last hour", "6h": "the last 6 hours", "24h": "the last 24 hours", "7d": "the last 7 days", "30d": "the last 30 days", "90d": "the last 90 days" };

// kind -> the history key it charts, its title, the chart's fixed top (null: from the data),
// and the cluster total that compares it across nodes.
export const METRIC_KINDS = {
  cpu: { key: "cpuPercent", title: "CPU", max: 100, total: "cpu" },
  memory: { key: "memoryPercent", title: "Memory", max: 100, total: "memory" },
  disk: { key: "diskPercent", title: "Disk", max: 100, total: "disk" },
  network: { key: "networkRxBytesPerSec", title: "Network", max: null, total: "network" },
  temperature: { key: "temperatureC", title: "Temperature", max: null, total: null },
  throttle: { key: "throttleEvents", title: "Throttling", max: null, total: null },
  clock: { key: "cpuFreqPercent", title: "CPU clock", max: 100, total: null },
};
// A widget or chart key -> the panel that expands it.
export const METRIC_OF_KEY = {
  cpuPercent: "cpu", memoryPercent: "memory", diskPercent: "disk", networkRxBytesPerSec: "network", networkTxBytesPerSec: "network",
  temperatureC: "temperature", throttleEvents: "throttle", cpuFreqPercent: "clock",
};
// The panels that list the node's busiest programs, and what they sort by.
export const METRIC_PROCESSES = { cpu: "cpuPercent", memory: "memoryBytes" };
const TOP_PROGRAMS = 8;

/** Attributes that make an element open a node's resource panel when clicked or activated. */
export function metricAttrs(kind, nodeId, { range = "", label = "" } = {}) {
  if (!METRIC_KINDS[kind] || !nodeId) return "";
  const title = label || `${METRIC_KINDS[kind].title}: expand`;
  return ` data-metric="${kind}" data-metric-node="${esc(nodeId)}"${range ? ` data-metric-range="${esc(range)}"` : ""} tabindex="0" role="button" aria-haspopup="dialog" title="${esc(title)}"`;
}

const stat = (label, value, sub = "") =>
  `<div class="stat"><span class="stat-label">${esc(label)}</span><strong class="num">${esc(value)}</strong><small>${sub}</small></div>`;
const section = (title, body) => `<section class="detail-section"><h3 class="sub-head">${esc(title)}</h3>${body}</section>`;

const SHORT = { hour: "2-digit", minute: "2-digit", hour12: false };
const DAY = { weekday: "short", month: "short", day: "numeric" };
function axisTime(when, range) {
  const at = new Date(when);
  if (Number.isNaN(at.getTime())) return "";
  return isHourlyRange(range) ? at.toLocaleDateString([], DAY) : range === "24h" ? at.toLocaleString([], { weekday: "short", ...SHORT }) : at.toLocaleTimeString([], SHORT);
}

// A round number at or above the highest value, so the axis reads 0, half, top.
export function niceTop(value) {
  if (!isNum(value) || value <= 0) return 1;
  const power = 10 ** Math.floor(Math.log10(value));
  const step = [1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10].find((s) => s * power >= value);
  return step * power;
}

/**
 * A large chart with a value axis (0, half, top), a time axis (start, middle, end) and
 * optional reference lines. The line itself is the shared sparkline, so it has the same
 * hover readout as every other chart.
 */
export function bigChart(points, key, { range, node, max = null, height = 160, marks = [], label = "", now = Date.now() } = {}) {
  const kept = points.filter((p) => isNum(p[key]));
  if (kept.length < 2) return `<div class="spark-empty mchart-empty">Collecting history for this range…</div>`;
  const values = kept.map((p) => p[key]);
  const top = max ?? niceTop(Math.max(...values, ...marks.map((mk) => mk.value)));
  const fmt = SPARK_TEXT[SPARK_FORMATS[key] || "num"];
  const y = (v) => `${(((top - Math.min(v, top)) / top) * 100).toFixed(2)}%`;
  const ticks = [top, top / 2, 0].map((v) => `<span class="mchart-tick" style="top:${y(v)}">${esc(fmt(v))}</span>`).join("");
  const lines = marks
    .filter((mk) => isNum(mk.value) && mk.value <= top)
    .map((mk) => `<span class="mchart-mark mchart-mark-${esc(mk.level || "warn")}" style="top:${y(mk.value)}"><em>${esc(mk.label)}</em></span>`)
    .join("");
  // The time axis is the chart's span (the whole range), so a gap sits where it happened.
  const span = sparkSpan(points, range, now);
  const axis = span ? [span.start, (span.start + span.end) / 2, span.end] : [];
  return (
    `<figure class="mchart"${label ? ` aria-label="${esc(label)}"` : ""}><div class="mchart-y" aria-hidden="true">${ticks}</div>` +
    `<div class="mchart-plot" style="height:${height}px"><span class="mchart-grid" style="top:0"></span><span class="mchart-grid" style="top:50%"></span><span class="mchart-grid" style="top:100%"></span>${lines}` +
    sparkline(points, key, { height, max: top, node, hourly: isHourlyRange(range), range, now }) +
    `</div><div class="mchart-x" aria-hidden="true">${axis.map((t) => `<span>${esc(axisTime(t, range))}</span>`).join("")}</div></figure>`
  );
}

/** Average, peak (and when), low and the range's span for one key. Throttle counts are summed. */
export function rangeStats(points, key) {
  const kept = points.filter((p) => isNum(p[key]));
  if (!kept.length) return null;
  const values = kept.map((p) => p[key]);
  const peak = Math.max(...values);
  const low = Math.min(...values);
  const first = Date.parse(kept[0].at);
  const last = Date.parse(kept[kept.length - 1].at);
  return {
    average: values.reduce((a, b) => a + b, 0) / values.length,
    peak,
    peakAt: kept[values.indexOf(peak)].at,
    low,
    lowAt: kept[values.indexOf(low)].at,
    sum: values.reduce((a, b) => a + b, 0),
    first: values[0],
    last: values[values.length - 1],
    seconds: Number.isFinite(first) && Number.isFinite(last) ? Math.max(0, (last - first) / 1000) : 0,
    count: values.length,
  };
}

const WHEN = { weekday: "short", month: "short", day: "numeric", ...SHORT };
const when = (iso) => {
  const at = new Date(iso);
  return Number.isNaN(at.getTime()) ? "" : at.toLocaleString([], WHEN);
};
const spanText = (seconds) =>
  seconds >= 2 * 86400 ? `${num(seconds / 86400, 0)} days` : seconds >= 2 * 3600 ? `${num(seconds / 3600, 0)} hours` : `${num(Math.max(1, seconds / 60), 0)} minutes`;

// Now, average, peak and low for a percentage, rate or temperature.
function summaryStats(stats, key, now, nowSub = "") {
  const fmt = SPARK_TEXT[SPARK_FORMATS[key] || "num"];
  return (
    `<div class="stats detail-stats mstats">` +
    stat("Now", isNum(now) ? fmt(now) : "—", nowSub) +
    stat("Average", stats ? fmt(stats.average) : "—", stats ? esc(`over ${spanText(stats.seconds)}`) : "") +
    stat("Peak", stats ? fmt(stats.peak) : "—", stats ? esc(when(stats.peakAt)) : "") +
    stat("Low", stats ? fmt(stats.low) : "—", stats ? esc(when(stats.lowAt)) : "") +
    `</div>`
  );
}

function programs(processes, kind, cores) {
  const key = METRIC_PROCESSES[kind];
  if (!processes) return section("Busiest programs now", `<div class="loading" aria-busy="true">Loading the process list…</div>`);
  if (!processes.available || !Array.isArray(processes.items)) {
    return section("Busiest programs now", `<p class="muted-note">${esc(processes.hint || "This node does not send a process list.")}</p>`);
  }
  const rows = groupByName(processes.items)
    .filter((r) => isNum(r[key]) && r[key] > 0)
    .sort((a, b) => b[key] - a[key])
    .slice(0, TOP_PROGRAMS);
  if (!rows.length) return section("Busiest programs now", `<p class="muted-note">No program is using any right now.</p>`);
  const peak = Math.max(...rows.map((r) => r[key]), 1);
  const body = rows
    .map((r) => {
      const value = kind === "cpu" ? pct(r.cpuPercent, 1) : bytes(r.memoryBytes);
      const other = kind === "cpu" ? `${bytes(r.memoryBytes)} memory` : `${pct(r.cpuPercent, 1)} CPU`;
      return (
        `<li class="mprog"><span class="svc-name">${esc(r.name)}<small>${r.count > 1 ? `${r.count} processes · ` : ""}${esc(other)}</small></span>` +
        `<span class="mprog-bar" aria-hidden="true"><span style="width:${((r[key] / peak) * 100).toFixed(1)}%"></span></span><span class="num">${esc(value)}</span></li>`
      );
    })
    .join("");
  const note = (kind === "cpu" ? `100% is one core busy${isNum(cores) ? `; this node has ${cores}` : ""}. ` : "") + "Program names only, never arguments.";
  return section(kind === "cpu" ? "Busiest programs now, by CPU" : "Busiest programs now, by memory", `<ul class="mprogs">${body}</ul><p class="muted-note">${esc(note)}</p>`);
}

const related = (title, points, key, range, node, max = null) => {
  if (points.filter((p) => isNum(p[key])).length < 2) return "";
  return section(title, bigChart(points, key, { range, node, max, height: 72 }));
};

function cpuBody(node, points, range, extra) {
  const m = node.metrics || {};
  const stats = rangeStats(points, "cpuPercent");
  const busy = isNum(m.cpuPercent) && isNum(m.cpuCores) ? `${num((m.cpuPercent * m.cpuCores) / 100, 1)} of ${m.cpuCores} cores busy` : "";
  return (
    summaryStats(stats, "cpuPercent", m.cpuPercent, esc(busy)) +
    bigChart(points, "cpuPercent", { range, node, max: 100, label: "CPU use" }) +
    `<dl class="facts mfacts">${[
      ["Cores", isNum(m.cpuCores) ? String(m.cpuCores) : ""],
      ["Load, 1 minute", isNum(m.load1) ? num(m.load1, 2) + (isNum(m.cpuCores) ? ` (${pct((m.load1 / m.cpuCores) * 100, 0)} of the cores)` : "") : ""],
      ["Clock", isNum(m.cpuFreqMhz) ? `${num(m.cpuFreqMhz / 1000, 2)} GHz${isNum(m.cpuMaxFreqMhz) ? ` of ${num(m.cpuMaxFreqMhz / 1000, 2)}` : ""}` : ""],
      ["Temperature", isNum(m.temperatureC) ? temp(m.temperatureC) : ""],
    ].filter(([, v]) => v).map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("")}</dl>` +
    related("Temperature over the same time", points, "temperatureC", range, node) +
    related("CPU clock over the same time", points, "cpuFreqPercent", range, node, 100) +
    programs(extra.processes, "cpu", m.cpuCores)
  );
}

function memoryBody(node, points, range, extra) {
  const m = node.metrics || {};
  const stats = rangeStats(points, "memoryPercent");
  const free = isNum(m.memoryTotalBytes) && isNum(m.memoryUsedBytes) ? m.memoryTotalBytes - m.memoryUsedBytes : null;
  return (
    summaryStats(stats, "memoryPercent", m.memoryPercent, esc(`${bytes(m.memoryUsedBytes)} of ${bytes(m.memoryTotalBytes)}`)) +
    bigChart(points, "memoryPercent", { range, node, max: 100, label: "Memory use" }) +
    `<dl class="facts mfacts"><dt>Used</dt><dd>${esc(bytes(m.memoryUsedBytes))}</dd><dt>Free</dt><dd>${esc(bytes(free))}</dd><dt>Total</dt><dd>${esc(bytes(m.memoryTotalBytes))}</dd>` +
    (stats && isNum(m.memoryTotalBytes) ? `<dt>Peak in range</dt><dd>${esc(`≈ ${bytes((stats.peak / 100) * m.memoryTotalBytes)}, ${when(stats.peakAt)}`)}</dd>` : "") +
    `</dl>` +
    programs(extra.processes, "memory", m.cpuCores)
  );
}

// How fast the disk filled over the range, and when it would be full at that pace.
export function diskTrend(stats, total, used) {
  if (!stats || !isNum(total) || total <= 0 || stats.seconds < 3600) return null;
  const change = ((stats.last - stats.first) / 100) * total;
  const perDay = (change / stats.seconds) * 86400;
  const daysToFull = perDay > 0 && isNum(used) ? (total - used) / perDay : null;
  return { change, perDay, daysToFull };
}

// Every file system of the node with its use now; only the main disk has a history.
export function diskList(node) {
  const disks = nodeDisks(node);
  if (disks.length < 2) return "";
  const rows = disks
    .map((d, i) => {
      const level = d.percent >= DISK_PROBLEM ? "problem" : d.percent >= DISK_WARN ? "warn" : "ok";
      const sub = [i === 0 ? "main disk" : "", d.fsType === "zfs" && d.device ? `ZFS pool ${d.device}` : d.fsType, `${bytes(d.usedBytes)} of ${bytes(d.totalBytes)}`]
        .filter(Boolean).join(" · ");
      return `<li class="svc-row level-${level}">${dot(level)}<span class="svc-name">${esc(d.mount)}<small>${esc(sub)}</small></span>` +
        `<span class="disk-use">${meter(d.percent, { warn: DISK_WARN, danger: DISK_PROBLEM })}<span class="num">${esc(pct(d.percent))}</span></span></li>`;
    })
    .join("");
  return section("File systems", `<ul class="svc-rows">${rows}</ul>`);
}

function diskBody(node, points, range) {
  const m = node.metrics || {};
  const stats = rangeStats(points, "diskPercent");
  const free = isNum(m.diskTotalBytes) && isNum(m.diskUsedBytes) ? m.diskTotalBytes - m.diskUsedBytes : null;
  const trend = diskTrend(stats, m.diskTotalBytes, m.diskUsedBytes);
  const signed = (v) => `${v >= 0 ? "+" : "−"}${bytes(Math.abs(v))}`;
  const facts = [
    ["Mount", m.diskMount || ""],
    ["Used", bytes(m.diskUsedBytes)],
    ["Free", bytes(free)],
    ["Size", bytes(m.diskTotalBytes)],
    trend ? ["Change in range", `${signed(trend.change)} over ${spanText(stats.seconds)}`] : null,
    trend && Math.abs(trend.perDay) >= 1024 ** 2 ? ["Pace", `${signed(trend.perDay)} a day`] : null,
    trend && isNum(trend.daysToFull) && trend.daysToFull < 3650 ? ["Full in", `about ${trend.daysToFull < 2 ? `${num(trend.daysToFull * 24, 0)} hours` : `${num(trend.daysToFull, 0)} days`} at this pace`] : null,
  ].filter((row) => row && row[1]);
  return (
    summaryStats(stats, "diskPercent", m.diskPercent, esc(`${bytes(m.diskUsedBytes)} of ${bytes(m.diskTotalBytes)}`)) +
    bigChart(points, "diskPercent", { range, node, max: 100, label: "Disk use", marks: [{ value: 80, label: "80%", level: "warn" }, { value: 90, label: "90%", level: "problem" }] }) +
    `<dl class="facts mfacts">${facts.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("")}</dl>` +
    diskList(node) +
    `<p class="muted-note">The chart is the node's main data volume. The pace is a straight line through the range, so a longer range gives a steadier estimate.</p>`
  );
}

function networkBody(node, points, range) {
  const m = node.metrics || {};
  const rx = rangeStats(points, "networkRxBytesPerSec");
  const tx = rangeStats(points, "networkTxBytesPerSec");
  const moved = (s) => (s && s.seconds ? `≈ ${bytes(s.average * s.seconds)}` : "—");
  return (
    `<div class="stats detail-stats mstats">` +
    stat("In now", rate(m.networkRxBytesPerSec), rx ? esc(`average ${rate(rx.average)}`) : "") +
    stat("Out now", rate(m.networkTxBytesPerSec), tx ? esc(`average ${rate(tx.average)}`) : "") +
    stat("Peak in", rx ? rate(rx.peak) : "—", rx ? esc(when(rx.peakAt)) : "") +
    stat("Peak out", tx ? rate(tx.peak) : "—", tx ? esc(when(tx.peakAt)) : "") +
    `</div>` +
    section("In", bigChart(points, "networkRxBytesPerSec", { range, node, label: "Network in" })) +
    section("Out", bigChart(points, "networkTxBytesPerSec", { range, node, height: 110, label: "Network out" })) +
    `<dl class="facts mfacts">` +
    (m.networkInterface ? `<dt>Interface</dt><dd>${esc(m.networkInterface)}</dd>` : "") +
    `<dt>Received in range</dt><dd>${esc(moved(rx))}</dd><dt>Sent in range</dt><dd>${esc(moved(tx))}</dd></dl>` +
    `<p class="muted-note">Amounts are the average rate times the time shown, so they are estimates.</p>`
  );
}

function temperatureBody(node, points, range) {
  const m = node.metrics || {};
  const stats = rangeStats(points, "temperatureC");
  const level = temperatureLevel(m.temperatureC);
  return (
    summaryStats(stats, "temperatureC", m.temperatureC, `<span class="temp-${level}">${esc(m.temperatureLabel || "CPU")}</span>`) +
    bigChart(points, "temperatureC", {
      range, node, label: "Temperature",
      marks: [{ value: TEMPERATURE_WARM, label: `warm ${temp(TEMPERATURE_WARM)}`, level: "warn" }, { value: TEMPERATURE_WARN, label: `hot ${temp(TEMPERATURE_WARN)}`, level: "problem" }],
    }) +
    related("CPU use over the same time", points, "cpuPercent", range, node, 100) +
    related("CPU clock over the same time", points, "cpuFreqPercent", range, node, 100) +
    `<p class="muted-note">The hottest sensor the node reports${m.temperatureLabel ? ` (${esc(m.temperatureLabel)})` : ""}. LabMon marks ${esc(temp(TEMPERATURE_WARM))} as warm and ${esc(temp(TEMPERATURE_WARN))} as hot.</p>`
  );
}

function throttleBody(node, points, range) {
  const m = node.metrics || {};
  const events = rangeStats(points, "throttleEvents");
  const seconds = rangeStats(points, "throttledSeconds");
  return (
    `<div class="stats detail-stats mstats">` +
    stat("In range", events ? num(events.sum) : "0", "throttle events") +
    stat("Time throttled", seconds ? `${num(seconds.sum, 1)} s` : "—", "in range") +
    stat("Since boot", isNum(m.throttleCount) ? num(m.throttleCount) : "—", "events") +
    stat("Clock now", isNum(m.cpuFreqPercent) ? pct(m.cpuFreqPercent, 0) : "—", isNum(m.cpuFreqMhz) ? esc(`${num(m.cpuFreqMhz / 1000, 2)} GHz`) : "") +
    `</div>` +
    bigChart(points, "throttleEvents", { range, node, label: "Throttle events" }) +
    related("Temperature over the same time", points, "temperatureC", range, node) +
    related("CPU clock over the same time", points, "cpuFreqPercent", range, node, 100) +
    `<p class="muted-note">A throttle event is the CPU slowing itself down because it is too hot. ${isHourlyRange(range) ? "Each point adds up an hour." : "Each point counts one poll."}</p>`
  );
}

function clockBody(node, points, range) {
  const m = node.metrics || {};
  const stats = rangeStats(points, "cpuFreqPercent");
  const ghz = isNum(m.cpuFreqMhz) ? `${num(m.cpuFreqMhz / 1000, 2)} of ${num((m.cpuMaxFreqMhz || 0) / 1000, 2)} GHz` : "";
  return (
    summaryStats(stats, "cpuFreqPercent", m.cpuFreqPercent, esc(ghz)) +
    bigChart(points, "cpuFreqPercent", { range, node, max: 100, label: "CPU clock" }) +
    related("Temperature over the same time", points, "temperatureC", range, node) +
    related("CPU use over the same time", points, "cpuPercent", range, node, 100) +
    `<p class="muted-note">The clock as a share of the CPU's top speed. This CPU has no throttle counter, so a low clock under load while hot is the sign of throttling.</p>`
  );
}

const BODIES = { cpu: cpuBody, memory: memoryBody, disk: diskBody, network: networkBody, temperature: temperatureBody, throttle: throttleBody, clock: clockBody };

/**
 * The panel for one node's resource. extra: { points (for this range), range, processes,
 * loading, onNodePage }. Values from the live poll; history from /api/history.
 */
export function renderMetric(kind, node, extra = {}) {
  const spec = METRIC_KINDS[kind];
  if (!spec || !node) return `<div class="empty"><p class="empty-title">Nothing to show</p></div>`;
  const range = extra.range || "1h";
  const points = extra.points || [];
  const level = nodeLevel(node);
  const name = node.name || node.id;
  const toggle =
    `<div class="segmented wrap" role="group" aria-label="Range">` +
    METRIC_RANGES.map(([id, text]) => `<button type="button" data-metric-set-range="${id}" aria-pressed="${id === range}">${text}</button>`).join("") +
    `</div>`;
  const reachable = node.status === "online" || node.status === "stale";
  const loading = extra.loading && !points.length ? `<div class="loading" aria-busy="true">Loading ${esc(RANGE_WORDS[range] || range)}…</div>` : "";
  const links = [
    spec.total ? `<button type="button" class="btn ghost small" data-total="${spec.total}">Compare with other nodes</button>` : "",
    extra.onNodePage ? "" : `<a class="btn ghost small" href="#nodes/${encodeURIComponent(node.id)}">Open ${esc(name)}</a>`,
  ].filter(Boolean).join("");
  return (
    `<header class="detail-head">${dot(level)}<div><h2 id="detail-title">${esc(spec.title)} · ${esc(name)}</h2>` +
    `<p class="detail-sub">${esc(`${RANGE_WORDS[range] || range}${isHourlyRange(range) ? ", hourly averages" : ""}`)}${reachable ? "" : ` · <span class="text-problem">no data since ${esc(dateTime(node.lastSuccess))}</span>`}</p></div></header>` +
    `<div class="mtoolbar">${toggle}</div>` +
    (loading || BODIES[kind](node, points, range, extra)) +
    (links ? `<div class="mlinks">${links}</div>` : "") +
    `<p class="muted-note">Hover or drag along a chart for exact values.${isHourlyRange(range) ? " The hub keeps every poll for 24 hours and hourly averages after that." : ""}</p>`
  );
}
