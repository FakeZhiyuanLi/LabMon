// Turns a dashboard spec into navigation and pages.
// Built-in pages keep their own views; spec pages are lists of widgets.

import { esc } from "./format.js";
import { renderWidget } from "./widgets.js";
import { icon, PAGE_ICONS } from "./icons.js";

export const BUILTIN_PAGES = { agents: "Agents", nodes: "Nodes", services: "Services", projects: "Projects", tasks: "Tasks", activity: "Activity", tailnet: "Tailnet", catalog: "Catalog", settings: "Settings" };

export const pageOf = (spec, id) => (spec?.pages || []).find((p) => p.id === id) || null;

export const landingId = (spec) => spec?.nav?.[0] || "nodes";

// Any built-in page or spec page is routable, even when it is not in the nav.
export function resolveRoute(spec, raw) {
  if (BUILTIN_PAGES[raw] || pageOf(spec, raw) || raw === "layout") return raw;
  return landingId(spec);
}

export const pageTitle = (spec, id) => (id === "layout" ? "Edit layout" : BUILTIN_PAGES[id] || pageOf(spec, id)?.title || "Dashboard");

// `hidden`: pages this browser chose not to show (a view setting); they stay reachable by link.
export function navHTML(spec, hidden = []) {
  return (spec?.nav || [])
    .filter((id) => !hidden.includes(id))
    .map(
      (id) =>
        `<a href="#${esc(id)}" data-nav="${esc(id)}" title="${esc(pageTitle(spec, id))}"><span class="nav-icon">${icon(PAGE_ICONS[id] || "page")}</span>` +
        `<span class="nav-label">${esc(pageTitle(spec, id))}</span><span id="nav-badge-${esc(id)}" class="nav-count"></span></a>`,
    )
    .join("");
}

// Two "half" widgets in a row share a line; an empty or lone half spans the page.
export function renderPage(page, data, ctx) {
  const parts = (page.widgets || []).map((w, i) => ({ half: w.width === "half", html: renderWidget(w, data, { ...ctx, slot: `${page.id}-${i}` }) }));
  let html = "";
  for (let i = 0; i < parts.length; i += 1) {
    const a = parts[i];
    const b = parts[i + 1];
    if (a.half && b?.half) {
      html += a.html && b.html ? `<div class="split split-even">${a.html}${b.html}</div>` : a.html + b.html;
      i += 1;
    } else {
      html += a.html;
    }
  }
  return html || `<div class="empty"><p class="empty-title">This page has no widgets yet</p></div>`;
}

// [node, range] pairs whose history the page's charts need.
export const historyNeeds = (page) =>
  (page?.widgets || []).filter((w) => w.type === "metric-chart" && w.node).map((w) => [w.node, w.range || "1h"]);

export function previewBanner(preview) {
  if (!preview) return "";
  const who = [preview.author && `by ${preview.author}`, preview.note && `“${preview.note}”`].filter(Boolean).join(" ");
  const state = preview.status === "open"
    ? `Not applied yet. Apply it on the hub with <code>labmon dashboard apply ${esc(preview.id)}</code>.`
    : `This proposal was ${esc(preview.status)}${preview.appliedVersion ? ` as version ${esc(preview.appliedVersion)}` : ""}.`;
  return (
    `<div class="callout callout-info preview-banner"><strong>Preview of proposal ${esc(preview.id)}</strong> ${esc(who)}` +
    `<br>${state} <a href="/index.html">Back to the live dashboard</a></div>`
  );
}
