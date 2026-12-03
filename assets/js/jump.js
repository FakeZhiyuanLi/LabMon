// The top bar's search: jump to any page, node, service, container, project, task or catalog card.

import { esc } from "./format.js";
import { icon, PAGE_ICONS } from "./icons.js";
import { BUILTIN_PAGES, pageOf } from "./dashboard.js";

const MAX_RESULTS = 8;
const KIND_ICON = { page: "page", node: "nodes", service: "services", container: "services", project: "projects", task: "tasks", card: "catalog" };

// Every word must appear; names that start with the query rank first, then shorter names.
function score(text, words) {
  const t = text.toLowerCase();
  if (!words.every((w) => t.includes(w))) return -1;
  return (t.startsWith(words[0]) ? 0 : 10) + Math.min(t.length, 60) / 100;
}

export function searchEntities(data, spec, query) {
  const words = (query || "").toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length || !data) return [];
  const items = [];
  const add = (kind, label, sub, href, extra = "") => {
    const s = score(`${label} ${extra}`, words);
    if (s >= 0) items.push({ kind, label, sub, href, s });
  };
  for (const id of spec?.nav || []) add("page", BUILTIN_PAGES[id] || pageOf(spec, id)?.title || id, "Page", `#${id}`);
  add("page", "Edit layout", "Page", "#layout", "customize dashboard");
  for (const n of data.nodes || []) {
    add("node", n.name || n.id, n.role || "Node", `#nodes/${encodeURIComponent(n.id)}`, `${n.id} ${n.role || ""}`);
    for (const s of n.services || []) add("service", s.name, `Service on ${n.name || n.id}`, `#nodes/${encodeURIComponent(n.id)}`);
    for (const e of n.environments || []) add("container", e.name, `${e.kind || "Container"} on ${n.name || n.id}`, `#nodes/${encodeURIComponent(n.id)}`);
  }
  for (const p of data.projects || []) add("project", p.name, "Project", `#projects/${encodeURIComponent(p.id)}`, p.description || "");
  for (const t of data.tasks || []) if (t.status !== "done") add("task", t.title, "Task", `#projects/${encodeURIComponent(t.projectId)}`);
  for (const c of data.catalog?.services || []) add("card", c.name, `Catalog · ${c.summary || ""}`, `#catalog/${encodeURIComponent(c.id)}`, `${c.id} ${(c.tags || []).join(" ")}`);
  return items.sort((a, b) => a.s - b.s).slice(0, MAX_RESULTS);
}

export function resultsHTML(results, active) {
  if (!results.length) return `<li class="jump-empty" role="option" aria-disabled="true">No matches</li>`;
  return results
    .map(
      (r, i) =>
        `<li role="option" id="jump-${i}" aria-selected="${i === active}"><a href="${esc(r.href)}" data-jump-index="${i}">` +
        `<span class="jump-kind">${icon(r.kind === "page" ? PAGE_ICONS[r.href.slice(1)] || "page" : KIND_ICON[r.kind], { size: 16 })}</span>` +
        `<span class="jump-text"><strong>${esc(r.label)}</strong><small>${esc(r.sub)}</small></span></a></li>`,
    )
    .join("");
}
