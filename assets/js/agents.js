// Agents: what each coding agent on your machines is doing: those at work first, then those that need you.
// Fed by the agents' own hooks (integrations/hooks/labmon_agent_state.py); #agents/wall is the same page for a monitor.

import { esc } from "./format.js";
import { pill, meter } from "./ui.js";

export const AGENT_STATES = {
  working: { label: "Working", level: "info" },
  quiet: { label: "Quiet", level: "warn" },
  "needs-you": { label: "Needs you", level: "warn" },
  finished: { label: "Finished", level: "ok" },
  seen: { label: "Finished", level: "neutral" },
  idle: { label: "Idle", level: "neutral" },
  ended: { label: "Ended", level: "muted" },
  gone: { label: "Gone", level: "muted" },
};
const GROUPS = [
  ["working", "Working", ["working", "quiet"]],
  ["needs-you", "Needs you", ["needs-you"]],
  ["finished", "Finished", ["finished"]],
  ["idle", "Idle", ["idle", "seen"]],
  ["ended", "Recently ended", ["ended", "gone"]],
];
const TOOLS = { claude: "Claude Code", codex: "Codex", other: "Agent" };

export function forHowLong(seconds) {
  const s = Math.max(0, Math.round(seconds || 0));
  if (s < 60) return "under a minute";
  const m = Math.round(s / 60);
  if (m < 60) return `${m} min`;
  const h = Math.floor(m / 60);
  return h < 48 ? `${h} h${m % 60 ? ` ${m % 60} min` : ""}` : `${Math.round(h / 24)} days`;
}

// A running clock for a turn: 4:07, 1:02:09.
export function clock(seconds) {
  const s = Math.max(0, Math.round(seconds || 0));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60;
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}` : `${m}:${String(r).padStart(2, "0")}`;
}

export function tokens(n) {
  if (typeof n !== "number" || !Number.isFinite(n)) return "—";
  if (n < 1000) return String(n);
  if (n < 1e6) return `${Math.round(n / 1000)}k`;
  return `${(n / 1e6).toFixed(n < 1e7 ? 2 : 1).replace(/\.?0+$/, "")}M`;
}

// "claude-opus-5-5" reads as "opus 5.5"; Codex names are short already.
export const modelName = (model) => String(model || "").replace(/^claude-/, "").replace(/-(\d+)-(\d+)(?:-\d{8})?$/, " $1.$2") || "—";

const folderName = (cwd) => String(cwd || "").replace(/\/+$/, "").split("/").pop() || "";
// Home as ~, and a long path as its last two folders: the part that tells repositories apart.
export function shortPath(cwd) {
  const path = String(cwd || "").replace(/^\/(?:Users|home)\/[^/]+/, "~");
  if (path.length <= 44) return path;
  const parts = path.split("/").filter(Boolean);
  return "…/" + parts.slice(-2).join("/");
}

export function agentTitle(session, names) {
  return names[session.projectId] || folderName(session.cwd) || `Session ${String(session.session || "").slice(-6)}`;
}

// The last hour as a strip: each state a coloured stretch, now at the right.
function strip(session, span, wall) {
  const segments = (session.timeline || []).map(([state, from, to]) => {
    const left = Math.max(0, 100 - (from / span) * 100), right = Math.max(0, 100 - (to / span) * 100);
    const meta = AGENT_STATES[state] || AGENT_STATES.idle;
    return `<span class="seg seg-${esc(state)}" style="left:${left.toFixed(2)}%;width:${Math.max(0.4, right - left).toFixed(2)}%" ` +
      `title="${esc(`${meta.label}: ${forHowLong(from)} ago to ${to ? forHowLong(to) + " ago" : "now"}`)}"></span>`;
  }).join("");
  return `<div class="agent-strip${wall ? " is-wall" : ""}" role="img" aria-label="What this agent did in the last hour">${segments}</div>` +
    `<div class="agent-axis"><span>${Math.round(span / 60)} min ago</span><span>now</span></div>`;
}

function figures(session) {
  const s = session.stats || {};
  const ctx = typeof s.contextTokens === "number" ? s.contextTokens : null;
  const share = ctx !== null && s.contextWindow ? Math.round((ctx / s.contextWindow) * 100) : null;
  const cells = [
    ["Model", modelName(s.model), null, s.effort],
    ["Turns", String(session.turns || 0)],
    ["Tools", s.tools ? String(s.tools) : "—"],
    ["Context", ctx === null ? "—" : tokens(ctx) + (share !== null ? ` · ${share}%` : ""), share],
  ];
  return `<dl class="agent-kv">${cells.map(([label, value, pct, note]) =>
    `<div><dt>${label}</dt><dd title="${esc(value)}">${esc(value)}</dd>${note ? `<small>${esc(note)} effort</small>` : ""}` +
    `${pct !== undefined && pct !== null ? meter(pct, { warn: 70, danger: 85 }) : ""}</div>`).join("")}</dl>`;
}

function headline(session) {
  if ((session.state === "working" || session.state === "needs-you") && session.turnSeconds !== null && session.turnSeconds !== undefined) {
    return `<span class="agent-clock">${clock(session.turnSeconds)}</span><span class="agent-note">${session.state === "needs-you" ? "waiting " + forHowLong(session.sinceSeconds) : "this turn"}</span>`;
  }
  const phrase = {
    "needs-you": `waiting ${forHowLong(session.sinceSeconds)}`, quiet: `no news for ${forHowLong(session.lastEventSeconds ?? session.sinceSeconds)}`,
    working: `for ${forHowLong(session.sinceSeconds)}`, finished: `${forHowLong(session.sinceSeconds)} ago`, seen: `${forHowLong(session.sinceSeconds)} ago`,
    idle: `for ${forHowLong(session.sinceSeconds)}`, ended: `${forHowLong(session.sinceSeconds)} ago`, gone: `silent for ${forHowLong(session.sinceSeconds)}`,
  }[session.state] || "";
  return `<span class="agent-note">${esc(phrase)}</span>`;
}

function lastLine(session) {
  const s = session.stats || {};
  if (session.state === "needs-you" && session.detail) return `<p class="agent-ask">${esc(session.detail)}</p>`;
  if ((session.state === "finished" || session.state === "seen") && session.detail) {
    const took = session.lastTurnSeconds ? `<span class="agent-took">turn took ${esc(clock(session.lastTurnSeconds))}</span>` : "";
    return `<p class="agent-said">${esc(session.detail)}</p>${took}`;
  }
  if ((session.state === "working" || session.state === "quiet") && s.lastTool) {
    return `<p class="agent-doing"><span>Last tool</span> ${esc(s.lastTool)} · ${esc(forHowLong(session.lastEventSeconds))} ago</p>`;
  }
  return "";
}

function card(session, names, span, wall) {
  const meta = AGENT_STATES[session.state] || AGENT_STATES.idle;
  const s = session.stats || {};
  const project = names[session.projectId];
  const branch = s.branch ? `<span class="agent-branch" title="Git branch${s.changedFiles ? ` and ${s.changedFiles} changed file${s.changedFiles === 1 ? "" : "s"}` : ""}">` +
    `${esc(s.branch)}${s.changedFiles ? ` <em>±${esc(s.changedFiles)}</em>` : ""}</span>` : "";
  return (
    `<article class="agent agent-${esc(session.state)}" data-agent-id="${esc(session.id)}">` +
    `<header class="agent-top">${pill(meta.level, meta.label)}${headline(session)}<span class="agent-src">${esc(TOOLS[session.tool] || session.tool)}</span></header>` +
    `<div class="agent-id"><h3 class="agent-title">${esc(agentTitle(session, names))}</h3>${branch}</div>` +
    `<p class="agent-where"><span class="agent-host">${esc(session.host)}</span>${session.cwd ? `<code>${esc(shortPath(session.cwd))}</code>` : ""}</p>` +
    strip(session, span, wall) + figures(session) + lastLine(session) +
    (!wall && project ? `<a class="agent-project text-link" href="#projects/${encodeURIComponent(session.projectId)}" data-project-open="${esc(session.projectId)}" data-project-link>Project</a>` : "") +
    `</article>`
  );
}

function tiles(summary) {
  const c = summary.counts || {};
  const sessions = summary.sessions || [];
  const working = (c.working || 0) + (c.quiet || 0);
  const finished = sessions.filter((s) => s.state === "finished");
  const tile = (key, label, value, sub, alert = false) =>
    `<div class="stat agent-stat agent-stat-${key}${alert ? " is-alert" : ""}${value ? " has" : ""}"><span class="stat-label">${label}</span>` +
    `<strong class="num">${esc(value)}</strong><small>${esc(sub)}</small></div>`;
  return `<div class="stats agent-stats">` +
    tile("working", "Working", working, working ? `on ${summary.workingMachines || 1} machine${summary.workingMachines === 1 ? "" : "s"}` : "none right now") +
    tile("needs-you", "Need you", c["needs-you"] || 0, summary.longestWaitSeconds ? `longest waiting ${forHowLong(summary.longestWaitSeconds)}` : "nobody is waiting", (c["needs-you"] || 0) > 0) +
    tile("finished", "Finished", finished.length, finished.length ? `latest ${forHowLong(Math.min(...finished.map((s) => s.sinceSeconds)))} ago` : "none since the last prompt") +
    tile("activity", "Turns", summary.turns || 0, `${summary.toolCalls || 0} tool calls · ${summary.machines || 0} machine${summary.machines === 1 ? "" : "s"}`) +
    `</div>`;
}

// How often this page looks for news, set in this browser (prefs.agentsRefreshSeconds).
function rateControl(seconds, choices) {
  if (!choices.length) return "";
  return `<label class="agent-rate">Updates every <select id="agents-rate" data-agents-rate aria-label="How often the Agents page updates">` +
    choices.map((s) => `<option value="${s}"${s === seconds ? " selected" : ""}>${s} s</option>`).join("") + `</select></label>`;
}

export function renderAgents(data, { wall = false, now = new Date(), refreshSeconds = 5, refreshChoices = [] } = {}) {
  const summary = data.agents || { sessions: [], counts: {} };
  const sessions = summary.sessions || [];
  const span = summary.timelineSeconds || 3600;
  const names = Object.fromEntries((data.projects || []).map((p) => [p.id, p.name]));
  const head = wall
    ? `<header class="wall-head"><div class="wall-title"><h1>Agents</h1><span class="wall-time">${esc(now.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }))}</span></div>` +
      `<div class="wall-meta">${rateControl(refreshSeconds, refreshChoices)}<a class="text-link" href="#agents">Exit wall view</a></div></header>` + tiles(summary)
    : `<header class="page-head"><div><h1>Agents</h1><p class="lede">Your coding agents on every machine: those at work first, then those that need you. ` +
      `Each agent's hooks report its state and a few numbers; nothing of the conversation is sent.</p></div>` +
      `<div class="head-actions">${rateControl(refreshSeconds, refreshChoices)}<a class="btn" href="#agents/wall">Wall view</a></div></header>` + tiles(summary);
  if (!sessions.length) {
    return head + `<div class="empty"><p class="empty-title">No agents have reported yet</p><p>Install the agent hook for Claude Code or Codex ` +
      `(integrations/hooks/README.md in LabMon), then start a session. It shows up here within a second.</p></div>`;
  }
  const body = GROUPS.map(([key, title, states]) => {
    const list = sessions.filter((s) => states.includes(s.state));
    if (!list.length) return "";
    return `<section class="agent-group agent-group-${key}"><div class="section-head"><h2 class="group-title">${esc(title)} <span class="count">${list.length}</span></h2></div>` +
      `<div class="agent-grid">${list.map((s) => card(s, names, span, wall)).join("")}</div></section>`;
  }).join("");
  return head + body;
}

// For the nav badge, the tab title and Home's Needs attention.
export function agentsNeedingYou(data) {
  return ((data.agents || {}).sessions || []).filter((s) => s.state === "needs-you");
}
