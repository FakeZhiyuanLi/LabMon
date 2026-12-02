// Tasks: a small shared queue across projects.

import { esc, label, shortDate, isOverdue } from "./format.js";
import { empty } from "./ui.js";

export const TASK_STATUSES = ["todo", "in_progress", "review", "done"];
export const defaultTaskFilters = () => ({ q: "", project: "all" });

function matches(t, f, projectName) {
  if (f.project !== "all" && t.projectId !== f.project) return false;
  if (!f.q) return true;
  return [t.title, t.description, t.owner, projectName].join(" ").toLowerCase().includes(f.q.toLowerCase());
}

function card(t, projectName) {
  const meta = [esc(projectName)];
  if (t.priority === "high" || t.priority === "urgent") meta.push(`<span class="text-warn">${esc(label(t.priority))}</span>`);
  if (t.owner) meta.push(esc(t.owner));
  if (t.dueDate) meta.push(`<span class="${isOverdue(t.dueDate, t.status) ? "text-problem" : ""}">Due ${esc(shortDate(t.dueDate))}</span>`);
  const move = TASK_STATUSES.map((s) => `<option value="${s}"${s === t.status ? " selected" : ""}>${esc(label(s))}</option>`).join("");
  return (
    `<article class="task-card"><button class="task-title" type="button" data-action="edit-task" data-id="${esc(t.id)}">${esc(t.title)}</button>` +
    `<p class="row-meta">${meta.join(" · ")}</p>` +
    `<label class="move"><span>Move to</span><select data-move-task="${esc(t.id)}" aria-label="Move ${esc(t.title)}">${move}</select></label></article>`
  );
}

export function renderTasks(data, filters) {
  const projects = data.projects || [];
  const names = Object.fromEntries(projects.map((p) => [p.id, p.name]));
  const tasks = (data.tasks || []).filter((t) => matches(t, filters, names[t.projectId]));
  const head =
    `<header class="page-head"><div><h1>Tasks</h1><p class="lede">Follow-ups across projects. Optional: use them when something needs tracking.</p></div>` +
    `<button class="btn primary" type="button" data-action="new-task">New task</button></header>`;
  if (!(data.tasks || []).length) {
    return head + empty("No tasks yet", "Add one from here or from a project's page.", '<button class="btn primary" type="button" data-action="new-task">Add the first task</button>');
  }
  const toolbar =
    `<div class="toolbar"><label class="search"><span aria-hidden="true">⌕</span><input id="task-search" type="search" placeholder="Search tasks…" aria-label="Search tasks" value="${esc(filters.q)}"></label>` +
    `<select id="task-project" aria-label="Filter by project"><option value="all">All projects</option>` +
    projects.map((p) => `<option value="${esc(p.id)}"${p.id === filters.project ? " selected" : ""}>${esc(p.name)}</option>`).join("") +
    `</select></div>`;
  const columns = TASK_STATUSES.map((status) => {
    const items = tasks.filter((t) => t.status === status);
    return (
      `<section class="column"><h2 class="group-title">${esc(label(status))} <span class="count">${items.length}</span></h2>` +
      (items.map((t) => card(t, names[t.projectId] || "Unknown project")).join("") || `<p class="column-empty">Nothing here</p>`) +
      `<button class="btn ghost small" type="button" data-action="new-task" data-status="${status}">Add</button></section>`
    );
  }).join("");
  return head + toolbar + `<div class="board">${columns}</div>`;
}
