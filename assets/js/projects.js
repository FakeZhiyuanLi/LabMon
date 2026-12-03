// Projects: where each thing runs, how to open it, and what's next.

import { projectCards } from "./catalog.js";
import { esc, label, ago, shortDate, isOverdue, isNum } from "./format.js";
import { dot, projectPill, linkButtons, placeChip, empty, sectionHead, NON_NODE_LABELS } from "./ui.js";
import { serviceLevel, serviceText } from "./health.js";
import { collapseRepeats, repeatBadge } from "./activity.js";

const GROUPS = [
  ["active", "Live"],
  ["review", "In review"],
  ["blocked", "Blocked"],
  ["planned", "Planned"],
  ["paused", "Paused"],
  ["done", "Done"],
];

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
    `<article class="project-row">` +
    `<div class="project-main"><div class="project-title"><a href="#projects/${encodeURIComponent(p.id)}">${esc(p.name)}</a>${placeChip(p.node, data.nodes || [])}</div>` +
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
    ? `<ul class="feed">${mine.map((a) => `<li><span class="feed-text">${a.kind === "note" ? '<span class="tag">Note</span>' : ""}${esc(a.text)}${repeatBadge(a)}</span><span class="feed-meta">${a.repeat > 1 ? "latest " : ""}${esc(ago(a.createdAt))}</span></li>`).join("")}</ul>`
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
    const level = !node || !s ? "unknown" : node.status === "offline" ? "problem" : serviceLevel(s);
    const state = !node ? "Node not found" : !s ? "Not in the node's service list" : node.status === "offline" ? "Node unreachable" : serviceText(s);
    return `<li class="svc-row level-${level}">${dot(level)}<span class="svc-name">${esc(name)}<small>${esc(node?.name || nodeId)}</small></span><span class="svc-state">${esc(state)}</span></li>`;
  });
  return `<h3 class="sub-head">Depends on</h3><ul class="svc-rows linked-services">${rows.join("")}</ul>`;
}

export function renderProjectDetail(data, id) {
  const p = (data.projects || []).find((x) => x.id === id);
  if (!p) return `<a class="back" href="#projects">← Projects</a>` + empty("Project not found", "It may have been removed.");
  const facts = [
    ["Priority", p.priority && p.priority !== "medium" ? label(p.priority) : ""],
    ["Owner", p.owner],
    ["Due", p.dueDate ? shortDate(p.dueDate) : ""],
    ["Progress", isNum(p.progress) ? Math.round(p.progress) + "%" : ""],
    ["Updated", ago(p.updatedAt)],
  ].filter(([, v]) => v);
  return (
    `<a class="back" href="#projects">← Projects</a>` +
    `<header class="page-head"><div><h1>${esc(p.name)} ${projectPill(p.status)}</h1><p class="meta">Runs on ${placeChip(p.node, data.nodes || [])}</p></div>` +
    `<button class="btn" type="button" data-action="edit-project" data-id="${esc(p.id)}">Edit</button></header>` +
    ((p.links || []).length ? `<div class="detail-links">${linkButtons(p.links, { max: 12 })}</div>` : "") +
    (p.nextAction ? `<div class="callout callout-info"><strong>Next:</strong> ${esc(p.nextAction)}</div>` : "") +
    `<div class="split split-wide"><section class="panel">${sectionHead("About")}` +
    (p.description ? `<p class="prose">${esc(p.description)}</p>` : empty("No description", "", `<button class="btn small" type="button" data-action="edit-project" data-id="${esc(p.id)}">Add one</button>`)) +
    `<dl class="facts">${facts.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("")}</dl>` +
    linkedServices(p, data.nodes || []) +
    projectCards(data.catalog, p.id) +
    `</section>` +
    `<div>${taskList(p, data.tasks || [])}${history(p, data.activity || [])}</div></div>`
  );
}
