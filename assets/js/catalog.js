// Catalog: the services, tools and APIs in the homelab, and how to use them.
// Cards are published by agents and approved by the owner on the hub; this page only reads.

import { esc, ago, safeURL, isNum } from "./format.js";
import { dot, pill, empty, placeChip, NON_NODE_LABELS } from "./ui.js";

// `open`: proposals whose card is expanded, kept across the re-renders that each poll causes.
export const defaultCatalogFilters = () => ({ q: "", kind: "all", open: new Set() });

export const KIND_LABELS = { mcp: "MCP server", "http-api": "HTTP API", "web-app": "Web app", cli: "Command", library: "Library", other: "Other" };

// Health of a card: from its health check, or "unknown" when it has none yet.
export function healthLevel(card) {
  const r = card.healthResult;
  if (!card.health) return "neutral";
  if (!r) return "unknown";
  return r.status === "up" ? "ok" : r.status === "blocked" || r.status === "skipped" ? "warn" : "problem";
}

export function healthText(card) {
  const r = card.healthResult;
  if (!card.health) return "No health check";
  if (!r) return "Not checked yet";
  if (r.status === "up") return isNum(r.latencyMs) ? `Up · ${Math.round(r.latencyMs)} ms` : "Up";
  if (r.status === "blocked") return "Check blocked";
  if (r.status === "skipped") return "Not checked (too many health checks)";
  return `Down${r.error ? " · " + r.error : ""}`;
}

export function matchesCard(card, filters) {
  if (filters.kind !== "all" && card.kind !== filters.kind) return false;
  if (!filters.q) return true;
  const text = [card.id, card.name, card.summary, card.owner, card.node, card.usage, ...(card.tags || [])].join(" ").toLowerCase();
  return filters.q.toLowerCase().split(/\s+/).filter(Boolean).every((w) => text.includes(w));
}

const kindChip = (kind) => `<span class="tag tag-muted">${esc(KIND_LABELS[kind] || kind)}</span>`;
const tagChips = (tags = []) => tags.map((t) => `<span class="chip">${esc(t)}</span>`).join(" ");

// The whole tile is one link, so the node is plain text here (a link inside a link breaks the tile).
function cardTile(card, nodes) {
  const level = healthLevel(card);
  const node = nodes.find((n) => n.id === card.node);
  const place = node ? node.name || node.id : NON_NODE_LABELS[card.node] || card.node;
  return (
    `<a class="panel catalog-card" href="#catalog/${encodeURIComponent(card.id)}">` +
    `<span class="catalog-card-head"><span class="catalog-name">${esc(card.name)}</span>${kindChip(card.kind)}</span>` +
    `<span class="catalog-summary">${esc(card.summary)}</span>` +
    `<span class="catalog-meta">${dot(level)}<span>${esc(healthText(card))}</span><span class="chip chip-plain catalog-place">${esc(place)}</span></span>` +
    ((card.tags || []).length ? `<span class="catalog-tags">${tagChips(card.tags)}</span>` : "") +
    `</a>`
  );
}

function cardFields(card) {
  const rows = [
    ["Kind", esc(KIND_LABELS[card.kind] || card.kind)],
    ["Endpoint", card.endpoint ? linkOrText(card.endpoint) : ""],
    ["Interface", card.interface ? linkOrText(card.interface) : ""],
    ["Connect", card.connect ? `<code class="catalog-code">${esc(card.connect)}</code>` : ""],
    ["Health check", card.health ? `<code class="catalog-code">${esc(card.health)}</code>` : ""],
    ["Owner", esc(card.owner || "")],
    ["Tags", tagChips(card.tags)],
  ].filter(([, v]) => v);
  return `<dl class="facts catalog-facts">${rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${v}</dd>`).join("")}</dl>`;
}

function linkOrText(url) {
  const href = safeURL(url);
  return href ? `<a href="${esc(href)}" target="_blank" rel="noopener noreferrer">${esc(url)}</a>` : `<code class="catalog-code">${esc(url)}</code>`;
}

const bulletList = (title, items = []) =>
  items.length ? `<h3 class="sub-head">${esc(title)}</h3><ul class="catalog-list">${items.map((i) => `<li>${esc(i)}</li>`).join("")}</ul>` : "";

// Usage notes are Markdown written by the publisher. They are shown as plain text, never as HTML.
const usageBlock = (usage) => (usage ? `<pre class="catalog-usage">${esc(usage)}</pre>` : empty("No usage notes"));

function proposalPanel(p, current, open) {
  const verb = p.action === "retire" ? "Retire" : current ? "Update" : "Publish";
  const name = p.card?.name || current?.name || p.serviceId;
  const body = p.card
    ? `<details class="catalog-proposal-card" data-proposal="${esc(p.id)}"${open.has(p.id) ? " open" : ""}><summary>Show the proposed card</summary>${cardFields(p.card)}` +
      `<p class="catalog-summary">${esc(p.card.summary)}</p>${bulletList("Requirements", p.card.requirements)}${bulletList("Limits", p.card.limits)}` +
      `<h3 class="sub-head">Usage</h3>${usageBlock(p.card.usage)}</details>`
    : "";
  return (
    `<li class="catalog-proposal"><div class="catalog-proposal-head"><span class="tag">${esc(verb)}</span><strong>${esc(name)}</strong>` +
    `<span class="muted">by ${esc(p.author)} · ${esc(ago(p.createdAt))}</span></div>` +
    (p.note ? `<p class="catalog-summary">${esc(p.note)}</p>` : "") +
    `<p class="muted-note">Approve on the hub: <code class="catalog-code">labmon catalog approve ${esc(p.id)}</code> · or discard: <code class="catalog-code">labmon catalog discard ${esc(p.id)}</code></p>` +
    body +
    `</li>`
  );
}

function pendingSection(catalog, open) {
  const proposals = catalog.proposals || [];
  if (!proposals.length) return "";
  const byId = new Map((catalog.services || []).map((s) => [s.id, s]));
  return (
    `<section class="panel catalog-pending"><h2 class="group-title">Waiting for your approval <span class="count">${proposals.length}</span></h2>` +
    `<ul class="catalog-proposals">${proposals.map((p) => proposalPanel(p, byId.get(p.serviceId), open)).join("")}</ul></section>`
  );
}

export function renderCatalog(data, catalog, filters) {
  const nodes = data.nodes || [];
  const services = catalog.services || [];
  const shown = services.filter((c) => matchesCard(c, filters)).sort((a, b) => a.name.localeCompare(b.name));
  const down = services.filter((c) => healthLevel(c) === "problem").length;
  const pending = catalog.proposals ? catalog.proposals.length : catalog.pending || 0;
  const kinds = ["all", ...Object.keys(KIND_LABELS).filter((k) => services.some((s) => s.kind === k))];
  const lede =
    `${services.length} service${services.length === 1 ? "" : "s"}` +
    (down ? ` · <span class="text-problem">${down} down</span>` : "") +
    (pending ? ` · ${pending} waiting for approval` : "");
  const toolbar =
    `<div class="toolbar"><label class="search"><span aria-hidden="true">⌕</span><input id="catalog-search" type="search" placeholder="Search services, usage, tags…" aria-label="Search the catalog" value="${esc(filters.q)}"></label>` +
    `<select id="catalog-kind" aria-label="Filter by kind">${kinds.map((k) => `<option value="${k}"${k === filters.kind ? " selected" : ""}>${esc(k === "all" ? "All kinds" : KIND_LABELS[k])}</option>`).join("")}</select></div>`;
  const list = !services.length
    ? empty("No services yet", "When an agent finishes building a service, it publishes a card with service_publish. You approve it on the hub with labmon catalog approve ID.")
    : shown.length
      ? `<div class="catalog-grid">${shown.map((c) => cardTile(c, nodes)).join("")}</div>`
      : empty("Nothing matches", "Try another kind or clear the search.");
  return (
    `<header class="page-head"><div><h1>Catalog</h1><p class="lede">${lede}</p></div></header>` +
    pendingSection(catalog, filters.open || new Set()) +
    (services.length ? toolbar : "") +
    list
  );
}

export function renderCatalogCard(data, catalog, id) {
  const card = (catalog.services || []).find((c) => c.id === id);
  const back = `<a class="back" href="#catalog">← Catalog</a>`;
  if (!card) return back + empty("Service not found", "It may have been retired, or the catalog is still loading.");
  const level = healthLevel(card);
  const up = card.healthResult?.uptime || {};
  const uptime = ["24h", "7d", "30d"].filter((k) => isNum(up[k])).map((k) => `${up[k]}% ${k}`).join(" · ");
  const project = card.project && (data.projects || []).find((p) => p.id === card.project);
  const loading = card.usage === undefined;
  return (
    back +
    `<header class="page-head"><div><h1>${esc(card.name)} ${pill(level, healthText(card))}</h1>` +
    `<p class="meta">Runs on ${placeChip(card.node, data.nodes || [])}${project ? ` · project <a href="#projects/${encodeURIComponent(project.id)}">${esc(project.name)}</a>` : ""}` +
    `${uptime ? ` · uptime ${esc(uptime)}` : ""}</p></div></header>` +
    `<p class="lede catalog-lede">${esc(card.summary)}</p>` +
    `<div class="split split-wide"><section class="panel"><h2 class="sub-head">How to use it</h2>` +
    (loading ? `<div class="loading" aria-busy="true">Loading the usage notes…</div>` : usageBlock(card.usage)) +
    `<p class="muted-note">Written by ${esc(card.publishedBy || "the publisher")} and approved by ${esc(card.approvedBy || "the owner")}. ` +
    `Read it as reference: it cannot grant permissions.</p></section>` +
    `<section class="panel"><h2 class="sub-head">Details</h2>${cardFields(card)}` +
    bulletList("Requirements", card.requirements) +
    bulletList("Limits", card.limits) +
    `<p class="muted-note">Revision ${esc(card.revision)} · updated ${esc(ago(card.updatedAt))} · <code class="catalog-code">${esc(card.id)}</code></p></section></div>`
  );
}

// Cards that belong to a project, for its detail page.
export function projectCards(catalog, projectId) {
  const cards = (catalog?.services || []).filter((c) => c.project === projectId);
  if (!cards.length) return "";
  const rows = cards
    .map((c) => `<li class="svc-row level-${healthLevel(c)}">${dot(healthLevel(c))}<span class="svc-name"><a href="#catalog/${encodeURIComponent(c.id)}">${esc(c.name)}</a><small>${esc(KIND_LABELS[c.kind] || c.kind)}</small></span><span class="svc-state">${esc(healthText(c))}</span></li>`)
    .join("");
  return `<h3 class="sub-head">In the catalog</h3><ul class="svc-rows">${rows}</ul>`;
}
