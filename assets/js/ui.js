// Small HTML building blocks shared by the views. Every value is escaped.

import { esc, isNum, label, safeURL, hostOf, bytes, shortAge, ago, dateTime } from "./format.js";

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

// How a sparkline's hover readout formats each metric.
export const SPARK_FORMATS = {
  cpuPercent: "pct", memoryPercent: "pct", diskPercent: "pct", cpuFreqPercent: "pct",
  networkRxBytesPerSec: "rate", networkTxBytesPerSec: "rate", temperatureC: "temp", throttleEvents: "count", throttledSeconds: "count",
};

// A 2px line over a soft gradient. The wrapper carries the values and times so hovering shows a readout.
export function sparkline(points, key, { height = 44, max = null } = {}) {
  const kept = points.filter((p) => isNum(p[key]));
  const values = kept.map((p) => p[key]);
  if (values.length < 2) return `<div class="spark-empty">Collecting history…</div>`;
  const top = max ?? Math.max(...values, 1);
  const width = 300;
  const step = width / (values.length - 1);
  const y = (v) => (height - 2 - (Math.min(v, top) / top) * (height - 4)).toFixed(1);
  const line = values.map((v, i) => `${i ? "L" : "M"}${(i * step).toFixed(1)},${y(v)}`).join("");
  const area = `${line}L${width},${height}L0,${height}Z`;
  const times = kept.map((p) => Math.round(Date.parse(p.at) / 1000) || 0);
  return (
    `<div class="spark-wrap" data-spark-format="${SPARK_FORMATS[key] || "num"}" data-values="${values.map((v) => Math.round(v * 100) / 100).join(",")}" data-times="${times.join(",")}">` +
    `<svg class="spark" viewBox="0 0 ${width} ${height}" preserveAspectRatio="none" aria-hidden="true" style="height:${height}px">` +
    `<path class="spark-area" d="${area}" fill="url(#spark-fill)"/><path class="spark-line" d="${line}"/></svg>` +
    `<span class="spark-cursor" hidden></span><span class="spark-tip" role="tooltip" hidden></span></div>`
  );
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
