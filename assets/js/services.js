// Services: everything each node hosts, in one place.

import { esc, ago } from "./format.js";
import { serviceLevel, serviceText, nodeLevel, NODE_TEXT, serviceCounts } from "./health.js";
import { dot, pill, empty, NO_NODES_HINT, environmentRow, sortEnvironments, envLevel, lifeNote, historyAttrs } from "./ui.js";
import { inGroup, groupSelect } from "./nodefilter.js";

// group: "tag:x" or "role:x" narrows the nodes (nodefilter.js); "" is every node.
export const defaultServiceFilters = () => ({ q: "", node: "all", status: "all", group: "" });

const STATUS_FILTERS = [["all", "All"], ["problem", "Problems"], ["ok", "Running"], ["idle", "Not running"]];
const ORDER = { problem: 0, unknown: 1, ok: 2, idle: 3 };

function keep(level, name, filters) {
  if (filters.status === "problem" && level !== "problem" && level !== "unknown") return false;
  if (filters.status !== "all" && filters.status !== "problem" && level !== filters.status) return false;
  return !filters.q || name.toLowerCase().includes(filters.q.toLowerCase());
}

function serviceRow(s, nodeId) {
  const level = serviceLevel(s);
  const detail = s.subState && s.subState !== "running" && s.subState !== "readiness" ? s.subState : "";
  const life = lifeNote(s, level === "ok");
  return (
    `<li class="svc-row level-${level}"${historyAttrs("service", nodeId, s.name)}>${dot(level)}` +
    `<span class="svc-name">${esc(s.name)}${life.text ? `<small>${esc(life.text)}</small>` : ""}</span>` +
    `<span class="svc-state${level === "problem" ? " text-problem" : ""}">${esc(serviceText(s))}${detail ? `<small>${esc(detail)}</small>` : ""}</span></li>`
  );
}

function nodeSection(node, filters) {
  const services = [...(node.services || [])]
    .filter((s) => keep(serviceLevel(s), s.name, filters))
    .sort((a, b) => ORDER[serviceLevel(a)] - ORDER[serviceLevel(b)] || a.name.localeCompare(b.name));
  const envs = sortEnvironments((node.environments || []).filter((e) => keep(envLevel(e), e.name, filters)));
  const hasList = (node.services || []).length > 0;
  const filtering = filters.q || filters.status !== "all";
  if (filtering && !services.length && !envs.length) return "";

  const level = nodeLevel(node);
  const c = serviceCounts(node);
  const summary = hasList
    ? [c.ok && `${c.ok} running`, c.problem && `<span class="text-problem">${c.problem} failed</span>`, c.idle && `${c.idle} not running`]
        .filter(Boolean)
        .join(" · ")
    : "No service list";
  const checked = node.servicesCheckedAt ? ` · checked ${esc(ago(node.servicesCheckedAt))}` : "";
  const body =
    (services.length ? `<ul class="svc-rows">${services.map((s) => serviceRow(s, node.id)).join("")}</ul>` : "") +
    (!hasList && !filtering
      ? `<p class="muted-note">This node doesn't report services yet. List them in ~/.config/labmon-agent/services.json on the node.</p>`
      : "") +
    (envs.length ? `<h3 class="sub-title">Containers &amp; VMs</h3><ul class="svc-rows">${envs.map((e) => environmentRow(e, "", node.id)).join("")}</ul>` : "");
  return (
    `<section class="panel host">` +
    `<header class="host-head"><a class="host-name" href="#nodes/${encodeURIComponent(node.id)}">${esc(node.name || node.id)}</a>${pill(level, NODE_TEXT[level])}` +
    `<span class="host-sum">${summary}${checked}</span></header>` +
    `<p class="host-role">${esc(node.role || "")}</p>${body}</section>`
  );
}

export function renderServices(data, filters) {
  const nodes = data.nodes || [];
  if (!nodes.length) return `<header class="page-head"><div><h1>Services</h1></div></header>` + empty("No nodes yet", NO_NODES_HINT);
  const all = nodes.flatMap((n) => n.services || []).filter((s) => s.subState !== "readiness");
  const envRunning = nodes.flatMap((n) => n.environments || []).filter((e) => envLevel(e) === "ok").length;
  const problems = all.filter((s) => serviceLevel(s) === "problem").length;
  const running = all.filter((s) => serviceLevel(s) === "ok").length;
  const shown = nodes.filter((n) => (filters.node === "all" || n.id === filters.node) && inGroup(n, filters.group || ""));
  const sections = shown.map((n) => nodeSection(n, filters)).join("");
  const statusButtons = STATUS_FILTERS.map(
    ([id, text]) => `<button type="button" data-filter-service="${id}" aria-pressed="${filters.status === id}">${esc(text)}${id === "problem" && problems ? ` (${problems})` : ""}</button>`,
  ).join("");
  return (
    `<header class="page-head"><div><h1>Services</h1>` +
    `<p class="lede">${running} running${problems ? ` · <span class="text-problem">${problems} failed</span>` : ""} ${envRunning ? ` · ${envRunning} containers and VMs running` : ""} across ${nodes.length} nodes</p></div></header>` +
    `<div class="toolbar"><label class="search"><span aria-hidden="true">⌕</span><input id="service-search" type="search" placeholder="Search services…" aria-label="Search services" value="${esc(filters.q)}"></label>` +
    `<select id="service-node" aria-label="Filter by node"><option value="all">All nodes</option>` +
    nodes.map((n) => `<option value="${esc(n.id)}"${n.id === filters.node ? " selected" : ""}>${esc(n.name || n.id)}</option>`).join("") +
    `</select>${groupSelect(nodes, filters.group || "", 'id="service-group"')}<div class="segmented" role="group" aria-label="Filter by status">${statusButtons}</div></div>` +
    (sections
      ? `<div class="hosts">${sections}</div>`
      : filters.status === "problem" && !filters.q
        ? empty("No problems", "Every service is running or deliberately stopped.")
        : empty("Nothing matches", "Try another filter or clear the search."))
  );
}

export const failedServiceCount = (data) =>
  (data.nodes || []).flatMap((n) => n.services || []).filter((s) => serviceLevel(s) === "problem").length;
