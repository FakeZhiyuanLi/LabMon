// Entry point: routing, polling, rendering and event wiring.

import { api } from "./api.js";
import { ago, esc } from "./format.js";
import { attentionItems } from "./health.js";
import { $, $$ } from "./ui.js";
import { BUILTIN_PAGES, resolveRoute, pageOf, pageTitle, navHTML, renderPage, historyNeeds, previewBanner, landingId } from "./dashboard.js";
import { renderNodes, selectedNodeId } from "./nodes.js";
import { renderProjectList, renderProjectDetail, defaultProjectFilters } from "./projects.js";
import { renderTasks, defaultTaskFilters } from "./tasks.js";
import { renderActivity, defaultActivityFilters } from "./activity.js";
import { renderServices, defaultServiceFilters, failedServiceCount } from "./services.js";
import { renderTailnet } from "./tailnet.js";
import { renderCatalog, renderCatalogCard, defaultCatalogFilters } from "./catalog.js";
import { loadPrefs, prefs, updatePrefs, resetPrefs, applyPrefs, settingsHTML, nextSort } from "./prefs.js";
import { loadEditor, newEditor, clearEditor, saveEditor, renderLayoutEditor, layoutClick, layoutInput, localProblems } from "./layout.js";
import { shortcutHandler, helpHTML } from "./shortcuts.js";
import { createEditor } from "./editor.js";

loadPrefs();
applyPrefs();
// Longer windows change slowly, so their history is fetched less often.
const HISTORY_MAX_AGE_MS = { "1h": 30000, "6h": 60000, "24h": 120000, "7d": 600000, "30d": 1800000, "90d": 3600000 };

const state = {
  data: null,
  error: "",
  lastSuccess: 0,
  refreshing: false,
  route: { raw: "", view: "", id: null },
  dashboard: null, // { version, spec } of the applied layout, or of the proposal being previewed
  preview: null,
  navKey: "",
  range: "1h",
  history: new Map(), // "node|range" -> { at, points }
  filters: { projects: defaultProjectFilters(), tasks: defaultTaskFilters(), activity: defaultActivityFilters(), services: defaultServiceFilters(), catalog: defaultCatalogFilters() },
  catalog: null, // the full catalog (cards with usage notes, open proposals), loaded on the Catalog page
  layout: null, // the layout editor's draft (see layout.js)
  widgetCatalog: null, // widget types and their options, for the layout editor
  canPropose: true, // false for read-only viewers
  pointerDown: false,
  pendingRender: false,
  lastHTML: "",
};

let toastTimer = null;
function toast(message, isError = false) {
  const el = $("#toast");
  clearTimeout(toastTimer);
  el.textContent = message;
  el.className = "toast" + (isError ? " toast-error" : "");
  el.hidden = false;
  toastTimer = setTimeout(() => (el.hidden = true), isError ? 6000 : 3000);
}

function parseRoute() {
  const [raw = "", rawId = ""] = location.hash.replace(/^#\/?/, "").split("/");
  return { raw, view: resolveRoute(state.dashboard?.spec, raw), id: rawId ? decodeURIComponent(rawId) : null };
}

// ---- rendering -------------------------------------------------------------

function viewHTML() {
  const { data, route, filters } = state;
  if (!data || !state.dashboard) {
    return state.error
      ? `<div class="empty"><p class="empty-title">Can't load the dashboard</p><p>${esc(state.error)}</p><button class="btn primary" type="button" data-action="refresh">Try again</button></div>`
      : `<div class="loading" aria-busy="true">Loading the latest readings…</div>`;
  }
  if (route.view === "nodes") {
    const nodeId = selectedNodeId(data, route.id);
    const points = state.history.get(nodeId + "|" + state.range)?.points || [];
    return renderNodes(data, { nodeId, range: state.range, points });
  }
  if (route.view === "projects") return route.id ? renderProjectDetail(data, route.id) : renderProjectList(data, filters.projects);
  if (route.view === "services") return renderServices(data, filters.services);
  if (route.view === "tasks") return renderTasks(data, filters.tasks);
  if (route.view === "activity") return renderActivity(data, filters.activity);
  if (route.view === "tailnet") return renderTailnet(data);
  if (route.view === "layout") {
    if (!state.canPropose) return `<div class="empty"><p class="empty-title">You can view this dashboard but not propose changes</p><p>Ask the owner for the propose role.</p></div>`;
    if (state.preview) return `<div class="empty"><p class="empty-title">Close the proposal preview to edit the layout</p></div>`;
    if (!state.layout) state.layout = loadEditor(state.dashboard);
    return renderLayoutEditor(state.layout, data, state.widgetCatalog, { history: historyPoints });
  }
  if (route.view === "catalog") {
    // Until the full catalog arrives, list the overview's cards (they carry no usage notes).
    const catalog = state.catalog || { services: data.catalog?.services || [], pending: data.catalog?.pending || 0 };
    return route.id ? renderCatalogCard(data, catalog, route.id) : renderCatalog(data, catalog, filters.catalog);
  }
  const page = pageOf(state.dashboard.spec, route.view);
  if (!page) return "";
  const edit = state.canPropose && !state.preview ? `<p class="page-edit"><a class="text-link" href="#layout" data-edit-page="${esc(page.id)}">Edit this page</a></p>` : "";
  return renderPage(page, data, { history: historyPoints }) + edit;
}

function render() {
  // Re-drawing between a press and its release would swallow the click; draw right after it instead.
  if (state.pointerDown) {
    state.pendingRender = true;
    return;
  }
  const root = $("#view");
  const active = document.activeElement;
  const keep = active && root.contains(active) && active.id ? { id: active.id, start: active.selectionStart, end: active.selectionEnd } : null;
  const html = previewBanner(state.preview) + viewHTML();
  // Most polls change nothing on pages without live numbers: leave the DOM (and scroll, selection) alone.
  if (html !== state.lastHTML || !root.firstChild) {
    root.innerHTML = html;
    state.lastHTML = html;
  }
  if (keep) {
    const el = document.getElementById(keep.id);
    if (el) {
      el.focus();
      if (typeof keep.start === "number" && el.setSelectionRange) el.setSelectionRange(keep.start, keep.end);
    }
  }
  state.pendingRender = false;
  renderChrome();
}

function renderNav() {
  const spec = state.dashboard?.spec;
  if (!spec) return;
  const hidden = prefs().hiddenPages.filter((id) => id !== state.route.view);
  const key = JSON.stringify([spec.title, spec.nav, (spec.pages || []).map((p) => [p.id, p.title]), hidden]);
  if (state.navKey === key) return;
  state.navKey = key;
  $("#nav").innerHTML = navHTML(spec, hidden);
  $("#brand-name").textContent = spec.title;
  $("#brand-mark").textContent = spec.title.trim().charAt(0).toUpperCase() || "L";
}

function setBadge(id, value, kind = "count") {
  const el = document.getElementById("nav-badge-" + id);
  if (!el) return;
  el.textContent = value || "";
  el.className = kind === "count" ? "nav-count" : "nav-badge " + kind;
  el.hidden = !value;
}

function renderChrome() {
  const { data, route } = state;
  renderNav();
  $$(".nav a[data-nav]").forEach((a) => {
    if (a.dataset.nav === route.view) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  });
  const spec = state.dashboard?.spec;
  document.title = `${pageTitle(spec, route.view)} · ${spec?.title || "LabMon"}`;
  renderConnection();
  if (!data) return;
  renderViewer(data.viewer);
  setBadge("nodes", (data.nodes || []).length);
  setBadge("services", failedServiceCount(data), "is-problem");
  setBadge("projects", (data.projects || []).length);
  setBadge("catalog", data.catalog?.pending || 0, "is-warn");
  setBadge("tasks", (data.tasks || []).filter((t) => t.status !== "done").length);
  const landing = landingId(spec);
  if (!BUILTIN_PAGES[landing]) {
    const items = attentionItems(data);
    setBadge(landing, items.length, items.some((i) => i.level === "problem") ? "is-problem" : "is-warn");
  }
}

// With an access policy, the hub says who Tailscale identifies you as and your role.
function renderViewer(viewer) {
  const el = $("#viewer");
  const readOnly = Boolean(viewer?.identified) && viewer.role !== "write";
  state.canPropose = !viewer?.identified || viewer.role === "write" || viewer.role === "propose";
  document.body.classList.toggle("is-readonly", readOnly);
  el.classList.toggle("is-open", Boolean(viewer) && !viewer.identified);
  if (viewer && !viewer.identified) {
    // No access policy: say so, since anyone on the tailnet can change projects and tasks.
    el.hidden = false;
    el.textContent = "Open to your whole tailnet";
    el.title = "This hub has no access policy, so any device that can reach it can edit. Add \"access\" to the hub config.";
    return;
  }
  el.hidden = !viewer?.identified;
  if (el.hidden) return;
  el.textContent = `${viewer.name || viewer.login || "Unknown"} · ${viewer.role || "no access"}`;
  el.title = `Signed in through Tailscale as ${viewer.login || "an unknown device"}${viewer.node ? " on " + viewer.node : ""}`;
}

function renderConnection() {
  const el = $("#connection");
  if (state.error && state.data) {
    el.className = "connection is-down";
    el.textContent = `Reconnecting… last update ${ago(state.lastSuccess)}`;
  } else if (state.lastSuccess && !prefs().refreshSeconds) {
    el.className = "connection";
    el.textContent = `Paused · updated ${ago(state.lastSuccess)}`;
  } else if (state.lastSuccess) {
    el.className = "connection is-live";
    el.textContent = `Live · updated ${ago(state.lastSuccess)}`;
  } else {
    el.className = "connection";
    el.textContent = state.error ? "Offline" : "Connecting…";
  }
}

// Re-render unless the user is typing or choosing in a form control; then wait.
function renderSoon() {
  const active = document.activeElement;
  const busy = active && $("#view").contains(active) && /^(INPUT|SELECT|TEXTAREA)$/.test(active.tagName) && active.type !== "checkbox";
  if (busy || $("#editor").open) state.pendingRender = true;
  else render();
}

// ---- data ------------------------------------------------------------------

const historyPoints = (node, range) => state.history.get(node + "|" + range)?.points || [];

// [node, range] pairs the current page charts: the node view, or a page's metric widgets.
function historyWanted() {
  if (!state.data) return [];
  if (state.route.view === "nodes") {
    const node = selectedNodeId(state.data, state.route.id);
    return node ? [[node, state.range]] : [];
  }
  if (state.route.view === "layout") {
    const known = new Set((state.data.nodes || []).map((n) => n.id));
    const page = state.layout && pageOf(state.layout.draft, state.layout.page);
    return historyNeeds(page).filter(([node]) => known.has(node));
  }
  const known = new Set((state.data.nodes || []).map((n) => n.id));
  const wanted = historyNeeds(pageOf(state.dashboard?.spec, state.route.view)).filter(([node]) => known.has(node));
  return [...new Map(wanted.map((pair) => [pair.join("|"), pair])).values()];
}

async function loadHistory() {
  const view = state.route.view;
  const due = historyWanted().filter(([node, range]) => {
    const cached = state.history.get(node + "|" + range);
    return !cached || Date.now() - cached.at >= (HISTORY_MAX_AGE_MS[range] || 30000);
  });
  if (!due.length) return;
  await Promise.all(
    due.map(async ([node, range]) => {
      try {
        const result = await api.history(node, range);
        state.history.set(node + "|" + range, { at: Date.now(), points: result.points || [] });
      } catch {
        // History is decoration; the live values still show.
      }
    }),
  );
  if (state.route.view === view) renderSoon();
}

// A new applied layout (e.g. an agent ran `labmon dashboard apply`) re-renders at once.
function adoptDashboard(dashboard) {
  if (state.preview || !dashboard?.spec) return false;
  const changed = !state.dashboard || state.dashboard.version !== dashboard.version;
  state.dashboard = { version: dashboard.version, spec: dashboard.spec };
  if (changed) state.route = parseRoute();
  return changed;
}

// The widget catalog, once, for the layout editor.
async function loadWidgetCatalog() {
  if (state.route.view !== "layout" || state.widgetCatalog) return;
  try {
    state.widgetCatalog = await api.widgetCatalog();
    render();
  } catch (error) {
    toast(`Can't load the widget catalog: ${error.message}`, true);
  }
}

// The full catalog is fetched only while its page is open.
async function loadCatalog() {
  if (state.route.view !== "catalog") return;
  try {
    state.catalog = await api.catalog();
    if (state.route.view === "catalog") renderSoon();
  } catch {
    // The overview's card list still shows.
  }
}

async function refresh({ fromPoll = false } = {}) {
  if (state.refreshing) return;
  state.refreshing = true;
  $("#refresh").disabled = true;
  try {
    const data = await api.overview();
    if (!Array.isArray(data.nodes) || !Array.isArray(data.projects)) throw new Error("The tracker sent an incomplete response.");
    state.data = { tasks: [], activity: [], ...data };
    const layoutChanged = adoptDashboard(data.dashboard);
    state.error = "";
    state.lastSuccess = Date.now();
    if (fromPoll && !layoutChanged) renderSoon();
    else render();
    loadHistory();
    loadCatalog();
    loadWidgetCatalog();
  } catch (error) {
    state.error = error.message;
    if (state.data) renderConnection();
    else render();
    if (!fromPoll) toast(error.message, true);
  } finally {
    state.refreshing = false;
    $("#refresh").disabled = false;
  }
}

// ---- events ----------------------------------------------------------------

const editor = createEditor({ getData: () => state.data, onSaved: () => refresh(), toast });
const find = (kind, id) => (state.data?.[kind] || []).find((x) => x.id === id);
const currentProject = () => (state.route.view === "projects" ? state.route.id : null);

async function proposeLayout() {
  const ed = state.layout;
  const local = localProblems(ed.draft, state.widgetCatalog);
  if (!ed.note.trim()) local.push({ path: "note", message: "write a short note: what changed and why" });
  if (local.length) {
    ed.problems = local;
    render();
    return;
  }
  ed.busy = true;
  render();
  try {
    ed.result = await api.proposeLayout({ spec: ed.draft, note: ed.note.trim(), baseVersion: ed.base });
    ed.problems = [];
    toast("Proposal sent. Apply it on the hub to make it live.");
  } catch (error) {
    ed.problems = error.problems || [{ path: "", message: error.message }];
  } finally {
    ed.busy = false;
    saveEditor(ed);
    render();
  }
}

async function copyFrom(selector) {
  const input = $(selector);
  if (!input) return;
  input.focus();
  input.select();
  try {
    await navigator.clipboard.writeText(input.value);
  } catch {
    document.execCommand?.("copy"); // plain http on a tailnet has no clipboard API
  }
  toast("Copied");
}

document.addEventListener("click", (event) => {
  const sortButton = event.target.closest("[data-sort-nodes]");
  if (sortButton) {
    updatePrefs({ nodeSort: nextSort(prefs().nodeSort, sortButton.dataset.sortNodes) });
    render();
    return;
  }
  const layoutControl = event.target.closest("[data-layout]");
  if (layoutControl && state.layout && state.widgetCatalog) {
    const name = layoutControl.dataset.layout;
    if (name === "propose") proposeLayout();
    else if (name === "reset") {
      clearEditor();
      state.layout = newEditor(state.dashboard);
      render();
    } else if (layoutClick(layoutControl, state.layout, state.widgetCatalog, state.data, $("#view"))) render();
    return;
  }
  const editPage = event.target.closest("[data-edit-page]");
  if (editPage && state.dashboard) {
    if (!state.layout) state.layout = loadEditor(state.dashboard);
    state.layout.page = editPage.dataset.editPage;
    state.layout.widget = null;
    saveEditor(state.layout);
  }
  const copy = event.target.closest("[data-copy]");
  if (copy) {
    copyFrom(copy.dataset.copy);
    return;
  }
  const action = event.target.closest("[data-action]");
  if (action) {
    const { action: name, id, project, status } = action.dataset;
    if (name === "refresh") refresh();
    if (name === "new-project") editor.open("project", null);
    if (name === "edit-project") editor.open("project", find("projects", id));
    if (name === "new-task") editor.open("task", null, { projectId: project || currentProject() || undefined, status });
    if (name === "edit-task") editor.open("task", find("tasks", id));
    if (name === "new-note") editor.open("note", null, { projectId: project || currentProject() || undefined });
    if (name === "clear-project-filters") {
      state.filters.projects = defaultProjectFilters();
      render();
    }
    return;
  }
  const range = event.target.closest("[data-range]");
  if (range) {
    state.range = range.dataset.range;
    render();
    loadHistory();
    return;
  }
  const row = event.target.closest("tr[data-href]");
  if (row && !event.target.closest("a, button")) {
    location.hash = row.dataset.href;
    return;
  }
  const serviceFilter = event.target.closest("[data-filter-service]");
  if (serviceFilter) {
    state.filters.services.status = serviceFilter.dataset.filterService;
    render();
    return;
  }
  const statusFilter = event.target.closest("[data-filter-status]");
  if (statusFilter) {
    state.filters.projects.status = statusFilter.dataset.filterStatus;
    render();
  }
});

const FILTER_INPUTS = {
  "project-search": ["projects", "q"],
  "project-node": ["projects", "node"],
  "task-search": ["tasks", "q"],
  "task-project": ["tasks", "project"],
  "activity-search": ["activity", "q"],
  "activity-project": ["activity", "project"],
  "activity-notes": ["activity", "notesOnly"],
  "service-search": ["services", "q"],
  "service-node": ["services", "node"],
  "catalog-search": ["catalog", "q"],
  "catalog-kind": ["catalog", "kind"],
};

function onFilter(event) {
  const target = FILTER_INPUTS[event.target.id];
  if (!target) return;
  const [group, key] = target;
  state.filters[group][key] = event.target.type === "checkbox" ? event.target.checked : event.target.value;
  render();
}

const inLayout = (el) => state.route.view === "layout" && state.layout && state.widgetCatalog && (el.dataset.layoutField || el.dataset.opt);

$("#view").addEventListener("input", (event) => {
  // Text typed into the layout editor updates the draft at once; the page redraws when the field is left.
  if (inLayout(event.target)) {
    layoutInput(event.target, state.layout, state.widgetCatalog, $("#view"));
    return;
  }
  if (event.target.tagName === "INPUT" && event.target.type !== "checkbox") onFilter(event);
});
$("#view").addEventListener("change", async (event) => {
  if (inLayout(event.target)) {
    if (layoutInput(event.target, state.layout, state.widgetCatalog, $("#view"))) render();
    return;
  }
  if (event.target.tagName === "SELECT" || event.target.type === "checkbox") onFilter(event);
  const taskId = event.target.dataset.moveTask;
  const task = taskId && find("tasks", taskId);
  if (!task) return;
  event.target.disabled = true;
  try {
    await api.updateTask(task.id, { status: event.target.value, revision: task.revision });
    toast("Task moved");
  } catch (error) {
    toast(error.message, true);
  }
  event.target.blur();
  refresh();
});
$("#view").addEventListener("focusout", () => {
  setTimeout(() => {
    if (state.pendingRender && !$("#view").contains(document.activeElement)) render();
  }, 0);
});
$("#editor").addEventListener("close", () => state.pendingRender && render());
// "toggle" does not bubble, so listen while it is captured.
$("#view").addEventListener(
  "toggle",
  (event) => {
    const id = event.target.dataset?.proposal;
    if (!id) return;
    const open = state.filters.catalog.open;
    if (event.target.open) open.add(id);
    else open.delete(id);
  },
  true,
);
$("#refresh").addEventListener("click", () => refresh());

document.addEventListener("pointerdown", () => (state.pointerDown = true), true);
const pointerUp = () => {
  state.pointerDown = false;
  setTimeout(() => state.pendingRender && renderSoon(), 0); // after the click has been handled
};
document.addEventListener("pointerup", pointerUp, true);
document.addEventListener("pointercancel", pointerUp, true);
$("#view").addEventListener("focusin", (event) => {
  if (event.target.matches?.("[data-select-all]")) event.target.select();
});

// ---- view settings, sidebar and shortcuts --------------------------------------

let pollTimer = null;
function schedulePoll() {
  clearInterval(pollTimer);
  const seconds = prefs().refreshSeconds;
  pollTimer = seconds ? setInterval(() => !document.hidden && refresh({ fromPoll: true }), seconds * 1000) : null;
  renderConnection();
}

const navItems = () => (state.dashboard?.spec?.nav || []).map((id) => [id, pageTitle(state.dashboard.spec, id)]);

function openSettings() {
  $("#settings-body").innerHTML = settingsHTML(prefs(), navItems(), { canEditLayout: state.canPropose && !state.preview });
  if (!$("#settings").open) $("#settings").showModal();
}

$("#settings-open").addEventListener("click", openSettings);
$("#settings-reset").addEventListener("click", () => {
  resetPrefs();
  applyPrefs();
  schedulePoll();
  openSettings();
  state.navKey = "";
  render();
});
$("#settings-form").addEventListener("change", (event) => {
  const form = event.currentTarget;
  const t = event.target;
  const checked = (name) => [...form.querySelectorAll(`input[name="${name}"]`)].filter((b) => b.checked).map((b) => b.value);
  if (t.name === "theme" || t.name === "density" || t.name === "tempUnit") updatePrefs({ [t.name]: t.value });
  else if (t.name === "refreshSeconds") {
    updatePrefs({ refreshSeconds: Number(t.value) });
    schedulePoll();
  } else if (t.name === "nodeColumns") updatePrefs({ nodeColumns: checked("nodeColumns") });
  else if (t.name === "navShown") {
    const shown = new Set(checked("navShown"));
    updatePrefs({ hiddenPages: navItems().map(([id]) => id).filter((id) => !shown.has(id)) });
  }
  applyPrefs();
  state.navKey = "";
  render();
});
$("#settings").addEventListener("click", (event) => {
  if (event.target.closest("[data-close-settings]")) $("#settings").close();
});

function toggleSidebar() {
  updatePrefs({ sidebarCollapsed: !prefs().sidebarCollapsed });
  applyPrefs();
}
$("#sidebar-hide").addEventListener("click", toggleSidebar);
$("#sidebar-show").addEventListener("click", toggleSidebar);

function openHelp() {
  $("#help-body").innerHTML = helpHTML();
  $("#help").showModal();
}
$("#help-open").addEventListener("click", openHelp);

document.addEventListener(
  "keydown",
  shortcutHandler(
    {
      go: (route) => (location.hash = route ? "#" + route : "#" + landingId(state.dashboard?.spec)),
      refresh: () => refresh(),
      customize: openSettings,
      toggleSidebar,
      help: openHelp,
      search: () => $("#view input[type=search]")?.focus(),
    },
    { anyDialogOpen: () => [...document.querySelectorAll("dialog")].some((d) => d.open) },
  ),
);

window.addEventListener("hashchange", () => {
  state.route = parseRoute();
  render();
  window.scrollTo(0, 0);
  loadHistory();
  loadCatalog();
  loadWidgetCatalog();
});

document.addEventListener("visibilitychange", () => {
  if (!document.hidden) refresh({ fromPoll: true });
});

// ?proposal=<id> previews a proposed layout with live data; nothing is applied.
async function start() {
  const proposal = new URLSearchParams(location.search).get("proposal");
  if (proposal) {
    try {
      const preview = await api.dashboard(proposal);
      state.preview = preview;
      state.dashboard = { version: preview.version, spec: preview.spec };
    } catch (error) {
      toast(`Can't load proposal ${proposal}: ${error.message}`, true);
    }
  }
  state.route = parseRoute();
  render();
  refresh();
}

start();
schedulePoll();
setInterval(renderConnection, 5000);
