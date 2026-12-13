// Projects: where each thing runs, how to open it, and what's next.

import { projectCards } from "./catalog.js";
import { esc, label, ago, shortDate, isOverdue, isNum, daysSince, dateTime } from "./format.js";
import { dot, projectPill, linkButtons, placeChip, empty, sectionHead, NON_NODE_LABELS, historyAttrs } from "./ui.js";
import { serviceLevel, serviceText } from "./health.js";
import { collapseRepeats, repeatBadge, activityTag, activityText, isWritten, who } from "./activity.js";

const GROUPS = [
  ["active", "Live"],
  ["review", "In review"],
  ["blocked", "Blocked"],
  ["planned", "Planned"],
  ["paused", "Paused"],
  ["done", "Done"],
  ["archived", "Archived"],
];

// Quiet after lifecycle.quiet_days without activity; worth archiving (sunset) after lifecycle.sunset_days.
export function quietness(p, rules) {
  if (p.status === "archived" || p.status === "done") return null;
  const days = daysSince(p.lastActivityAt);
  if (days === null) return null;
  if (days >= (rules?.sunset_days ?? 90)) return { level: "warn", text: "Sunset?", days: Math.floor(days) };
  if (days >= (rules?.quiet_days ?? 30)) return { level: "neutral", text: "Quiet", days: Math.floor(days) };
  return null;
}
// An entry in a project's feed: notes and handoffs as a summary with their full text one click away.
const feedItem = (a) =>
  `<li${isWritten(a) ? ' class="is-written"' : ""}><div class="feed-text">${activityTag(a)}${activityText(a)}${repeatBadge(a)}</div>` +
  `<span class="feed-meta">${a.repeat > 1 ? "latest " : ""}${esc(ago(a.createdAt))}${a.author ? ` · by ${esc(who(a.author))}` : ""}</span></li>`;

// Where the project's work happens: agents starting in one of these read its context (project_context).
const workspacesList = (p) =>
  (p.workspaces || []).length
    ? `<h3 class="sub-head">Where the work happens</h3><ul class="ws-list">${p.workspaces.map((w) => `<li><code>${esc(w)}</code></li>`).join("")}</ul>`
    : "";

function latestHandoff(p, activity) {
  const h = activity.find((a) => a.projectId === p.id && a.kind === "handoff");
  if (!h) return "";
  return `<div class="handoff"><p class="handoff-head"><span class="tag tag-handoff">Latest handoff</span>` +
    `<span class="feed-meta">${esc(ago(h.createdAt))}${h.author ? ` · by ${esc(who(h.author))}` : ""}</span></p><p class="handoff-text">${esc(h.text)}</p></div>`;
}

const quietTag = (q) => (q ? ` <span class="tag ${q.level === "warn" ? "tag-warn" : "tag-muted"}" title="No activity for ${q.days} days">${esc(q.text)}</span>` : "");

export const defaultProjectFilters = () => ({ q: "", node: "all", status: "all" });

function matches(p, f) {
  if (f.node !== "all" && p.node !== f.node) return false;
  if (f.status !== "all" && p.status !== f.status) return false;
  if (!f.q) return true;
  const hay = [p.name, p.description, p.nextAction, p.owner, p.node, ...(p.links || []).map((l) => l.label + " " + l.url)]
    .join(" ")
    .toLowerCase();
  return hay.includes(f.q.toLowerCase());
}

function extras(p, tasks) {
  const bits = [];
  if (p.lastActivityAt) bits.push(`<span title="${esc(dateTime(p.lastActivityAt))}">Last activity ${esc(ago(p.lastActivityAt))}</span>`);
  const open = tasks.filter((t) => t.projectId === p.id && t.status !== "done").length;
  if (open) bits.push(`${open} open ${open === 1 ? "task" : "tasks"}`);
  if (p.priority === "high" || p.priority === "urgent") bits.push(`<span class="text-warn">${esc(label(p.priority))} priority</span>`);
  if (p.owner) bits.push(esc(p.owner));
  if (p.dueDate) bits.push(`<span class="${isOverdue(p.dueDate, p.status) ? "text-problem" : ""}">Due ${esc(shortDate(p.dueDate))}</span>`);
  if (isNum(p.progress)) bits.push(`${Math.round(p.progress)}% done`);
  return bits.length ? `<p class="row-meta">${bits.join(" · ")}</p>` : "";
}

function row(p, data) {
  return (
    `<article class="project-row${p.status === "archived" ? " is-archived" : ""}" data-project-open="${esc(p.id)}">` +
    `<div class="project-main"><div class="project-title"><a href="#projects/${encodeURIComponent(p.id)}" data-project-link>${esc(p.name)}</a>${placeChip(p.node, data.nodes || [])}${quietTag(quietness(p, data.lifecycle))}</div>` +
    (p.description ? `<p class="clamp">${esc(p.description)}</p>` : "") +
    (p.nextAction ? `<p class="next"><span>Next</span>${esc(p.nextAction)}</p>` : "") +
    extras(p, data.tasks || []) +
    `</div><div class="project-links">${linkButtons(p.links, { max: 3 })}</div></article>`
  );
}

function placeOptions(data, selected) {
  const ids = new Set((data.nodes || []).map((n) => n.id));
  for (const p of data.projects || []) ids.add(p.node);
  const name = (id) => (data.nodes || []).find((n) => n.id === id)?.name || NON_NODE_LABELS[id] || id;
  return (
    `<option value="all">All places</option>` +
    [...ids].map((id) => `<option value="${esc(id)}"${id === selected ? " selected" : ""}>${esc(name(id))}</option>`).join("")
  );
}

// Things that have been quiet past the sunset threshold: projects (with an Archive button), containers and services.
export function sunsetPanel(data) {
  const life = data.lifecycle;
  const list = life?.candidates || [];
  if (!list.length) return "";
  const rows = list
    .slice(0, 12)
    .map((c) => {
      const href = c.kind === "project" ? `#projects/${encodeURIComponent(c.id)}` : `#nodes/${encodeURIComponent(c.node)}`;
      const action = c.kind === "project" ? `<button type="button" class="btn small" data-action="archive-project" data-id="${esc(c.id)}">Archive</button>` : "";
      return (
        `<li class="svc-row level-idle">${dot("warn")}<span class="svc-name"><a class="strong-link" href="${href}">${esc(c.name)}</a><small>${esc(c.kind === "project" ? "Project" : c.kind === "environment" ? `Container on ${c.node}` : `Service on ${c.node}`)} · ${esc(c.reason)}</small></span>${action}</li>`
      );
    })
    .join("");
  return (
    `<section class="panel sunset-panel"><div class="section-head"><div><h2>Sunset candidates <span class="count">${list.length}</span></h2>` +
    `<p>Quiet for ${esc(life.sunset_days)} days or more. Archiving a project only changes its status; LabMon never stops anything on a node.</p></div>` +
    `<a class="text-link" href="#settings/config">Thresholds</a></div><ul class="svc-rows">${rows}</ul></section>`
  );
}

export function renderProjectList(data, filters) {
  const projects = data.projects || [];
  const shown = projects.filter((p) => matches(p, filters));
  const statusButtons = [["all", "All"], ...GROUPS]
    .map(([id, text]) => `<button type="button" data-filter-status="${id}" aria-pressed="${filters.status === id}">${esc(text)}</button>`)
    .join("");
  const toolbar =
    `<div class="toolbar"><label class="search"><span aria-hidden="true">⌕</span><input id="project-search" type="search" placeholder="Search projects, links, notes…" aria-label="Search projects" value="${esc(filters.q)}"></label>` +
    `<select id="project-node" aria-label="Filter by node">${placeOptions(data, filters.node)}</select>` +
    `<div class="segmented wrap" role="group" aria-label="Filter by status">${statusButtons}</div></div>`;
  const groups = GROUPS.map(([status, title]) => {
    const items = shown.filter((p) => p.status === status).sort((a, b) => a.name.localeCompare(b.name));
    if (!items.length) return "";
    return `<section class="group"><h2 class="group-title">${esc(title)} <span class="count">${items.length}</span></h2>${items.map((p) => row(p, data)).join("")}</section>`;
  }).join("");
  return (
    `<header class="page-head"><div><h1>Projects</h1><p class="lede">${projects.length} projects · ${projects.filter((p) => p.status === "active").length} live</p></div>` +
    `<button class="btn primary" type="button" data-action="new-project">New project</button></header>` +
    sunsetPanel(data) +
    toolbar +
    `<div id="project-results">${groups || empty("No projects match", "Try clearing the search or filters.", '<button class="btn" type="button" data-action="clear-project-filters">Clear filters</button>')}</div>`
  );
}

function taskList(project, tasks) {
  const mine = tasks.filter((t) => t.projectId === project.id);
  const action = `<button class="btn small" type="button" data-action="new-task" data-project="${esc(project.id)}">Add task</button>`;
  if (!mine.length) return `<section class="panel">${sectionHead("Tasks", { action })}${empty("No tasks for this project")}</section>`;
  const order = { in_progress: 0, review: 1, todo: 2, done: 3 };
  const rows = mine
    .sort((a, b) => order[a.status] - order[b.status])
    .map(
      (t) =>
        `<li><button class="task-line" type="button" data-action="edit-task" data-id="${esc(t.id)}">${dot(t.status === "done" ? "muted" : t.status === "todo" ? "neutral" : "info")}` +
        `<span class="${t.status === "done" ? "done-text" : ""}">${esc(t.title)}</span><small>${esc(label(t.status))}${t.dueDate ? " · due " + esc(shortDate(t.dueDate)) : ""}</small></button></li>`,
    )
    .join("");
  return `<section class="panel">${sectionHead("Tasks", { count: mine.length, action })}<ul class="task-lines">${rows}</ul></section>`;
}

function history(project, activity) {
  const mine = collapseRepeats(activity.filter((a) => a.projectId === project.id)).slice(0, 15);
  const action = `<button class="btn small" type="button" data-action="new-note" data-project="${esc(project.id)}">Add note</button>`;
  const body = mine.length
    ? `<ul class="feed">${mine.map((a) => feedItem(a)).join("")}</ul>`
    : empty("No notes or changes yet");
  return `<section class="panel">${sectionHead("Notes & history", { action })}${body}</section>`;
}

// The services a project depends on, with their live state from the nodes.
function linkedServices(p, nodes) {
  if (!(p.services || []).length) return "";
  const rows = p.services.map((ref) => {
    const [nodeId, ...rest] = ref.split("/");
    const name = rest.join("/");
    const node = nodes.find((n) => n.id === nodeId);
    const s = node && (node.services || []).find((x) => x.name === name);
    const level = !node || !s ? "unknown" : node.asleep ? "idle" : node.status === "offline" ? "problem" : serviceLevel(s);
    const state = !node ? "Node not found" : !s ? "Not in the node's service list" : node.asleep ? "Node asleep"
      : node.status === "offline" ? "Node unreachable" : serviceText(s);
    return `<li class="svc-row level-${level}"${s ? historyAttrs("service", nodeId, name) : ""}>${dot(level)}<span class="svc-name">${esc(name)}<small>${esc(node?.name || nodeId)}</small></span><span class="svc-state">${esc(state)}</span></li>`;
  });
  return `<h3 class="sub-head">Depends on</h3><ul class="svc-rows linked-services">${rows.join("")}</ul>`;
}

const projectFacts = (p) =>
  [
    ["Priority", p.priority && p.priority !== "medium" ? label(p.priority) : ""],
    ["Owner", p.owner],
    ["Due", p.dueDate ? shortDate(p.dueDate) : ""],
    ["Progress", isNum(p.progress) ? Math.round(p.progress) + "%" : ""],
    ["Last activity", p.lastActivityAt ? `${ago(p.lastActivityAt)} (${dateTime(p.lastActivityAt)})` : ""],
    ["Record updated", p.updatedAt ? ago(p.updatedAt) : ""],
  ].filter(([, v]) => v);

// The side panel a project card opens: everything on the project's page, without leaving the list.
export function renderProjectPanel(data, id) {
  const p = (data.projects || []).find((x) => x.id === id);
  if (!p) return empty("Project not found", "It may have been removed.");
  const q = quietness(p, data.lifecycle);
  const facts = projectFacts(p);
  const tasks = (data.tasks || []).filter((t) => t.projectId === p.id);
  const order = { in_progress: 0, review: 1, todo: 2, done: 3 };
  const open = tasks.filter((t) => t.status !== "done").sort((a, b) => order[a.status] - order[b.status]);
  const done = tasks.length - open.length;
  const notes = collapseRepeats((data.activity || []).filter((a) => a.projectId === p.id)).slice(0, 6);
  const section = (title, body, { count = null, action = "" } = {}) =>
    `<section class="detail-section"><div class="detail-section-head"><h3 class="sub-head">${esc(title)}${count !== null ? ` <span class="count">${count}</span>` : ""}</h3>${action}</div>${body}</section>`;
  const taskRows = open
    .map(
      (t) =>
        `<li><button class="task-line" type="button" data-action="edit-task" data-id="${esc(t.id)}">${dot(t.status === "todo" ? "neutral" : "info")}` +
        `<span>${esc(t.title)}</span><small>${esc(label(t.status))}${t.dueDate ? " · due " + esc(shortDate(t.dueDate)) : ""}</small></button></li>`,
    )
    .join("");
  const services = linkedServices(p, data.nodes || []);
  const cards = projectCards(data.catalog, p.id);
  return (
    `<header class="detail-head"><div><h2 id="detail-title">${esc(p.name)}</h2>` +
    `<p>${projectPill(p.status)}${placeChip(p.node, data.nodes || [])}${quietTag(q)}</p></div></header>` +
    ((p.links || []).length ? `<div class="detail-links">${linkButtons(p.links, { max: 12 })}</div>` : "") +
    (p.nextAction ? `<div class="callout callout-info"><strong>Next:</strong> ${esc(p.nextAction)}</div>` : "") +
    (q && q.level === "warn" ? `<div class="callout callout-warn">${dot("warn")}No activity for ${q.days} days. If it is finished or abandoned, archive it.</div>` : "") +
    latestHandoff(p, data.activity || []) +
    section("About", (p.description ? `<p class="prose">${esc(p.description)}</p>` : `<p class="muted-note">No description yet.</p>`) +
      (facts.length ? `<dl class="facts drawer-facts">${facts.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("")}</dl>` : "") +
      workspacesList(p)) +
    (services ? `<section class="detail-section">${services}</section>` : "") +
    (cards ? `<section class="detail-section">${cards}</section>` : "") +
    section(
      "Open tasks",
      (taskRows ? `<ul class="task-lines">${taskRows}</ul>` : `<p class="muted-note">No open tasks.</p>`) +
        (done ? `<p class="muted-note">${done} done.</p>` : ""),
      { count: open.length, action: `<button class="btn small" type="button" data-action="new-task" data-project="${esc(p.id)}">Add task</button>` },
    ) +
    section(
      "Notes & history",
      notes.length
        ? `<ul class="feed">${notes.map((a) => feedItem(a)).join("")}</ul>`
        : `<p class="muted-note">No notes or changes yet.</p>`,
      { action: `<button class="btn small" type="button" data-action="new-note" data-project="${esc(p.id)}">Add note</button>` },
    ) +
    `<div class="detail-actions"><a class="btn" href="#projects/${encodeURIComponent(p.id)}">Open project page</a>` +
    `<button class="btn" type="button" data-action="edit-project" data-id="${esc(p.id)}">Edit</button></div>`
  );
}

export function renderProjectDetail(data, id) {
  const p = (data.projects || []).find((x) => x.id === id);
  if (!p) return `<a class="back" href="#projects">← Projects</a>` + empty("Project not found", "It may have been removed.");
  const facts = projectFacts(p);
  const q = quietness(p, data.lifecycle);
  return (
    `<a class="back" href="#projects">← Projects</a>` +
    `<header class="page-head"><div><h1>${esc(p.name)} ${projectPill(p.status)}${quietTag(q)}</h1><p class="meta">Runs on ${placeChip(p.node, data.nodes || [])}</p></div>` +
    `<div class="head-actions">${p.status === "archived"
      ? `<button class="btn" type="button" data-action="restore-project" data-id="${esc(p.id)}">Restore</button>`
      : `<button class="btn ghost" type="button" data-action="archive-project" data-id="${esc(p.id)}">Archive</button>`}` +
    `<button class="btn" type="button" data-action="edit-project" data-id="${esc(p.id)}">Edit</button></div></header>` +
    (q && q.level === "warn" ? `<div class="callout callout-warn">${dot("warn")}No activity for ${q.days} days. If it is finished or abandoned, archive it; it stays here under Archived and can be restored.</div>` : "") +
    ((p.links || []).length ? `<div class="detail-links">${linkButtons(p.links, { max: 12 })}</div>` : "") +
    (p.nextAction ? `<div class="callout callout-info"><strong>Next:</strong> ${esc(p.nextAction)}</div>` : "") +
    latestHandoff(p, data.activity || []) +
    `<div class="split split-wide"><section class="panel">${sectionHead("About")}` +
    (p.description ? `<p class="prose">${esc(p.description)}</p>` : empty("No description", "", `<button class="btn small" type="button" data-action="edit-project" data-id="${esc(p.id)}">Add one</button>`)) +
    `<dl class="facts">${facts.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("")}</dl>` +
    workspacesList(p) +
    linkedServices(p, data.nodes || []) +
    projectCards(data.catalog, p.id) +
    `</section>` +
    `<div>${taskList(p, data.tasks || [])}${history(p, data.activity || [])}</div></div>`
  );
}
