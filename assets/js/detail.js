// The detail panel for one service or container: how it has been, from what the hub observed.

import { esc, ago, dateTime, bytes, isNum, pct } from "./format.js";
import { dot, pill, empty, envLevel, lifeNote } from "./ui.js";
export { historyAttrs } from "./ui.js";
import { serviceLevel, serviceText } from "./health.js";

export function parseHistoryKey(value) {
  const [kind, node, ...rest] = String(value || "").split("|");
  return kind && node && rest.length ? { kind, node, name: rest.join("|") } : null;
}

export const historyUrl = ({ kind, node, name }) =>
  `/api/history/${encodeURIComponent(kind)}/${encodeURIComponent(node)}/${encodeURIComponent(name)}`;

const stat = (label, value, sub = "") =>
  `<div class="stat"><span class="stat-label">${esc(label)}</span><strong class="num">${esc(value)}</strong><small>${esc(sub)}</small></div>`;

// The last 7 days, one bar per hour: full when it ran the whole hour, empty when it never did.
export function hourStrip(hours, now = Date.now()) {
  if (!hours.length) return `<p class="muted-note">No hourly record yet.</p>`;
  // Always 168 slots, so a new item shows a short history at the right instead of one wide bar.
  const HOUR = 3600000;
  const last = Math.floor(now / HOUR) * HOUR;
  const byHour = new Map(hours.map((h) => [Math.floor(new Date(h.at).getTime() / HOUR) * HOUR, h]));
  const slots = Array.from({ length: 168 }, (_, i) => last - (167 - i) * HOUR).map((at) => byHour.get(at) || { at: new Date(at).toISOString(), ratio: null });
  hours = slots;
  const bars = hours
    .map((h) => {
      const level = h.ratio === null ? "none" : h.ratio >= 0.999 ? "ok" : h.ratio > 0 ? "warn" : "down";
      const height = h.ratio === null ? 8 : Math.max(8, Math.round(h.ratio * 100));
      return `<span class="hour hour-${level}" style="height:${height}%" title="${esc(`${dateTime(h.at)}: ${h.ratio === null ? "no data" : pct(h.ratio * 100)} running`)}"></span>`;
    })
    .join("");
  return `<div class="hour-strip" role="img" aria-label="Running time per hour over the last 7 days">${bars}</div>` +
    `<div class="hour-axis"><span>${esc(dateTime(hours[0].at))}</span><span>now</span></div>`;
}

export function renderDetail(record) {
  if (!record) return `<div class="loading" aria-busy="true">Loading…</div>`;
  if (record.error) return empty("No history", record.error);
  const service = record.kind === "service";
  const current = record.current;
  const level = !current ? "unknown" : service ? serviceLevel(current) : envLevel(current);
  const stateText = !current ? "Not reported now" : service ? serviceText(current) : current.state || "Unknown";
  const running = level === "ok";
  const life = lifeNote(record, running);
  const up = record.uptime || {};
  const uptimeText = (key) => (isNum(up[key]) ? pct(up[key], up[key] % 1 ? 1 : 0) : "—");
  const facts = [
    ["Node", `<a class="chip" href="#nodes/${encodeURIComponent(record.node)}">${esc(record.nodeName)}</a>`],
    ["Kind", esc(service ? "Service" : `Container or VM${current?.kind ? " · " + current.kind : ""}`)],
    current?.subState && current.subState !== "running" ? ["Detail", esc(current.subState)] : null,
    current && isNum(current.memoryBytes) ? ["Memory", esc(bytes(current.memoryBytes) + (current.memoryLimit ? " of " + current.memoryLimit : ""))] : null,
    current?.url ? ["Opens", `<a class="text-link" href="${esc(current.url)}" target="_blank" rel="noopener noreferrer">${esc(current.url)}</a>`] : null,
    ["First seen", esc(record.firstSeen ? `${dateTime(record.firstSeen)} (${ago(record.firstSeen)})` : "—")],
    ["Last seen", esc(record.lastSeen ? ago(record.lastSeen) : "—")],
  ].filter(Boolean);
  const events = (record.events || [])
    .map((e) => `<li class="svc-row">${dot(e.running ? "ok" : /fail|crash|dead|error/i.test(e.state) ? "problem" : "idle")}<span class="svc-name">${esc(e.state)}<small>${esc(dateTime(e.at))}</small></span><span class="svc-state">${esc(ago(e.at))}</span></li>`)
    .join("");
  const projects = (record.projects || [])
    .map((p) => `<li class="svc-row">${dot("info")}<span class="svc-name"><a class="strong-link" href="#projects/${encodeURIComponent(p.id)}">${esc(p.name)}</a></span><span class="svc-state">${esc(p.status)}</span></li>`)
    .join("");
  const alerts = (record.alerts || [])
    .map((a) => `<li class="svc-row">${dot(a.resolvedAt ? "idle" : a.severity === "problem" ? "problem" : "warn")}<span class="svc-name">${esc(a.text)}<small>${esc(a.resolvedAt ? `resolved ${ago(a.resolvedAt)}` : a.firedAt ? `firing since ${ago(a.firedAt)}` : `waiting since ${ago(a.since)}`)}</small></span></li>`)
    .join("");
  return (
    `<header class="detail-head">${dot(level)}<div><h2 id="detail-title">${esc(record.name)}</h2><p>${pill(level, stateText)}${life.text ? `<span class="detail-since">${esc(life.text)}</span>` : ""}</p></div></header>` +
    `<div class="stats detail-stats">` +
    stat("Uptime 24h", uptimeText("24h"), "of the hours observed") +
    stat("Uptime 7 days", uptimeText("7d"), "of the hours observed") +
    stat("Uptime 30 days", uptimeText("30d"), "of the hours observed") +
    stat(running ? "Running" : "Last ran", running ? life.text.replace(/^for /, "") || "—" : record.lastRunningAt ? ago(record.lastRunningAt) : "never seen", record.stateSinceExact ? `since ${dateTime(record.stateSince)}` : "since tracking began") +
    `</div>` +
    `<section class="detail-section"><h3 class="sub-head">Last 7 days, by hour</h3>${hourStrip(record.hours || [])}</section>` +
    `<section class="detail-section"><h3 class="sub-head">Details</h3><dl class="facts drawer-facts">${facts.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${v}</dd>`).join("")}</dl></section>` +
    `<section class="detail-section"><h3 class="sub-head">State changes <span class="count">${(record.events || []).length}</span></h3>` +
    (events ? `<ul class="svc-rows">${events}</ul>` : `<p class="muted-note">No changes recorded yet.</p>`) + `</section>` +
    (projects ? `<section class="detail-section"><h3 class="sub-head">Projects that depend on it</h3><ul class="svc-rows">${projects}</ul></section>` : "") +
    (alerts ? `<section class="detail-section"><h3 class="sub-head">Alerts</h3><ul class="svc-rows">${alerts}</ul></section>` : "") +
    `<p class="muted-note">From what the hub observed every poll${record.firstSeen ? `, starting ${esc(dateTime(record.firstSeen))}` : ""}. LabMon only reads; it never starts or stops anything.</p>`
  );
}
