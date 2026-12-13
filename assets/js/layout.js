// Layout editor: change the shared dashboard layout in the browser.
// It edits a draft of the live spec and sends it as a proposal, exactly like an agent does;
// the owner applies it on the hub (`labmon dashboard apply ID`). Nothing here changes the live layout.

import { esc } from "./format.js";
import { BUILTIN_PAGES, pageOf, renderPage } from "./dashboard.js";
import { empty } from "./ui.js";

const DRAFT_KEY = "labmon.layoutDraft.v1";
const clone = (value) => JSON.parse(JSON.stringify(value));
export const typeLabel = (type) => type.replace(/-/g, " ").replace(/^./, (c) => c.toUpperCase());

// ---- the editor's state ------------------------------------------------------

function session() {
  try {
    return globalThis.sessionStorage || null;
  } catch {
    return null;
  }
}

export function newEditor(live) {
  const draft = clone(live.spec);
  return { base: live.version, draft, page: draft.pages?.[0]?.id || null, widget: null, note: "", newPageTitle: "", result: null, problems: [], notice: "", busy: false };
}

// A draft survives a reload in this tab. If the live layout moved on, keep the draft but say so.
export function loadEditor(live) {
  let saved = null;
  try {
    saved = JSON.parse(session()?.getItem(DRAFT_KEY) || "null");
  } catch {
    saved = null;
  }
  if (!saved?.draft || typeof saved.base !== "number") return newEditor(live);
  const ed = { ...newEditor(live), base: saved.base, draft: saved.draft, page: saved.page ?? null, note: saved.note || "" };
  if (saved.base !== live.version) {
    if (JSON.stringify(saved.draft) === JSON.stringify(live.spec)) return newEditor(live);
    ed.notice = `The live layout changed (now version ${live.version}) after you started this draft from version ${saved.base}. Proposing it would be refused: start over from the live layout.`;
  }
  if (!pageOf(ed.draft, ed.page)) ed.page = ed.draft.pages?.[0]?.id || null;
  return ed;
}

export function saveEditor(ed) {
  try {
    session()?.setItem(DRAFT_KEY, JSON.stringify({ base: ed.base, draft: ed.draft, page: ed.page, note: ed.note }));
  } catch {
    // The draft then lasts until the tab closes.
  }
}

export function clearEditor() {
  try {
    session()?.removeItem(DRAFT_KEY);
  } catch {
    // nothing to clear
  }
}

// ---- pure edits (tested in tests/js/layout.test.mjs) ------------------------------

export function move(list, index, delta) {
  const to = index + delta;
  if (index < 0 || index >= list.length || to < 0 || to >= list.length) return list;
  const copy = [...list];
  const [item] = copy.splice(index, 1);
  copy.splice(to, 0, item);
  return copy;
}

export function slugify(title, taken) {
  let base = (title || "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "");
  if (!/^[a-z]/.test(base)) base = "page" + (base ? "-" + base : "");
  base = base.slice(0, 28).replace(/-+$/, ""); // page ids are at most 32 characters, with room for "-2"
  let id = base;
  for (let n = 2; taken.has(id); n += 1) id = `${base}-${n}`;
  return id;
}

export function addPage(draft, title) {
  const taken = new Set([...(draft.pages || []).map((p) => p.id), ...Object.keys(BUILTIN_PAGES), "layout"]);
  const id = slugify(title, taken);
  draft.pages = [...(draft.pages || []), { id, title: title.trim() || "New page", widgets: [] }];
  draft.nav = [...(draft.nav || []), id];
  return id;
}

export function removePage(draft, id) {
  draft.pages = (draft.pages || []).filter((p) => p.id !== id);
  draft.nav = (draft.nav || []).filter((x) => x !== id);
}

// A new widget starts with values for its required options where a sensible one exists.
export function newWidget(type, catalog, data) {
  const widget = { type };
  for (const [name, rule] of Object.entries(catalog.widgets[type]?.options || {})) {
    if (!rule.required) continue;
    if (rule.type === "node") widget[name] = data.nodes?.[0]?.id || "";
    else if (rule.type === "enum") widget[name] = rule.values[0];
    else if (rule.type === "links" || rule.type === "checks") widget[name] = [{ label: "", url: "" }];
    else if (rule.type === "text" || rule.type === "string") widget[name] = "";
  }
  return widget;
}

// Turns a form value into the spec value; empty means "use the default" and removes the option.
export function setOption(widget, name, rule, raw) {
  let value = raw;
  if (rule.type === "int") value = raw === "" || raw === null ? undefined : Number(raw);
  else if (rule.type === "enum" || rule.type === "item" || rule.type === "node" || rule.type === "string") value = raw === "" ? undefined : raw;
  else if (["enum-list", "node-list", "tag-list"].includes(rule.type)) value = Array.isArray(raw) && raw.length ? raw : undefined;
  if (value === undefined && !rule.required) delete widget[name];
  else widget[name] = value === undefined ? "" : value;
}

// Problems the hub would refuse that can be found here, so the form can point at them first.
export function localProblems(draft, catalog) {
  const problems = [];
  if (!draft.title?.trim()) problems.push({ path: "title", message: "the dashboard needs a name" });
  if (!(draft.nav || []).length) problems.push({ path: "nav", message: "the sidebar needs at least one page" });
  (draft.pages || []).forEach((page, p) => {
    if (!page.title?.trim()) problems.push({ path: `pages[${p}].title`, message: "the page needs a title" });
    (page.widgets || []).forEach((w, i) => {
      for (const [name, rule] of Object.entries(catalog.widgets[w.type]?.options || {})) {
        const v = w[name];
        const missing = v === undefined || v === "" || (Array.isArray(v) && (!v.length || v.some((row) => typeof row === "object" && !(row.label && row.url))));
        if (rule.required && missing) problems.push({ path: `pages[${p}].widgets[${i}].${name}`, message: `${typeLabel(w.type)}: fill in ${name}` });
      }
    });
  });
  return problems;
}

// ---- rendering ---------------------------------------------------------------------

const navTitle = (draft, id) => BUILTIN_PAGES[id] || pageOf(draft, id)?.title || id;

function navSection(draft) {
  const nav = draft.nav || [];
  const rows = nav
    .map(
      (id, i) =>
        `<li class="layout-row"><span class="layout-row-name">${esc(navTitle(draft, id))}<small>${BUILTIN_PAGES[id] ? "built-in" : "page"}${i === 0 ? " · opens first" : ""}</small></span>` +
        `<span class="layout-row-actions"><button type="button" class="icon-btn" data-layout="nav-up" data-index="${i}" aria-label="Move ${esc(navTitle(draft, id))} up"${i === 0 ? " disabled" : ""}>↑</button>` +
        `<button type="button" class="icon-btn" data-layout="nav-down" data-index="${i}" aria-label="Move ${esc(navTitle(draft, id))} down"${i === nav.length - 1 ? " disabled" : ""}>↓</button>` +
        `<button type="button" class="icon-btn" data-layout="nav-remove" data-index="${i}" aria-label="Remove ${esc(navTitle(draft, id))} from the sidebar"${nav.length === 1 ? " disabled" : ""}>×</button></span></li>`,
    )
    .join("");
  const missing = [...Object.keys(BUILTIN_PAGES), ...(draft.pages || []).map((p) => p.id)].filter((id) => !nav.includes(id));
  const add = missing.length
    ? `<div class="layout-add"><select id="layout-nav-add" aria-label="Page to add to the sidebar">${missing.map((id) => `<option value="${esc(id)}">${esc(navTitle(draft, id))}</option>`).join("")}</select>` +
      `<button type="button" class="btn small" data-layout="nav-add">Add to sidebar</button></div>`
    : "";
  return (
    `<section class="panel"><h2 class="sub-head">Dashboard</h2>` +
    `<label class="field"><span>Name</span><input id="layout-title" data-layout-field="title" maxlength="40" value="${esc(draft.title || "")}"></label>` +
    `<h3 class="sub-head">Sidebar</h3><ul class="layout-list">${rows}</ul>${add}</section>`
  );
}

function pagesSection(ed, catalog) {
  const pages = ed.draft.pages || [];
  const tabs = pages
    .map((p) => `<button type="button" data-layout="page" data-page="${esc(p.id)}" aria-pressed="${p.id === ed.page}">${esc(p.title || p.id)}</button>`)
    .join("");
  const page = pageOf(ed.draft, ed.page);
  const widgets = page?.widgets || [];
  const rows = widgets
    .map((w, i) => {
      const name = w.title || typeLabel(w.type);
      return (
        `<li class="layout-row${ed.widget === i ? " is-selected" : ""}"><button type="button" class="layout-row-name link-like" data-layout="widget-edit" data-index="${i}">${esc(name)}<small>${esc(typeLabel(w.type))}${w.width === "half" ? " · half width" : ""}</small></button>` +
        `<span class="layout-row-actions"><button type="button" class="icon-btn" data-layout="widget-up" data-index="${i}" aria-label="Move ${esc(name)} up"${i === 0 ? " disabled" : ""}>↑</button>` +
        `<button type="button" class="icon-btn" data-layout="widget-down" data-index="${i}" aria-label="Move ${esc(name)} down"${i === widgets.length - 1 ? " disabled" : ""}>↓</button>` +
        `<button type="button" class="icon-btn" data-layout="widget-remove" data-index="${i}" aria-label="Remove ${esc(name)}">×</button></span></li>`
      );
    })
    .join("");
  const types = Object.entries(catalog.widgets)
    .map(([type, info]) => `<option value="${esc(type)}" title="${esc(info.description)}">${esc(typeLabel(type))}</option>`)
    .join("");
  const pageBody = page
    ? `<div class="grid-2"><label class="field"><span>Page title</span><input id="layout-page-title" data-layout-field="page-title" maxlength="80" value="${esc(page.title || "")}"></label>` +
      `<label class="field"><span>Address</span><input value="#${esc(page.id)}" readonly aria-readonly="true"></label></div>` +
      `<h3 class="sub-head">Widgets <span class="count">${widgets.length}</span></h3>` +
      (rows ? `<ul class="layout-list">${rows}</ul>` : `<p class="muted-note">No widgets yet.</p>`) +
      `<div class="layout-add"><select id="layout-widget-add" data-layout-field="widget-type" aria-label="Widget to add">${types}</select><button type="button" class="btn small" data-layout="widget-add">Add widget</button></div>` +
      `<p class="muted-note" id="layout-widget-help">${esc(catalog.widgets[Object.keys(catalog.widgets)[0]]?.description || "")}</p>` +
      `<button type="button" class="btn ghost small danger" data-layout="page-remove">Delete this page</button>`
    : `<p class="muted-note">No pages of your own yet. Built-in pages (Nodes, Services, …) can be reordered above but not edited.</p>`;
  return (
    `<section class="panel"><h2 class="sub-head">Pages</h2>` +
    (tabs ? `<div class="segmented wrap layout-tabs" role="group" aria-label="Page to edit">${tabs}</div>` : "") +
    pageBody +
    `<div class="layout-add layout-new-page"><input id="layout-new-page" data-layout-field="new-page" maxlength="80" placeholder="New page title" value="${esc(ed.newPageTitle)}" aria-label="New page title">` +
    `<button type="button" class="btn small" data-layout="page-add">Add page</button></div></section>`
  );
}

function optionField(name, rule, value, data, id, catalog) {
  const label = `${name}${rule.required ? "" : " (optional)"}`;
  const help = `<small class="field-help">${esc(rule.description)}</small>`;
  const attrs = `data-opt="${esc(name)}" data-kind="${esc(rule.type)}"`;
  const nodes = (data.nodes || []).map((n) => [n.id, n.name || n.id]);
  const select = (options, allowEmpty, emptyText = "Default") =>
    `<select id="${id}" ${attrs}>${allowEmpty ? `<option value="">${esc(emptyText)}</option>` : ""}` +
    options.map(([v, t]) => `<option value="${esc(v)}"${String(v) === String(value ?? "") ? " selected" : ""}>${esc(t)}</option>`).join("") +
    `</select>`;
  const boxes = (options, chosen) =>
    `<div class="check-grid">` +
    options.map(([v, t]) => `<label><input type="checkbox" ${attrs} value="${esc(v)}"${(chosen || []).includes(v) ? " checked" : ""}> ${esc(t)}</label>`).join("") +
    `</div>`;
  let control;
  switch (rule.type) {
    case "text":
      control = `<textarea id="${id}" ${attrs} rows="4" maxlength="2000">${esc(value ?? "")}</textarea>`;
      break;
    case "int":
      control = `<input id="${id}" ${attrs} type="number" min="${rule.minimum}" max="${rule.maximum}" step="1" value="${esc(value ?? "")}" placeholder="Default">`;
      break;
    case "enum":
      control = select(rule.values.map((v) => [v, name === "metric" ? catalog.metrics?.[v] || v : v]), !rule.required);
      break;
    case "enum-list":
      control = boxes(rule.values.map((v) => [v, v]), value);
      break;
    case "node":
      control = select(nodes, !rule.required, "Choose a node");
      break;
    case "node-list":
      control = boxes(nodes, value) + `<small class="field-help">None checked means every node.</small>`;
      break;
    case "tag-list": {
      // The tags the registry gives nodes, plus any the widget already names.
      const tags = [...new Set([...(data.nodes || []).flatMap((n) => n.tags || []), ...(Array.isArray(value) ? value : [])])].sort();
      control = tags.length
        ? boxes(tags.map((t) => [t, t]), value) + `<small class="field-help">None checked means any tags.</small>`
        : `<p class="muted-note">No node has tags yet. Add a "tags" list to nodes in the registry (nodes.json).</p>`;
      break;
    }
    case "item":
      control = select((data.projects || []).map((p) => [p.id, p.name]), true, "Any project");
      break;
    case "links":
    case "checks": {
      const rows = (Array.isArray(value) ? value : [])
        .map(
          (row, r) =>
            `<div class="list-row"><input ${attrs} data-row="${r}" data-col="label" placeholder="Label" maxlength="80" value="${esc(row.label || "")}" aria-label="Label ${r + 1}">` +
            `<input ${attrs} data-row="${r}" data-col="url" placeholder="${rule.type === "checks" ? "https://host/health or tcp://host:port" : "https://…"}" value="${esc(row.url || "")}" aria-label="URL ${r + 1}">` +
            (rule.type === "checks" ? `<input ${attrs} data-row="${r}" data-col="expect" type="number" min="100" max="599" placeholder="Status" value="${esc(row.expect ?? "")}" aria-label="Expected status ${r + 1}">` : "") +
            `<button type="button" class="icon-btn" data-layout="list-remove" data-opt="${esc(name)}" data-index="${r}" aria-label="Remove row ${r + 1}">×</button></div>`,
        )
        .join("");
      control = `<div class="list-rows">${rows}</div><button type="button" class="btn ghost small" data-layout="list-add" data-opt="${esc(name)}">Add ${rule.type === "checks" ? "check" : "link"}</button>`;
      break;
    }
    default:
      control = `<input id="${id}" ${attrs} maxlength="80" value="${esc(value ?? "")}">`;
  }
  const grouped = ["enum-list", "node-list", "tag-list", "links", "checks"].includes(rule.type);
  return grouped
    ? `<fieldset class="field"><legend>${esc(label)}</legend>${help}${control}</fieldset>`
    : `<label class="field" for="${id}"><span>${esc(label)}</span>${control}${help}</label>`;
}

function widgetSection(ed, catalog, data) {
  const page = pageOf(ed.draft, ed.page);
  const widget = page?.widgets?.[ed.widget];
  if (!widget) return "";
  const info = catalog.widgets[widget.type] || { options: {}, description: "" };
  const rules = { ...catalog.common_widget_options, ...info.options };
  const fields = Object.entries(rules)
    .map(([name, rule], i) => optionField(name, rule, widget[name], data, `layout-opt-${i}`, catalog))
    .join("");
  return (
    `<section class="panel layout-widget"><div class="section-head"><div><h2>${esc(widget.title || typeLabel(widget.type))}</h2><p>${esc(info.description)}</p></div>` +
    `<button type="button" class="icon-btn" data-layout="widget-close" aria-label="Close the widget settings">×</button></div>${fields}</section>`
  );
}

function proposeSection(ed, catalog) {
  const local = localProblems(ed.draft, catalog);
  const problems = [...ed.problems];
  const list = (items) => `<ul class="problem-list">${items.map((p) => `<li><code>${esc(p.path)}</code> ${esc(p.message)}</li>`).join("")}</ul>`;
  const result = ed.result
    ? `<div class="callout callout-ok"><div><strong>Proposal ${esc(ed.result.id)} is ready.</strong> Nothing has changed yet. ` +
      `<a href="${esc(String(ed.result.preview).replace(/^\/+/, ""))}" target="_blank" rel="noopener">Open the preview</a>, then apply it on the hub:` +
      `<div class="copy-row"><input id="layout-apply-cmd" readonly value="${esc(ed.result.apply)}" data-select-all aria-label="Command to apply the proposal"><button type="button" class="btn small" data-copy="#layout-apply-cmd">Copy</button></div>` +
      (ed.result.warnings?.length ? `<p class="muted-note">Warnings:</p>${list(ed.result.warnings)}` : "") +
      `</div></div>`
    : "";
  return (
    `<section class="panel"><h2 class="sub-head">Propose</h2>` +
    `<label class="field"><span>What changed and why</span><input id="layout-note" data-layout-field="note" maxlength="200" value="${esc(ed.note)}" placeholder="e.g. Add a 7-day disk chart for the NAS"></label>` +
    (local.length ? `<p class="text-warn">Fix these first:</p>${list(local)}` : "") +
    (problems.length ? `<p class="text-problem">The hub refused the layout:</p>${list(problems)}` : "") +
    `<div class="layout-actions"><button type="button" class="btn primary" data-layout="propose"${ed.busy ? " disabled" : ""}>${ed.busy ? "Sending…" : "Send as proposal"}</button>` +
    `<button type="button" class="btn ghost" data-layout="reset">Start over from the live layout</button></div>` +
    result +
    `</section>`
  );
}

export function renderLayoutEditor(ed, data, catalog, ctx) {
  const head =
    `<header class="page-head"><div><h1>Edit layout</h1><p class="lede">Rearrange the sidebar, add pages and widgets, and preview them with live data. ` +
    `Your changes become a proposal; the live dashboard changes only when it is applied on the hub.</p></div></header>`;
  if (!ed) return head + `<div class="loading" aria-busy="true">Loading the layout…</div>`;
  if (!catalog) return head + `<div class="loading" aria-busy="true">Loading the widget catalog…</div>`;
  const page = pageOf(ed.draft, ed.page);
  const preview = page
    ? `<section class="layout-preview" aria-label="Preview of ${esc(page.title)}"><h2 class="sub-head">Preview: ${esc(page.title)}</h2>` +
      (page.widgets?.length ? renderPage(page, data, ctx) : empty("This page has no widgets yet", "Add one above.")) +
      `</section>`
    : "";
  return (
    head +
    (ed.notice ? `<div class="callout callout-warn">${esc(ed.notice)}</div>` : "") +
    `<div class="layout-editor"><div class="layout-col">${navSection(ed.draft)}${proposeSection(ed, catalog)}</div>` +
    `<div class="layout-col">${pagesSection(ed, catalog)}${widgetSection(ed, catalog, data)}</div></div>` +
    preview
  );
}

// ---- events ---------------------------------------------------------------------------

// A click on a [data-layout] control. Returns true when the draft or view changed.
export function layoutClick(el, ed, catalog, data, root) {
  const action = el.dataset.layout;
  const i = Number(el.dataset.index);
  const draft = ed.draft;
  const page = pageOf(draft, ed.page);
  ed.problems = [];
  switch (action) {
    case "nav-up":
    case "nav-down":
      draft.nav = move(draft.nav, i, action === "nav-up" ? -1 : 1);
      break;
    case "nav-remove":
      if (draft.nav.length > 1) draft.nav = draft.nav.filter((_, x) => x !== i);
      break;
    case "nav-add": {
      const id = root.querySelector("#layout-nav-add")?.value;
      if (id && !draft.nav.includes(id)) draft.nav = [...draft.nav, id];
      break;
    }
    case "page":
      ed.page = el.dataset.page;
      ed.widget = null;
      break;
    case "page-add":
      ed.page = addPage(draft, ed.newPageTitle || "New page");
      ed.newPageTitle = "";
      ed.widget = null;
      break;
    case "page-remove":
      if (page) {
        removePage(draft, page.id);
        ed.page = draft.pages[0]?.id || null;
        ed.widget = null;
      }
      break;
    case "widget-add": {
      const type = root.querySelector("#layout-widget-add")?.value;
      if (page && catalog.widgets[type]) {
        page.widgets = [...(page.widgets || []), newWidget(type, catalog, data)];
        ed.widget = page.widgets.length - 1;
      }
      break;
    }
    case "widget-edit":
      ed.widget = ed.widget === i ? null : i;
      break;
    case "widget-close":
      ed.widget = null;
      break;
    case "widget-up":
    case "widget-down":
      if (page) {
        const to = i + (action === "widget-up" ? -1 : 1);
        page.widgets = move(page.widgets, i, action === "widget-up" ? -1 : 1);
        if (ed.widget === i) ed.widget = Math.max(0, Math.min(to, page.widgets.length - 1));
      }
      break;
    case "widget-remove":
      if (page) {
        page.widgets = page.widgets.filter((_, x) => x !== i);
        if (ed.widget === i) ed.widget = null;
        else if (ed.widget > i) ed.widget -= 1;
      }
      break;
    case "list-add":
    case "list-remove": {
      const widget = page?.widgets?.[ed.widget];
      const name = el.dataset.opt;
      if (!widget) return false;
      const rows = Array.isArray(widget[name]) ? [...widget[name]] : [];
      widget[name] = action === "list-add" ? [...rows, { label: "", url: "" }] : rows.filter((_, x) => x !== i);
      break;
    }
    default:
      return false;
  }
  ed.result = null;
  saveEditor(ed);
  return true;
}

// Typing or choosing in the editor's fields. Returns true when the draft changed.
export function layoutInput(el, ed, catalog, root) {
  if (el.id === "layout-widget-add") {
    // Only describes the chosen widget type; nothing changes until "Add widget".
    const help = root.querySelector("#layout-widget-help");
    if (help) help.textContent = catalog.widgets[el.value]?.description || "";
    return false;
  }
  const field = el.dataset.layoutField;
  const page = pageOf(ed.draft, ed.page);
  if (field === "title") ed.draft.title = el.value;
  else if (field === "page-title" && page) page.title = el.value;
  else if (field === "note") ed.note = el.value;
  else if (field === "new-page") ed.newPageTitle = el.value;
  else if (el.dataset.opt) {
    const widget = page?.widgets?.[ed.widget];
    if (!widget) return false;
    const name = el.dataset.opt;
    const rules = { ...catalog.common_widget_options, ...(catalog.widgets[widget.type]?.options || {}) };
    const rule = rules[name];
    if (!rule) return false;
    if (el.dataset.row !== undefined) {
      const rows = Array.isArray(widget[name]) ? widget[name].map((r) => ({ ...r })) : [];
      const row = rows[Number(el.dataset.row)];
      if (!row) return false;
      if (el.dataset.col === "expect") {
        if (el.value === "") delete row.expect;
        else row.expect = Number(el.value);
      } else row[el.dataset.col] = el.value;
      widget[name] = rows;
    } else if (el.type === "checkbox") {
      const chosen = [...root.querySelectorAll(`input[type=checkbox][data-opt="${CSS.escape(name)}"]`)].filter((b) => b.checked).map((b) => b.value);
      setOption(widget, name, rule, chosen);
    } else setOption(widget, name, rule, el.value);
  } else return false;
  ed.result = null;
  ed.problems = [];
  saveEditor(ed);
  return true;
}
