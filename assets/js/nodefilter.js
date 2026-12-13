// Long node lists: pick nodes by id, tag or role (a widget's spec), filter them by text,
// status and a tag or role (the reader's choice), and put problems first. Used by the Nodes
// page, the node-grid widget and the Services page. Filters live in memory, per place.

import { esc } from "./format.js";
import { nodeLevel } from "./health.js";

export const NODE_FILTER_MIN = 8; // the node-grid widget offers a filter when it shows more nodes than this
export const defaultNodeFilters = () => ({ q: "", status: "all", group: "" });

const store = new Map();
/** The filters of one place (the Nodes page, or one node-grid widget), kept while the page is open. */
export function nodeFilters(scope) {
  if (!store.has(scope)) store.set(scope, defaultNodeFilters());
  return store.get(scope);
}
export const isFiltering = (f) => Boolean(f.q.trim() || f.status !== "all" || f.group);

const PROBLEM_LEVELS = new Set(["problem", "warn", "unknown"]);
const RANK = { problem: 0, warn: 1, unknown: 2 };

/** Problems first (unreachable, then needs a look, then waiting); otherwise the registry's order. */
export const problemsFirst = (nodes) => [...nodes].sort((a, b) => (RANK[nodeLevel(a)] ?? 3) - (RANK[nodeLevel(b)] ?? 3));

/** A widget's own choice of nodes: ids, any of the tags, a role containing the text. Each one given must match. */
export function selectNodes(nodes, { ids = null, tags = null, role = "" } = {}) {
  const text = (role || "").toLowerCase();
  return nodes.filter(
    (n) => (!ids || ids.includes(n.id)) && (!tags || tags.some((t) => (n.tags || []).includes(t))) && (!text || (n.role || "").toLowerCase().includes(text)),
  );
}

/** The tags of these nodes, and the roles more than one of them shares, for a "tag:x" / "role:x" choice. */
export function nodeGroups(nodes) {
  const tags = [...new Set(nodes.flatMap((n) => n.tags || []))].sort();
  const count = new Map();
  for (const n of nodes) if (n.role) count.set(n.role, (count.get(n.role) || 0) + 1);
  const roles = [...count].filter(([, c]) => c > 1).map(([r]) => r).sort((a, b) => a.localeCompare(b));
  return { tags, roles };
}

/** Whether a node is in a "tag:x" or "role:x" group ("" is every node). */
export function inGroup(node, group) {
  if (!group) return true;
  const at = group.indexOf(":");
  const kind = group.slice(0, at);
  const value = group.slice(at + 1);
  if (kind === "tag") return (node.tags || []).includes(value);
  if (kind === "role") return (node.role || "") === value;
  return true;
}

/** The reader's filter: text (name, id, role or tag), status (all, problem, ok) and a group. */
export function filterNodes(nodes, f) {
  const q = (f.q || "").trim().toLowerCase();
  return nodes.filter((n) => {
    const level = nodeLevel(n);
    if (f.status === "problem" && !PROBLEM_LEVELS.has(level)) return false;
    if (f.status === "ok" && level !== "ok") return false;
    if (!inGroup(n, f.group)) return false;
    return !q || [n.id, n.name, n.role, ...(n.tags || [])].some((v) => String(v || "").toLowerCase().includes(q));
  });
}

/** A <select> of "All nodes", the tags and the shared roles; "" when there is nothing to choose. */
export function groupSelect(nodes, chosen, attrs) {
  const { tags, roles } = nodeGroups(nodes);
  if (!tags.length && !roles.length && !chosen) return "";
  const option = (value, text) => `<option value="${esc(value)}"${value === chosen ? " selected" : ""}>${esc(text)}</option>`;
  return (
    `<select ${attrs} aria-label="Filter by tag or role">${option("", "All tags and roles")}` +
    (tags.length ? `<optgroup label="Tags">${tags.map((t) => option(`tag:${t}`, t)).join("")}</optgroup>` : "") +
    (roles.length ? `<optgroup label="Roles">${roles.map((r) => option(`role:${r}`, r)).join("")}</optgroup>` : "") +
    (chosen && !tags.includes(chosen.slice(4)) && !roles.includes(chosen.slice(5)) ? option(chosen, chosen.replace(":", ": ")) : "") +
    `</select>`
  );
}

const STATUS = [["all", "All"], ["problem", "Problems"], ["ok", "Healthy"]];

/** The filter bar: search, status and the tag or role choice, with how many nodes it shows. */
export function nodeFilterBar(nodes, f, scope, shown) {
  const key = scope.replace(/[^a-z0-9-]/gi, "-");
  const attrs = (field) => `data-node-scope="${esc(scope)}" data-node-filter="${field}"`;
  const problems = nodes.filter((n) => PROBLEM_LEVELS.has(nodeLevel(n))).length;
  return (
    `<div class="toolbar node-filter"><label class="search"><span aria-hidden="true">⌕</span>` +
    `<input id="node-q-${key}" type="search" ${attrs("q")} placeholder="Filter by name, role or tag…" aria-label="Filter nodes" value="${esc(f.q)}"></label>` +
    groupSelect(nodes, f.group, `id="node-group-${key}" ${attrs("group")}`) +
    `<div class="segmented" role="group" aria-label="Filter by status">` +
    STATUS.map(([id, text]) => `<button type="button" ${attrs("status")} data-node-value="${id}" aria-pressed="${f.status === id}">${esc(text)}${id === "problem" && problems ? ` (${problems})` : ""}</button>`).join("") +
    `</div><span class="filter-count" role="status">${shown === nodes.length ? `${nodes.length} nodes` : `${shown} of ${nodes.length}`}</span></div>`
  );
}
