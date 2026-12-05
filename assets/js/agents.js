// Agents: what each coding agent on your machines is doing: those at work first, then those that need you.
// Fed by the agents' own hooks (integrations/hooks/labmon_agent_state.py); #agents/wall is the same page for a monitor.

import { esc } from "./format.js";

export const AGENT_STATES = {
  "needs-you": { label: "Needs you", level: "warn" },
  finished: { label: "Finished", level: "ok" },
  quiet: { label: "Quiet", level: "idle" },
  working: { label: "Working", level: "info" },
  seen: { label: "Seen", level: "idle" },
  idle: { label: "Idle", level: "idle" },
  ended: { label: "Ended", level: "idle" },
  gone: { label: "Gone", level: "idle" },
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

const folderName = (cwd) => String(cwd || "").replace(/\/+$/, "").split("/").pop() || "";
const shortPath = (cwd) => String(cwd || "").replace(/^\/(?:Users|home)\/[^/]+/, "~");

export function agentTitle(session, names) {
  return names[session.projectId] || folderName(session.cwd) || `Session ${String(session.session || "").slice(-6)}`;
}

function card(session, names, wall) {
  const meta = AGENT_STATES[session.state] || AGENT_STATES.idle;
  const long = forHowLong(session.sinceSeconds);
  const when = {
    "needs-you": `waiting for you for ${long}`, quiet: `no news for ${long}`, working: `working for ${long}`, idle: `idle for ${long}`,
    finished: `finished ${long} ago`, seen: `finished ${long} ago`, ended: `ended ${long} ago`, gone: `not heard from for ${long}`,
  }[session.state] || session.state;
  const project = names[session.projectId];
  return (
    `<article class="agent agent-${esc(session.state)}" data-agent-id="${esc(session.id)}">` +
    `<header class="agent-head"><span class="agent-state agent-state-${esc(meta.level)}">${esc(meta.label)}</span>` +
    `<span class="agent-for">${esc(when)}</span>` +
    `<span class="agent-tool">${esc(TOOLS[session.tool] || session.tool)}</span></header>` +
    `<h3 class="agent-title">${esc(agentTitle(session, names))}</h3>` +
    `<p class="agent-where"><span>${esc(session.host)}</span>${session.cwd ? ` · <code>${esc(shortPath(session.cwd))}</code>` : ""}</p>` +
    (session.detail ? `<p class="agent-detail">${esc(session.detail)}</p>` : "") +
    (!wall && project ? `<div class="agent-actions"><a class="text-link" href="#projects/${encodeURIComponent(session.projectId)}" ` +
      `data-project-open="${esc(session.projectId)}" data-project-link>Project</a></div>` : "") +
    `</article>`
  );
}

function counts(summary) {
  const c = summary.counts || {};
  const n = (k) => (Array.isArray(k) ? k.reduce((s, x) => s + (c[x] || 0), 0) : c[k] || 0);
  return [["working", "Working", n(["working", "quiet"])], ["needs-you", "Need you", n("needs-you")], ["finished", "Finished", n("finished")],
    ["idle", "Idle", n(["idle", "seen"])]];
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
  const names = Object.fromEntries((data.projects || []).map((p) => [p.id, p.name]));
  const tally = `<div class="agent-tally">${counts(summary).map(([key, label, value]) =>
    `<div class="agent-count agent-count-${key}${value ? " has" : ""}"><strong>${value}</strong><span>${label}</span></div>`).join("")}</div>`;
  const head = wall
    ? `<header class="wall-head"><h1>Agents</h1>${tally}<div class="wall-meta"><span>Updated ${esc(now.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }))}</span>` +
      `${rateControl(refreshSeconds, refreshChoices)}<a class="text-link" href="#agents">Exit wall view</a></div></header>`
    : `<header class="page-head"><div><h1>Agents</h1><p class="lede">Your coding agents on every machine: those at work first, then those that need you. ` +
      `Each agent's hooks report its state; nothing of the conversation is sent.</p></div>` +
      `<div class="head-actions">${rateControl(refreshSeconds, refreshChoices)}<a class="btn" href="#agents/wall">Wall view</a></div></header>` + tally;
  if (!sessions.length) {
    return head + `<div class="empty"><p class="empty-title">No agents have reported yet</p><p>Install the agent hook for Claude Code or Codex ` +
      `(integrations/hooks/README.md in LabMon), then start a session. It shows up here within a second.</p></div>`;
  }
  const body = GROUPS.map(([key, title, states]) => {
    const list = sessions.filter((s) => states.includes(s.state));
    if (!list.length) return "";
    return `<section class="agent-group agent-group-${key}"><h2 class="group-title">${esc(title)} <span class="count">${list.length}</span></h2>` +
      `<div class="agent-grid">${list.map((s) => card(s, names, wall)).join("")}</div></section>`;
  }).join("");
  return head + body;
}

// For the nav badge, the tab title and Home's Needs attention.
export function agentsNeedingYou(data) {
  return ((data.agents || {}).sessions || []).filter((s) => s.state === "needs-you");
}
