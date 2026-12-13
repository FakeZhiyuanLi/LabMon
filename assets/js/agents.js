// Agents: what each coding agent on your machines is doing: those at work first, then those that need you.
// Fed by the agents' own hooks (integrations/hooks/labmon_agent_state.py); #agents/wall is the same page for a monitor.

import { esc } from "./format.js";
import { pill, meter, dot, empty } from "./ui.js";

export const AGENT_STATES = {
  working: { label: "Working", level: "info" },
  quiet: { label: "Quiet", level: "warn" },
  background: { label: "Background", level: "info" },
  "needs-you": { label: "Needs you", level: "warn" },
  finished: { label: "Finished", level: "ok" },
  seen: { label: "Finished", level: "neutral" },
  idle: { label: "Idle", level: "neutral" },
  ended: { label: "Ended", level: "muted" },
  gone: { label: "Gone", level: "muted" },
};
const GROUPS = [
  ["working", "Working", ["working", "quiet", "background"]],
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

const timeOfDay = (date) => date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
// A moment as the time of day, with the date when it was not today.
function when(date, now) {
  return date.toDateString() === now.toDateString() ? timeOfDay(date) : `${date.toLocaleDateString([], { month: "short", day: "numeric" })} ${timeOfDay(date)}`;
}
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

// What one stretch was about, as short lines: the tools of a stretch of work, the question, the last message.
export function stretchLines(state, info = {}) {
  const lines = [];
  if (state === "working" || state === "quiet") {
    const names = (info.toolNames || []).join(", ");
    if (typeof info.tools === "number") lines.push(info.tools ? `${plural(info.tools, "tool call")}${names ? ": " + names : ""}` : "Thinking, no tool calls");
    else if (names) lines.push(`Tools: ${names}`);
  }
  if (state === "background") lines.push("Turn ended, waiting on a background command");
  if (info.detail) lines.push(info.detail);
  return lines;
}

// The hover card of one stretch: its state and turn, when, for how long, and what it was about. Lines are split on "\n".
export function stretchTip([state, from, to, info = {}], now = new Date()) {
  const meta = AGENT_STATES[state] || AGENT_STATES.idle;
  const began = new Date(now.getTime() - from * 1000);
  const ended = to ? when(new Date(now.getTime() - to * 1000), now) : "now";
  return [
    `${meta.label}${info.turn ? ` · turn ${info.turn}` : ""}`,
    `${when(began, now)} – ${ended} · ${forHowLong(from - to)}`,
    ...stretchLines(state, info).map((line) => (line.length > 160 ? line.slice(0, 159) + "…" : line)),
  ].join("\n");
}

// What the agent did as a strip: each state a coloured stretch, now at the right. Hovering a stretch shows its card (app.js).
// It starts at the agent's first recorded action, or at the window's start when that is older (the hub cuts it there),
// so there is no blank space before it; at least a minute wide.
function strip(session, window, wall, now) {
  const timeline = session.timeline || [];
  const span = Math.min(window, Math.max(60, ...timeline.map(([, from]) => from)));
  const segments = timeline.map((segment) => {
    const [state, from, to] = segment;
    const left = Math.max(0, 100 - (from / span) * 100), right = Math.max(0, 100 - (to / span) * 100);
    return `<span class="seg seg-${esc(state)}" style="left:${left.toFixed(2)}%;width:${Math.max(0.4, right - left).toFixed(2)}%" ` +
      `data-tip="${esc(stretchTip(segment, now))}"></span>`;
  }).join("");
  return `<div class="agent-timeline" data-agent-strip><div class="agent-strip${wall ? " is-wall" : ""}" role="img" aria-label="${esc(`What this agent did in the last ${forHowLong(span)}`)}">${segments}</div></div>` +
    `<div class="agent-axis"><span>${esc(forHowLong(span))} ago</span><span>now</span></div>`;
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
  if (["working", "needs-you", "background"].includes(session.state) && session.turnSeconds !== null && session.turnSeconds !== undefined) {
    const note = { "needs-you": "waiting " + forHowLong(session.sinceSeconds), background: `in the background ${forHowLong(session.sinceSeconds)}` }[session.state] || "this turn";
    return `<span class="agent-clock">${clock(session.turnSeconds)}</span><span class="agent-note">${esc(note)}</span>`;
  }
  const phrase = {
    "needs-you": `waiting ${forHowLong(session.sinceSeconds)}`, quiet: `no news for ${forHowLong(session.lastEventSeconds ?? session.sinceSeconds)}`,
    working: `for ${forHowLong(session.sinceSeconds)}`, background: `in the background ${forHowLong(session.sinceSeconds)}`, finished: `${forHowLong(session.sinceSeconds)} ago`, seen: `${forHowLong(session.sinceSeconds)} ago`,
    idle: `for ${forHowLong(session.sinceSeconds)}`, ended: `${forHowLong(session.sinceSeconds)} ago`, gone: `silent for ${forHowLong(session.sinceSeconds)}`,
  }[session.state] || "";
  return `<span class="agent-note">${esc(phrase)}</span>`;
}

function lastLine(session) {
  const s = session.stats || {};
  if (session.state === "needs-you" && session.detail) return `<p class="agent-ask">${esc(session.detail)}</p>`;
  if (session.state === "background") {
    const n = s.backgroundTasks || 0;
    return `<p class="agent-doing"><span>Waiting on</span> ${n ? esc(plural(n, "background command")) : "a background command"}; it picks up again when ${n > 1 ? "they finish" : "it finishes"}</p>` +
      (session.detail ? `<p class="agent-said">${esc(session.detail)}</p>` : "");
  }
  if ((session.state === "finished" || session.state === "seen") && session.detail) {
    const took = session.lastTurnSeconds ? `<span class="agent-took">turn took ${esc(clock(session.lastTurnSeconds))}</span>` : "";
    return `<p class="agent-said">${esc(session.detail)}</p>${took}`;
  }
  if ((session.state === "working" || session.state === "quiet") && s.lastTool) {
    return `<p class="agent-doing"><span>Last tool</span> ${esc(s.lastTool)} · ${esc(forHowLong(session.lastEventSeconds))} ago</p>`;
  }
  return "";
}

function card(session, names, span, wall, now) {
  const meta = AGENT_STATES[session.state] || AGENT_STATES.idle;
  const s = session.stats || {};
  const project = names[session.projectId];
  const branch = s.branch ? `<span class="agent-branch" title="Git branch${s.changedFiles ? ` and ${s.changedFiles} changed file${s.changedFiles === 1 ? "" : "s"}` : ""}">` +
    `${esc(s.branch)}${s.changedFiles ? ` <em>±${esc(s.changedFiles)}</em>` : ""}</span>` : "";
  return (
    `<article class="agent agent-${esc(session.state)}" data-agent-id="${esc(session.id)}" data-agent-open="${esc(session.id)}" tabindex="0" ` +
    `aria-label="${esc(`${agentTitle(session, names)} on ${session.host}: ${meta.label}. Open its details`)}">` +
    `<header class="agent-top">${pill(meta.level, meta.label)}${headline(session)}<span class="agent-src">${esc(TOOLS[session.tool] || session.tool)}</span></header>` +
    `<div class="agent-id"><h3 class="agent-title">${esc(agentTitle(session, names))}</h3>${branch}</div>` +
    `<p class="agent-where"><span class="agent-host">${esc(session.host)}</span>${session.cwd ? `<code>${esc(shortPath(session.cwd))}</code>` : ""}</p>` +
    strip(session, span, wall, now) + figures(session) + lastLine(session) +
    (!wall && project ? `<a class="agent-project text-link" href="#projects/${encodeURIComponent(session.projectId)}" data-project-open="${esc(session.projectId)}" data-project-link>Project</a>` : "") +
    `</article>`
  );
}

function tiles(summary) {
  const c = summary.counts || {};
  const sessions = summary.sessions || [];
  const working = (c.working || 0) + (c.quiet || 0) + (c.background || 0);
  const finished = sessions.filter((s) => s.state === "finished");
  const tile = (key, label, value, sub, alert = false) =>
    `<div class="stat agent-stat agent-stat-${key}${alert ? " is-alert" : ""}${value ? " has" : ""}"><span class="stat-label">${label}</span>` +
    `<strong class="num">${esc(value)}</strong><small>${esc(sub)}</small></div>`;
  return `<div class="stats agent-stats">` +
    tile("working", "Working", working, working ? `on ${summary.workingMachines || 1} machine${summary.workingMachines === 1 ? "" : "s"}` +
      (c.background ? `, ${c.background} in the background` : "") : "none right now") +
    tile("needs-you", "Need you", c["needs-you"] || 0, summary.longestWaitSeconds ? `longest waiting ${forHowLong(summary.longestWaitSeconds)}` : "nobody is waiting", (c["needs-you"] || 0) > 0) +
    tile("finished", "Finished", finished.length, finished.length ? `latest ${forHowLong(Math.min(...finished.map((s) => s.sinceSeconds)))} ago` : "none since the last prompt") +
    tile("activity", "Turns", summary.turns || 0, `${summary.toolCalls || 0} tool calls · ${summary.machines || 0} machine${summary.machines === 1 ? "" : "s"}`) +
    `</div>`;
}

// How far back the page looks, set in this browser (prefs.agentsWindowSeconds).
function windowControl(seconds, choices) {
  if (!choices.length) return "";
  return `<label class="agent-rate">Last <select id="agents-window" data-agents-window aria-label="How far back the Agents page looks">` +
    choices.map(([s, text]) => `<option value="${s}"${s === seconds ? " selected" : ""}>${esc(text)}</option>`).join("") + `</select></label>`;
}

// How often this page looks for news, set in this browser (prefs.agentsRefreshSeconds).
function rateControl(seconds, choices) {
  if (!choices.length) return "";
  return `<label class="agent-rate">Updates every <select id="agents-rate" data-agents-rate aria-label="How often the Agents page updates">` +
    choices.map((s) => `<option value="${s}"${s === seconds ? " selected" : ""}>${s} s</option>`).join("") + `</select></label>`;
}

export function renderAgents(data, { wall = false, now = new Date(), refreshSeconds = 5, refreshChoices = [], windowSeconds = null, windowChoices = [] } = {}) {
  const summary = data.agents || { sessions: [], counts: {} };
  const sessions = summary.sessions || [];
  const span = summary.timelineSeconds || 3600;
  const names = Object.fromEntries((data.projects || []).map((p) => [p.id, p.name]));
  const head = wall
    ? `<header class="wall-head"><div class="wall-title"><h1>Agents</h1><span class="wall-time">${esc(now.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }))}</span></div>` +
      `<div class="wall-meta">${windowControl(windowSeconds, windowChoices)}${rateControl(refreshSeconds, refreshChoices)}<a class="text-link" href="#agents">Exit wall view</a></div></header>` + tiles(summary)
    : `<header class="page-head"><div><h1>Agents</h1><p class="lede">Your coding agents on every machine: those at work first, then those that need you. ` +
      `Each agent's hooks report its state and a few numbers; nothing of the conversation is sent.</p></div>` +
      `<div class="head-actions">${windowControl(windowSeconds, windowChoices)}${rateControl(refreshSeconds, refreshChoices)}<a class="btn" href="#agents/wall">Wall view</a></div></header>` + tiles(summary);
  if (!sessions.length && summary.windowSeconds) {
    return head + `<div class="empty"><p class="empty-title">No agents in the last ${esc(forHowLong(summary.windowSeconds))}</p>` +
      `<p>Choose a longer window above to see older sessions.</p></div>`;
  }
  if (!sessions.length) {
    return head + `<div class="empty"><p class="empty-title">No agents have reported yet</p><p>Install the agent hooks for Claude Code or Codex ` +
      `(<code>labmon hooks install</code> on the agent's machine; see docs/agent-hooks.md in LabMon), then start a session. It shows up here within a second.</p></div>`;
  }
  const body = GROUPS.map(([key, title, states]) => {
    // The most recent change first within each group.
    const list = sessions.filter((s) => states.includes(s.state)).sort((a, b) => (a.sinceSeconds ?? 0) - (b.sinceSeconds ?? 0));
    if (!list.length) return "";
    return `<section class="agent-group agent-group-${key}"><div class="section-head"><h2 class="group-title">${esc(title)} <span class="count">${list.length}</span></h2></div>` +
      `<div class="agent-grid">${list.map((s) => card(s, names, span, wall, now)).join("")}</div></section>`;
  }).join("");
  return head + body;
}

// For the nav badge, the tab title and Home's Needs attention.
export function agentsNeedingYou(data) {
  return ((data.agents || {}).sessions || []).filter((s) => s.state === "needs-you");
}

// The side panel of one agent: everything its hooks reported, the last hour and its history of state changes.
// `detail` is GET /api/agents/session/<id> ({session, events}) once loaded; until then the page's own copy shows.
export function renderAgentPanel(data, id, detail = null, { now = new Date(), loading = false } = {}) {
  const listed = ((data.agents || {}).sessions || []).find((s) => s.id === id);
  const session = listed || detail?.session;
  if (!session) return empty("Agent not found", "It ended more than two hours ago, or the hub has not heard from it for three days.");
  const names = Object.fromEntries((data.projects || []).map((p) => [p.id, p.name]));
  const meta = AGENT_STATES[session.state] || AGENT_STATES.idle;
  const s = session.stats || {};
  const span = (data.agents || {}).timelineSeconds || 3600;
  const ago = (seconds) => (seconds === null || seconds === undefined ? null : `${forHowLong(seconds)} ago`);
  const at = (seconds) => when(new Date(now.getTime() - seconds * 1000), now);
  const share = typeof s.contextTokens === "number" && s.contextWindow ? Math.round((s.contextTokens / s.contextWindow) * 100) : null;
  const facts = [
    ["Machine", session.host],
    ["Folder", session.cwd],
    ["Branch", s.branch ? `${s.branch}${s.changedFiles ? ` (${plural(s.changedFiles, "changed file")})` : ""}` : null],
    ["Model", s.model ? `${modelName(s.model)}${s.effort ? `, ${s.effort} effort` : ""}` : null],
    ["Context", typeof s.contextTokens === "number" ? `${tokens(s.contextTokens)} tokens${share !== null ? ` of ${tokens(s.contextWindow)} (${share}%)` : ""}` : null],
    ["Tokens used", typeof s.tokensUsed === "number" ? tokens(s.tokensUsed) : null],
    ["Turns", String(session.turns || 0)],
    ["This turn", session.turnSeconds !== null && session.turnSeconds !== undefined ? clock(session.turnSeconds) : null],
    ["Last turn took", session.lastTurnSeconds ? clock(session.lastTurnSeconds) : null],
    ["Background", session.state === "background" ? (s.backgroundTasks ? plural(s.backgroundTasks, "command") + " still running" : "a command still running") : null],
    ["Tool calls", s.tools ? `${s.tools}${s.lastTool ? `, last ${s.lastTool}` : ""}` : null],
    ["In this state", `since ${at(session.sinceSeconds)} (${forHowLong(session.sinceSeconds)})`],
    ["Last heard", ago(session.lastEventSeconds)],
    ["Started", session.ageSeconds !== undefined ? `${at(session.ageSeconds)} (${forHowLong(session.ageSeconds)} ago)` : null],
    ["Session", session.session],
  ].filter(([, v]) => v !== null && v !== undefined && v !== "");
  const project = names[session.projectId];
  const said = session.detail
    ? `<div class="callout ${session.state === "needs-you" ? "callout-warn" : "callout-info"}"><strong>${session.state === "needs-you" ? "Asks:" : "Said:"}</strong> ${esc(session.detail)}</div>`
    : "";
  const events = detail?.events || [];
  const rows = events.slice(0, 80).map((e) => {
    const m = AGENT_STATES[e.state] || AGENT_STATES.idle;
    const lines = stretchLines(e.state, e);
    return `<li class="agent-event">${dot(m.level)}<div class="agent-event-body"><div class="agent-event-head"><strong>${esc(m.label)}</strong>` +
      `${e.turn ? `<span>turn ${esc(e.turn)}</span>` : ""}<span>${esc(forHowLong(e.seconds))}</span>` +
      `<time datetime="${esc(e.at)}">${esc(at(e.secondsAgo))}</time></div>` +
      lines.map((line) => `<p>${esc(line)}</p>`).join("") + `</div></li>`;
  }).join("");
  const history = loading && !events.length
    ? `<p class="muted-note">Loading…</p>`
    : rows ? `<ol class="agent-events">${rows}</ol>${events.length > 80 ? `<p class="muted-note">${events.length - 80} older changes not shown.</p>` : ""}`
    : `<p class="muted-note">No state changes kept.</p>`;
  const section = (title, body, count = null) =>
    `<section class="detail-section"><div class="detail-section-head"><h3 class="sub-head">${esc(title)}${count !== null ? ` <span class="count">${count}</span>` : ""}</h3></div>${body}</section>`;
  return (
    `<header class="detail-head"><div><h2 id="detail-title">${esc(agentTitle(session, names))}</h2>` +
    `<p>${pill(meta.level, meta.label)}<span class="agent-src">${esc(TOOLS[session.tool] || session.tool)}</span>` +
    `${project ? `<a class="text-link" href="#projects/${encodeURIComponent(session.projectId)}">${esc(project)}</a>` : ""}</p></div></header>` +
    said +
    section("Activity", strip(session, span, false, now)) +
    section("Details", `<dl class="facts drawer-facts">${facts.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("")}</dl>`) +
    section("History", history, events.length || null)
  );
}
