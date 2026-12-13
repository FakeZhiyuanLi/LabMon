// Entry point: routing, polling, rendering and event wiring.

import { api } from "./api.js";
import { ago, esc, pct, rate, temp, num, isNum } from "./format.js";
import { icon } from "./icons.js";
import { searchEntities, resultsHTML } from "./jump.js";
import { attentionItems } from "./health.js";
import { $, $$, sparkReadout, sparkIndexAt } from "./ui.js";
import { BUILTIN_PAGES, resolveRoute, pageOf, pageTitle, navHTML, renderPage, historyNeeds, previewBanner, landingId } from "./dashboard.js";
import { renderNodes, selectedNodeId } from "./nodes.js";
import { renderProjectList, renderProjectDetail, renderProjectPanel, defaultProjectFilters } from "./projects.js";
import { renderTasks, defaultTaskFilters } from "./tasks.js";
import { renderActivity, defaultActivityFilters, expandedNotes } from "./activity.js";
import { renderAgents, renderAgentPanel, agentsNeedingYou } from "./agents.js";
import { renderServices, defaultServiceFilters, failedServiceCount } from "./services.js";
import { renderTailnet } from "./tailnet.js";
import { renderCatalog, renderCatalogCard, defaultCatalogFilters } from "./catalog.js";
import { loadPrefs, prefs, updatePrefs, resetPrefs, applyPrefs, settingsHTML, nextSort, AGENTS_REFRESH, AGENTS_WINDOW } from "./prefs.js";
import { loadEditor, newEditor, clearEditor, saveEditor, renderLayoutEditor, layoutClick, layoutInput, localProblems } from "./layout.js";
import { shortcutHandler, helpHTML } from "./shortcuts.js";
import { renderSettings, settingsInput, cloneValues } from "./settings.js";
import { renderDetail, parseHistoryKey, historyUrl } from "./detail.js";
import { renderBreakdown, TREND_KEY, PROCESS_SORT, TOTAL_KINDS } from "./breakdown.js";
import { defaultProcessView, nextProcessSort } from "./processes.js";
import { renderMetric, METRIC_KINDS, METRIC_PROCESSES } from "./metric.js";
import { createEditor } from "./editor.js";
import { nodeFilters } from "./nodefilter.js";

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
  settings: { data: null, draft: null, error: "", saving: false, testing: false, testResult: null }, // the Settings page
  processes: defaultProcessView(), // the process view of the node being looked at
  breakdown: null, // the total whose breakdown is open: { kind, nodeIds, processes: Map }
  chartHover: null, // the chart under the pointer, whose readout a poll should not redraw away
  metric: null, // the node resource whose panel is open: { kind, node, range, processes, loading }
  breakdownPending: false, // a side panel update held back while a chart in it is read
  detailBack: null, // the breakdown or project to return to from a service's history
  project: null, // the project open in the side panel
  agent: null, // the coding agent open in the side panel, and its history once loaded
  agentDetail: null,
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

// #view, #view/id, and #nodes/id/<resource> for a node page with a resource panel open.
function parseRoute() {
  const [raw = "", rawId = "", rawSub = ""] = location.hash.replace(/^#\/?/, "").split("/");
  return { raw, view: resolveRoute(state.dashboard?.spec, raw), id: rawId ? decodeURIComponent(rawId) : null, sub: rawSub ? decodeURIComponent(rawSub) : null };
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
    return renderNodes(data, { nodeId, range: state.range, points, processes: nodeId === state.processes.node ? state.processes : null });
  }
  if (route.view === "projects") return route.id ? renderProjectDetail(data, route.id) : renderProjectList(data, filters.projects);
  if (route.view === "services") return renderServices(data, filters.services);
  if (route.view === "tasks") return renderTasks(data, filters.tasks);
  if (route.view === "activity") return renderActivity(data, filters.activity);
  if (route.view === "agents") {
    if (!windowedAgents()) queueMicrotask(loadAgents); // the overview carries the default window; fetch the chosen one
    return renderAgents(withAgents(data), { wall: route.id === "wall", refreshSeconds: prefs().agentsRefreshSeconds, refreshChoices: AGENTS_REFRESH,
      windowSeconds: prefs().agentsWindowSeconds, windowChoices: AGENTS_WINDOW });
  }
  if (route.view === "tailnet") return renderTailnet(data);
  if (route.view === "settings") return renderSettings(state.settings, route.id || "");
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
  renderProjectBody();
  renderAgentBody();
  refreshAgentTip();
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
  const waiting = data ? agentsNeedingYou(data).length : 0;
  // On a monitor or in a background tab, the title says how many agents wait for you.
  document.title = `${waiting ? `(${waiting}) ` : ""}${pageTitle(spec, route.view)} · ${spec?.title || "LabMon"}`;
  document.body.classList.toggle("is-wall", route.view === "agents" && route.id === "wall");
  renderConnection();
  if (!data) return;
  renderViewer(data.viewer);
  renderAlertsChip(data);
  setBadge("nodes", (data.nodes || []).length);
  setBadge("services", failedServiceCount(data), "is-problem");
  setBadge("projects", (data.projects || []).length);
  setBadge("catalog", data.catalog?.pending || 0, "is-warn");
  setBadge("settings", data.hub?.issues || 0, data.hub?.level === "problem" ? "is-problem" : "is-warn");
  setBadge("tasks", (data.tasks || []).filter((t) => t.status !== "done").length);
  setBadge("agents", waiting || data.agents?.finished || 0, waiting ? "is-warn" : "count");
  const landing = landingId(spec);
  if (!BUILTIN_PAGES[landing]) {
    const items = attentionItems(data);
    setBadge(landing, items.length, items.some((i) => i.level === "problem") ? "is-problem" : "is-warn");
  }
}

// With an access policy, the hub says who Tailscale identifies you as and your role.
const initials = (name) =>
  (name || "?")
    .split(/[\s@._-]+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((w) => w[0].toUpperCase())
    .join("") || "?";

function renderViewer(viewer) {
  const el = $("#viewer");
  const readOnly = Boolean(viewer?.identified) && viewer.role !== "write";
  state.canPropose = !viewer?.identified || viewer.role === "write" || viewer.role === "propose";
  document.body.classList.toggle("is-readonly", readOnly);
  // An open hub takes settings and alert mutes only from the hub machine: no mute buttons elsewhere.
  document.body.classList.toggle("is-hub-only", Boolean(viewer && !viewer.identified && viewer.settingsNote));
  el.classList.toggle("is-open", Boolean(viewer) && !viewer.identified);
  let html = "";
  if (viewer && !viewer.identified) {
    // No access policy: say so, since anyone who can reach the hub can change projects and tasks.
    const scope = viewer.scope === "network" ? "your network" : "your tailnet";
    html = `<span class="viewer-text"><b>Open to ${scope}</b><small>no access policy</small></span>`;
    el.title = "This hub has no access policy, so any device that can reach it can edit projects and tasks (settings only from the hub machine). Add \"access\" to the hub config.";
  } else if (viewer?.identified) {
    const tags = viewer.tags || [];
    const name = (tags.length && viewer.node) || viewer.name || viewer.login || "Unknown";
    html = `<span class="avatar" aria-hidden="true">${esc(initials(name))}</span><span class="viewer-text"><b>${esc(name)}</b><small>${esc(viewer.role || "no access")}</small></span>`;
    el.title = tags.length
      ? `Tagged device ${viewer.node || ""} (${tags.join(", ")}): its role comes from its tags`
      : `Signed in through Tailscale as ${viewer.login || "an unknown device"}${viewer.node ? " on " + viewer.node : ""}`;
  }
  el.hidden = !html;
  if (el.dataset.html !== html) {
    el.innerHTML = html;
    el.dataset.html = html;
  }
}

function renderAlertsChip(data) {
  const chip = $("#alerts-chip");
  const firing = (data?.alerts?.firing || []).filter((x) => !x.muted).length; // muted alerts send nothing, so they do not count
  chip.classList.toggle("is-firing", firing > 0);
  chip.href = "#" + landingId(state.dashboard?.spec);
  chip.title = firing ? `${firing} alert${firing === 1 ? "" : "s"} firing now` : "No alerts firing";
  $("#alerts-count").textContent = String(firing);
}

function renderConnection() {
  const el = $("#connection");
  let kind = "";
  let word = state.error ? "Offline" : "Connecting";
  let detail = "";
  if (state.error && state.data) [kind, word, detail] = ["is-down", "Reconnecting", ago(state.lastSuccess)];
  else if (state.lastSuccess && !prefs().refreshSeconds) [kind, word, detail] = ["is-paused", "Paused", ago(state.lastSuccess)];
  else if (state.lastSuccess) [kind, word, detail] = ["is-live", "Live", ago(state.lastSuccess)];
  el.className = `live-pill ${kind}`;
  el.title = detail ? `Last update ${detail}` : "";
  const html = `<span class="live-dot" aria-hidden="true"></span><b>${esc(word)}</b>${detail ? `<small>${esc(detail)}</small>` : ""}`;
  if (el.innerHTML !== html) el.innerHTML = html;
}

// Re-render unless the user is typing or choosing in a form control; then wait.
function renderSoon() {
  const active = document.activeElement;
  const busy = active && $("#view").contains(active) && /^(INPUT|SELECT|TEXTAREA)$/.test(active.tagName) && active.type !== "checkbox";
  // A redraw under a resting pointer would hide a chart's readout: wait until it leaves the chart.
  const reading = state.chartHover && $("#view").contains(state.chartHover);
  if (busy || reading || $("#editor").open) state.pendingRender = true;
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

// LabMon's settings, while its page is open. Unsaved edits are kept; a clean draft follows the hub.
async function loadSettings() {
  if (state.route.view !== "settings") return;
  const view = state.settings;
  try {
    const data = await api.settings();
    const clean = !view.draft || !view.data || JSON.stringify(view.draft) === JSON.stringify(view.data.values);
    view.data = data;
    view.error = "";
    if (clean) view.draft = cloneValues(data.values);
  } catch (error) {
    view.error = error.message;
  }
  if (state.route.view === "settings") renderSoon();
}

async function settingsAction(name) {
  const view = state.settings;
  if (!view.data) return;
  if (name === "discard") {
    view.draft = cloneValues(view.data.values);
    render();
  } else if (name === "save") {
    view.saving = true;
    render();
    try {
      const body = { changes: view.draft, revision: view.data.revision };
      let result;
      try {
        result = await api.saveSettings(body);
      } catch (error) {
        // Shorter history deletes data for good: the hub asks first, and the person must say yes.
        if (error.code !== "confirm_needed") throw error;
        if (!confirm(`${error.message}\n\nSave anyway?`)) return;
        result = await api.saveSettings({ ...body, confirm: true });
      }
      toast(result.changed.length ? `Saved ${result.changed.length} change${result.changed.length === 1 ? "" : "s"}; the previous file is kept as ${result.backup}` : "Nothing changed");
      view.draft = null;
      await loadSettings();
    } catch (error) {
      toast(error.message, true);
      if (error.status === 409) {
        view.draft = null;
        await loadSettings();
      }
    } finally {
      view.saving = false;
      render();
    }
  } else if (name === "test") {
    view.testing = true;
    render();
    try {
      view.testResult = await api.testNotification();
      toast(view.testResult.allOk ? "Test notification sent" : "Some targets failed", !view.testResult.allOk);
    } catch (error) {
      toast(error.message, true);
    } finally {
      view.testing = false;
      render();
    }
  }
}

// The busiest processes of the node being looked at, refreshed with every poll while its page is open.
async function loadProcesses() {
  const nodeId = state.route.view === "nodes" && state.data ? selectedNodeId(state.data, state.route.id) : null;
  const view = state.processes;
  if (!nodeId) return;
  if (view.node !== nodeId) Object.assign(view, { node: nodeId, data: null, error: "" });
  try {
    view.data = await api.processes(nodeId);
    view.error = "";
  } catch (error) {
    view.error = error.message;
  }
  if (state.route.view === "nodes") renderSoon();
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
    loadSettings();
    loadProcesses();
    if (state.breakdown) {
      renderBreakdownBody();
      loadBreakdown();
    }
    if (state.metric) {
      renderMetricBody();
      loadMetric();
    }
    openRouteMetric();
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

// Mutes: keep a node's alert messages back for some hours, or end that early.
async function muteNode(node, hours) {
  try {
    await api.addMute({ node, hours });
    toast(`Alerts on ${node} muted for ${hours < 24 ? `${hours} h` : `${hours / 24} day${hours === 24 ? "" : "s"}`}`);
  } catch (error) {
    toast(error.message, true);
  }
  refresh();
}

async function unmute(id) {
  try {
    await api.removeMute(id);
    toast("Unmuted");
  } catch (error) {
    toast(error.message, true);
  }
  refresh();
}

async function setProjectStatus(project, status) {
  if (!project) return;
  try {
    await api.updateProject(project.id, { status, revision: project.revision });
    toast(status === "archived" ? `${project.name} archived. Restore it from its page any time.` : `${project.name} restored`);
  } catch (error) {
    toast(error.message, true);
  }
  refresh();
}

// The detail panel for a service or container (rows with data-history).
let detailRequest = 0;
// A chart read in the side panel's previous content (closed with Esc, say) must not hold back the next one.
function forgetDrawerHover() {
  if (state.chartHover && $("#detail").contains(state.chartHover)) state.chartHover = null;
  state.breakdownPending = false;
}
function backLabel(back) {
  if (back.project) return (state.data?.projects || []).find((p) => p.id === back.project)?.name || "the project";
  return TOTAL_TITLES[back.kind] || "the totals";
}
const backButton = () =>
  state.detailBack ? `<button type="button" class="btn ghost small detail-back" data-total-back>← Back to ${esc(backLabel(state.detailBack))}</button>` : "";
async function openDetail(key) {
  const target = parseHistoryKey(key);
  if (!target) return;
  if (state.breakdown) state.detailBack = { kind: state.breakdown.kind, nodeIds: state.breakdown.nodeIds };
  else if (state.project) state.detailBack = { project: state.project };
  state.breakdown = null;
  state.metric = null;
  state.project = null;
  state.agent = null;
  forgetDrawerHover();
  $("#detail").classList.remove("drawer-wide");
  $("#detail-kind").textContent = "History";
  const dialog = $("#detail");
  const request = ++detailRequest;
  $("#detail-body").innerHTML = backButton() + renderDetail(null);
  if (!dialog.open) dialog.showModal();
  let record;
  try {
    record = await api.itemHistory(historyUrl(target));
  } catch (error) {
    record = { error: error.message };
  }
  if (request === detailRequest) $("#detail-body").innerHTML = backButton() + renderDetail(record);
}

// The breakdown behind a total on the home page (breakdown.js), kept live while it is open.
const TOTAL_TITLES = { nodes: "nodes", cpu: "CPU", memory: "memory", disk: "disk", network: "network", services: "services", environments: "containers and VMs" };
let breakdownHTML = "";
function breakdownNodes() {
  const all = state.data?.nodes || [];
  const ids = state.breakdown?.nodeIds;
  return ids ? all.filter((n) => ids.includes(n.id)) : all;
}
function renderBreakdownBody() {
  const view = state.breakdown;
  if (!view || !$("#detail").open) return;
  if (state.chartHover && $("#detail").contains(state.chartHover)) {
    state.breakdownPending = true;
    return;
  }
  state.breakdownPending = false;
  const html = renderBreakdown(view.kind, breakdownNodes(), {
    processes: view.processes,
    history: (id) => state.history.get(id + "|24h")?.points || [],
  });
  if (html === breakdownHTML) return;
  const body = $("#detail-body");
  const top = body.scrollTop;
  body.innerHTML = html;
  body.scrollTop = top;
  breakdownHTML = html;
}
async function loadBreakdown() {
  const view = state.breakdown;
  if (!view) return;
  const nodes = breakdownNodes().filter((n) => n.status === "online" || n.status === "stale");
  const jobs = [];
  if (TREND_KEY[view.kind]) {
    for (const n of nodes) {
      const cached = state.history.get(n.id + "|24h");
      if (cached && Date.now() - cached.at < HISTORY_MAX_AGE_MS["24h"]) continue;
      jobs.push(api.history(n.id, "24h").then((r) => state.history.set(n.id + "|24h", { at: Date.now(), points: r.points || [] })).catch(() => {}));
    }
  }
  if (PROCESS_SORT[view.kind]) {
    for (const n of nodes) {
      jobs.push(api.processes(n.id).then((r) => view.processes.set(n.id, r)).catch(() => view.processes.set(n.id, { available: false })));
    }
  }
  if (!jobs.length) return;
  await Promise.all(jobs);
  if (state.breakdown === view) renderBreakdownBody();
}
function openTotal(kind, nodeIds = null) {
  if (!TOTAL_KINDS.includes(kind)) return;
  state.breakdown = { kind, nodeIds, processes: new Map() };
  state.metric = null;
  state.project = null;
  state.agent = null;
  state.detailBack = null;
  forgetDrawerHover();
  $("#detail").classList.remove("drawer-wide");
  breakdownHTML = "";
  $("#detail-kind").textContent = "Breakdown";
  ++detailRequest; // a history that is still loading must not replace this
  const dialog = $("#detail");
  if (!dialog.open) dialog.showModal();
  renderBreakdownBody();
  $("#detail-body").scrollTop = 0;
  loadBreakdown();
}

// A project, opened from its card (projects.js), kept current while open.
let projectHTML = "";
function renderProjectBody() {
  if (!state.project || !state.data || !$("#detail").open) return;
  const html = renderProjectPanel(state.data, state.project);
  if (html === projectHTML) return;
  const body = $("#detail-body");
  const top = body.scrollTop;
  body.innerHTML = html;
  body.scrollTop = top;
  projectHTML = html;
}
function openProject(id) {
  if (!(state.data?.projects || []).some((p) => p.id === id)) return;
  state.agent = null;
  state.breakdown = null;
  state.metric = null;
  state.detailBack = null;
  state.project = id;
  projectHTML = "";
  forgetDrawerHover();
  ++detailRequest; // a history that is still loading must not replace this
  $("#detail").classList.remove("drawer-wide");
  $("#detail-kind").textContent = "Project";
  const dialog = $("#detail");
  if (!dialog.open) dialog.showModal();
  renderProjectBody();
  $("#detail-body").scrollTop = 0;
}

// One coding agent (agents.js): what its hooks reported and its history, kept live while open.
let agentHTML = "";
function renderAgentBody() {
  if (!state.agent || !state.data || !$("#detail").open) return;
  const html = renderAgentPanel(withAgents(state.data), state.agent, state.agentDetail, { loading: !state.agentDetail });
  if (html === agentHTML) return;
  const body = $("#detail-body");
  const top = body.scrollTop;
  body.innerHTML = html;
  body.scrollTop = top;
  agentHTML = html;
}
async function loadAgentDetail() {
  const id = state.agent;
  if (!id) return;
  try {
    const detail = await api.agentSession(id);
    if (state.agent === id) {
      state.agentDetail = detail;
      renderAgentBody();
    }
  } catch {
    // an agent that ended long ago: the panel shows what the page has
  }
}
function openAgent(id) {
  if (!((withAgents(state.data || {}).agents || {}).sessions || []).some((s) => s.id === id)) return;
  state.breakdown = null;
  state.metric = null;
  state.project = null;
  state.detailBack = null;
  state.agent = id;
  state.agentDetail = null;
  agentHTML = "";
  hideAgentTip();
  forgetDrawerHover();
  ++detailRequest;
  $("#detail").classList.remove("drawer-wide");
  $("#detail-kind").textContent = "Agent";
  const dialog = $("#detail");
  if (!dialog.open) dialog.showModal();
  renderAgentBody();
  $("#detail-body").scrollTop = 0;
  loadAgentDetail();
}

// The hover card of an agent's hour strip: whichever stretch is under the pointer (or nearest, for thin ones).
let agentTipAt = null;
function agentTip() {
  let tip = document.getElementById("agent-tip");
  if (!tip) {
    tip = document.createElement("div");
    tip.id = "agent-tip";
    tip.className = "agent-tip";
    tip.setAttribute("role", "tooltip");
    // A popover sits in the top layer, so the card shows over the side panel too.
    if (tip.showPopover) tip.popover = "manual";
    tip.hidden = true;
    document.body.append(tip);
  }
  return tip;
}
function setTipShown(tip, shown) {
  if (tip.hidden === !shown) return;
  tip.hidden = !shown;
  if (!tip.showPopover) return;
  if (shown) tip.showPopover();
  else if (tip.matches(":popover-open")) tip.hidePopover();
}
function hideAgentTip() {
  agentTipAt = null;
  const tip = document.getElementById("agent-tip");
  if (tip) setTipShown(tip, false);
}
function showAgentTip(x, y) {
  const under = document.elementFromPoint(x, y);
  const area = under?.closest?.("[data-agent-strip]");
  if (!area) return hideAgentTip();
  agentTipAt = { x, y };
  let best = null, gap = 7;
  for (const seg of area.querySelectorAll(".seg[data-tip]")) {
    const r = seg.getBoundingClientRect();
    const d = x < r.left ? r.left - x : x > r.right ? x - r.right : 0;
    if (d < gap || (d === 0 && gap === 0)) [best, gap] = [seg, d];
  }
  const tip = agentTip();
  if (!best) return setTipShown(tip, false);
  const [first, ...rest] = best.dataset.tip.split("\n");
  tip.replaceChildren(Object.assign(document.createElement("strong"), { textContent: first }),
    ...rest.map((line) => Object.assign(document.createElement("span"), { textContent: line })));
  tip.dataset.state = [...best.classList].find((c) => c.startsWith("seg-"))?.slice(4) || "";
  setTipShown(tip, true);
  const box = tip.getBoundingClientRect();
  const top = area.getBoundingClientRect().top;
  const left = Math.min(Math.max(8, x - box.width / 2), innerWidth - box.width - 8);
  tip.style.left = `${left}px`;
  tip.style.top = `${top - box.height - 8 < 8 ? area.getBoundingClientRect().bottom + 8 : top - box.height - 8}px`;
}
// After a refresh redraws the strip, the card follows the new data under the same pointer.
function refreshAgentTip() {
  if (agentTipAt) showAgentTip(agentTipAt.x, agentTipAt.y);
}
document.addEventListener("pointermove", (event) => {
  if (event.pointerType === "touch") return;
  if (event.target.closest?.("[data-agent-strip]")) showAgentTip(event.clientX, event.clientY);
  else if (agentTipAt) hideAgentTip();
});
document.addEventListener("pointerdown", (event) => {
  if (event.pointerType === "touch" && event.target.closest?.("[data-agent-strip]")) showAgentTip(event.clientX, event.clientY);
  else if (agentTipAt && !event.target.closest?.("[data-agent-strip]")) hideAgentTip();
});
addEventListener("scroll", hideAgentTip, true);

// One node's resource, expanded (metric.js): a large chart over a chosen range, kept live while open.
let metricHTML = "";
const metricNode = () => (state.data?.nodes || []).find((n) => n.id === state.metric?.node);
const onNodePage = (nodeId) => state.route.view === "nodes" && selectedNodeId(state.data || {}, state.route.id) === nodeId;
function renderMetricBody() {
  const view = state.metric;
  if (!view || !$("#detail").open) return;
  if (state.chartHover && $("#detail").contains(state.chartHover)) {
    state.breakdownPending = true;
    return;
  }
  state.breakdownPending = false;
  const node = metricNode();
  const html = backButton() + renderMetric(view.kind, node, {
    range: view.range,
    points: historyPoints(view.node, view.range),
    loading: !state.history.has(view.node + "|" + view.range),
    processes: view.processes,
    onNodePage: onNodePage(view.node),
  });
  if (html === metricHTML) return;
  const body = $("#detail-body");
  const top = body.scrollTop;
  body.innerHTML = html;
  body.scrollTop = top;
  metricHTML = html;
}
async function loadMetric() {
  const view = state.metric;
  if (!view) return;
  const jobs = [];
  const cached = state.history.get(view.node + "|" + view.range);
  if (!cached || Date.now() - cached.at >= (HISTORY_MAX_AGE_MS[view.range] || 30000)) {
    jobs.push(api.history(view.node, view.range).then((r) => state.history.set(view.node + "|" + view.range, { at: Date.now(), points: r.points || [] })).catch(() => {}));
  }
  if (METRIC_PROCESSES[view.kind]) {
    // The node page already fetches this node's processes every poll; elsewhere, fetch them here.
    if (state.processes.node === view.node && state.processes.data) view.processes = state.processes.data;
    else jobs.push(api.processes(view.node).then((r) => (view.processes = r)).catch(() => (view.processes = { available: false })));
  }
  if (!jobs.length) return;
  await Promise.all(jobs);
  if (state.metric === view) renderMetricBody();
}
function openMetric(kind, nodeId, range = null) {
  if (!METRIC_KINDS[kind] || !(state.data?.nodes || []).some((n) => n.id === nodeId)) return;
  if (state.breakdown) state.detailBack = { kind: state.breakdown.kind, nodeIds: state.breakdown.nodeIds };
  else if (!state.metric) state.detailBack = null;
  state.breakdown = null;
  state.project = null;
  state.agent = null;
  const keep = state.metric && state.metric.node === nodeId ? state.metric.range : null;
  state.metric = { kind, node: nodeId, range: range || keep || (onNodePage(nodeId) ? state.range : "24h"), processes: null };
  metricHTML = "";
  forgetDrawerHover();
  $("#detail-kind").textContent = "Chart";
  ++detailRequest; // a history that is still loading must not replace this
  const dialog = $("#detail");
  dialog.classList.add("drawer-wide");
  if (!dialog.open) dialog.showModal();
  // On the node's own page the address names the open chart, so it can be shared or reloaded.
  if (onNodePage(nodeId)) {
    history.replaceState(null, "", `#nodes/${encodeURIComponent(nodeId)}/${kind}`);
    state.route = parseRoute();
  }
  renderMetricBody();
  $("#detail-body").scrollTop = 0;
  loadMetric();
}
// #nodes/<id>/<resource> opens that resource's panel once the data is in.
function openRouteMetric() {
  const { view, id, sub } = state.route;
  if (view !== "nodes" || !sub || !state.data || $("#detail").open) return;
  const nodeId = selectedNodeId(state.data, id);
  if (nodeId && METRIC_KINDS[sub]) openMetric(sub, nodeId);
  else history.replaceState(null, "", `#nodes${nodeId ? "/" + encodeURIComponent(nodeId) : ""}`);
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
  const procSort = event.target.closest("[data-sort-proc]");
  if (procSort) {
    state.processes.sort = nextProcessSort(state.processes.sort, procSort.dataset.sortProc);
    render();
    return;
  }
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
  const total = event.target.closest("[data-total]");
  if (total) {
    openTotal(total.dataset.total, total.dataset.totalNodes ? total.dataset.totalNodes.split(",") : null);
    return;
  }
  const rangeSet = event.target.closest("[data-metric-set-range]");
  if (rangeSet && state.metric) {
    state.metric.range = rangeSet.dataset.metricSetRange;
    renderMetricBody();
    loadMetric();
    return;
  }
  const metric = event.target.closest("[data-metric]");
  if (metric && (!event.target.closest("a, button") || event.target.closest("a, button") === metric)) {
    openMetric(metric.dataset.metric, metric.dataset.metricNode, metric.dataset.metricRange || null);
    return;
  }
  if (event.target.closest("[data-total-back]") && state.detailBack) {
    if (state.detailBack.project) openProject(state.detailBack.project);
    else openTotal(state.detailBack.kind, state.detailBack.nodeIds);
    return;
  }
  // An agent card opens its panel, unless the click was on one of its links or controls, or selected text.
  const agentCard = event.target.closest("[data-agent-open]");
  if (agentCard && !event.defaultPrevented && !event.target.closest("a, button, input, select, textarea, label, summary, [data-agent-strip]")
      && !(event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) && !String(getSelection?.() || "").length) {
    openAgent(agentCard.dataset.agentOpen);
    return;
  }
  // A project card opens its panel; its name is a real link, so a modified click still opens the page in a new tab.
  const projectCard = event.target.closest("[data-project-open]");
  if (projectCard && !event.defaultPrevented) {
    const control = event.target.closest("a, button, input, select, textarea, summary");
    const modified = event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0;
    const selecting = !control && String(getSelection?.() || "").length > 0;
    if ((!control || control.matches("[data-project-link]")) && !modified && !selecting) {
      event.preventDefault();
      openProject(projectCard.dataset.projectOpen);
      return;
    }
  }
  const historyRow = event.target.closest("[data-history]");
  if (historyRow && (!event.target.closest("a, button") || event.target.closest("a, button") === historyRow)) {
    openDetail(historyRow.dataset.history);
    return;
  }
  const settingsButton = event.target.closest("[data-settings-action]");
  if (settingsButton) {
    settingsAction(settingsButton.dataset.settingsAction);
    return;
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
    if (name === "archive-project" || name === "restore-project") setProjectStatus(find("projects", id), name === "archive-project" ? "archived" : "active");
    if (name === "new-task") editor.open("task", null, { projectId: project || currentProject() || undefined, status });
    if (name === "edit-task") editor.open("task", find("tasks", id));
    if (name === "new-note") editor.open("note", null, { projectId: project || currentProject() || undefined });
    if (name === "mute-node") muteNode(id, Number(action.dataset.hours));
    if (name === "unmute") unmute(id);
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
  const row = event.target.closest("tr[data-href], td[data-href]"); // a metric cell links to its chart, the rest of the row to the node
  if (row && !event.target.closest("a, button")) {
    location.hash = row.dataset.href;
    return;
  }
  const nodeStatus = event.target.closest("[data-node-filter=status]");
  if (nodeStatus) {
    nodeFilters(nodeStatus.dataset.nodeScope).status = nodeStatus.dataset.nodeValue;
    render();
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
  "service-group": ["services", "group"],
  "catalog-search": ["catalog", "q"],
  "catalog-kind": ["catalog", "kind"],
};

function onFilter(event) {
  const { nodeScope, nodeFilter } = event.target.dataset;
  if (nodeScope && nodeFilter) {
    // The node filters of the Nodes page or one node-grid widget (nodefilter.js).
    nodeFilters(nodeScope)[nodeFilter] = event.target.value;
    render();
    return;
  }
  const target = FILTER_INPUTS[event.target.id];
  if (!target) return;
  const [group, key] = target;
  state.filters[group][key] = event.target.type === "checkbox" ? event.target.checked : event.target.value;
  render();
}

const inLayout = (el) => state.route.view === "layout" && state.layout && state.widgetCatalog && (el.dataset.layoutField || el.dataset.opt);

const inSettings = (el) => state.route.view === "settings" && state.settings.draft && (el.dataset.setting || el.dataset.rule);

$("#view").addEventListener("input", (event) => {
  if (inSettings(event.target)) {
    settingsInput(event.target, state.settings.draft);
    return;
  }
  if (event.target.id === "process-search") {
    state.processes.q = event.target.value;
    render();
    return;
  }
  // Text typed into the layout editor updates the draft at once; the page redraws when the field is left.
  if (inLayout(event.target)) {
    layoutInput(event.target, state.layout, state.widgetCatalog, $("#view"));
    return;
  }
  if (event.target.tagName === "INPUT" && event.target.type !== "checkbox") onFilter(event);
});
$("#view").addEventListener("change", async (event) => {
  if (event.target.matches?.("[data-agents-window]")) {
    updatePrefs({ agentsWindowSeconds: Number(event.target.value) });
    loadAgents();
    return;
  }
  if (event.target.matches?.("[data-agents-rate]")) {
    updatePrefs({ agentsRefreshSeconds: Number(event.target.value) });
    scheduleAgentsPoll();
    render();
    return;
  }
  if (inSettings(event.target)) {
    if (settingsInput(event.target, state.settings.draft)) render();
    return;
  }
  if (event.target.id === "process-group") {
    state.processes.group = event.target.checked;
    render();
    return;
  }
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
// Notes opened with "Full note" stay open across the re-render each poll (activity.js expandedNotes).
document.addEventListener(
  "toggle",
  (event) => {
    const id = event.target.dataset?.note;
    if (id === undefined) return;
    if (event.target.open) expandedNotes.add(id);
    else expandedNotes.delete(id);
  },
  true,
);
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

// Rows and tiles that open a panel are focusable; Enter or Space opens them like a click.
function activateKey(event) {
  if (event.key !== "Enter" && event.key !== " ") return;
  const el = event.target;
  if (!el.matches?.("[data-history], [data-metric], [data-agent-open]") || /^(A|BUTTON)$/.test(el.tagName)) return;
  event.preventDefault();
  if (el.dataset.agentOpen) return openAgent(el.dataset.agentOpen);
  if (el.dataset.metric) openMetric(el.dataset.metric, el.dataset.metricNode, el.dataset.metricRange || null);
  else openDetail(el.dataset.history);
}
$("#view").addEventListener("keydown", activateKey);
$("#detail").addEventListener("keydown", activateKey);
$("#detail").addEventListener("close", () => {
  if ($("#detail").open) return; // reopened before this queued event arrived
  state.breakdown = null;
  state.metric = null;
  state.project = null;
  state.agent = null;
  state.detailBack = null;
  breakdownHTML = "";
  metricHTML = "";
  projectHTML = "";
  agentHTML = "";
  state.agentDetail = null;
  forgetDrawerHover();
  $("#detail").classList.remove("drawer-wide");
  if (state.route.view === "nodes" && state.route.sub) {
    history.replaceState(null, "", `#nodes${state.route.id ? "/" + encodeURIComponent(state.route.id) : ""}`);
    state.route = parseRoute();
  }
});
$("#detail").addEventListener("click", (event) => {
  if (event.target === event.currentTarget || event.target.closest("a[href^='#']")) $("#detail").close(); // backdrop or an in-app link
});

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
  scheduleAgentsPoll();
}

// The Agents page looks for news more often than the rest (every 5 s by default), fetching only the agents.
// Paused refresh pauses it too.
let agentsTimer = null;
let agentsLoading = false;
// The agents for the window chosen on the page (prefs.agentsWindowSeconds), kept apart from the overview's default.
function windowedAgents() {
  return state.agentsWindow && state.agentsWindow.seconds === prefs().agentsWindowSeconds ? state.agentsWindow.agents : null;
}
function withAgents(data) {
  return windowedAgents() ? { ...data, agents: windowedAgents() } : data;
}
async function loadAgents() {
  if (agentsLoading || !state.data || document.hidden) return;
  agentsLoading = true;
  try {
    const seconds = prefs().agentsWindowSeconds;
    const agents = await api.agents(seconds);
    if (state.data) {
      state.agentsWindow = { seconds, agents };
      renderSoon();
    }
    if (state.agent && $("#detail").open) await loadAgentDetail();
  } catch {
    // the regular poll reports connection problems
  } finally {
    agentsLoading = false;
  }
}
function scheduleAgentsPoll() {
  clearInterval(agentsTimer);
  agentsTimer = null;
  const seconds = prefs().agentsRefreshSeconds;
  // Always ticking while refresh is on, and looking only while the Agents page is open: the route can settle after this runs.
  if (prefs().refreshSeconds && seconds) agentsTimer = setInterval(() => state.route?.view === "agents" && loadAgents(), seconds * 1000);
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
  } else if (t.name === "agentsWindowSeconds") {
    updatePrefs({ agentsWindowSeconds: Number(t.value) });
  } else if (t.name === "agentsRefreshSeconds") {
    updatePrefs({ agentsRefreshSeconds: Number(t.value) });
    scheduleAgentsPoll();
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

function renderRailToggle() {
  const collapsed = prefs().sidebarCollapsed;
  const button = $("#sidebar-hide");
  button.innerHTML = icon(collapsed ? "expand" : "collapse");
  button.title = `${collapsed ? "Expand" : "Collapse"} the sidebar ([)`;
  button.setAttribute("aria-label", `${collapsed ? "Expand" : "Collapse"} the sidebar`);
}
function toggleSidebar() {
  updatePrefs({ sidebarCollapsed: !prefs().sidebarCollapsed });
  applyPrefs();
  renderRailToggle();
}
$("#sidebar-hide").addEventListener("click", toggleSidebar);
renderRailToggle();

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
      search: () => ($("#view input[type=search]") || $("#jump")).focus(),
    },
    { anyDialogOpen: () => [...document.querySelectorAll("dialog")].some((d) => d.open) },
  ),
);

window.addEventListener("hashchange", () => {
  if ($("#detail").open) $("#detail").close(); // the side panel belongs to the page it was opened on
  const before = state.route;
  state.route = parseRoute();
  render();
  scheduleAgentsPoll();
  // Opening a resource panel by address keeps the page where it is.
  if (!(before.view === state.route.view && before.id === state.route.id)) window.scrollTo(0, 0);
  openRouteMetric();
  loadHistory();
  loadCatalog();
  loadWidgetCatalog();
  loadSettings();
  loadProcesses();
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

// ---- top bar: icons, clock and search ----------------------------------------------

for (const el of $$("[data-icon]")) el.innerHTML = icon(el.dataset.icon);

function tick() {
  const now = new Date();
  $("#clock-time").textContent = now.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
  const offset = -now.getTimezoneOffset() / 60;
  $("#clock-zone").textContent = `UTC${offset >= 0 ? "+" : "−"}${Math.abs(offset)}`;
}
tick();
setInterval(tick, 1000);

const jump = { results: [], active: 0 };
const jumpInput = $("#jump");
const jumpList = $("#jump-results");
function showJump(open) {
  jumpList.hidden = !open;
  jumpInput.setAttribute("aria-expanded", String(open));
}
function drawJump() {
  jumpList.innerHTML = resultsHTML(jump.results, jump.active);
  jumpInput.setAttribute("aria-activedescendant", jump.results.length ? `jump-${jump.active}` : "");
  showJump(Boolean(jumpInput.value.trim()));
}
function goJump(index) {
  const hit = jump.results[index];
  if (!hit) return;
  location.hash = hit.href;
  jumpInput.value = "";
  showJump(false);
  jumpInput.blur();
}
jumpInput.addEventListener("input", () => {
  jump.results = searchEntities(state.data, state.dashboard?.spec, jumpInput.value);
  jump.active = 0;
  drawJump();
});
jumpInput.addEventListener("keydown", (event) => {
  if (event.key === "ArrowDown" || event.key === "ArrowUp") {
    event.preventDefault();
    const n = jump.results.length || 1;
    jump.active = (jump.active + (event.key === "ArrowDown" ? 1 : -1) + n) % n;
    drawJump();
  } else if (event.key === "Enter") {
    event.preventDefault();
    goJump(jump.active);
  } else if (event.key === "Escape") {
    jumpInput.value = "";
    showJump(false);
    jumpInput.blur();
  }
});
jumpInput.addEventListener("blur", () => setTimeout(() => showJump(false), 150));
jumpList.addEventListener("click", (event) => {
  const link = event.target.closest("[data-jump-index]");
  if (!link) return;
  event.preventDefault();
  goJump(Number(link.dataset.jumpIndex));
});
document.addEventListener("keydown", (event) => {
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
    event.preventDefault();
    jumpInput.focus();
    jumpInput.select();
  }
});

// Hovering a chart (on a page or in the side panel) shows the value under the pointer, when it was,
// and what else was happening then (ui.js sparkReadout). Touch works by dragging along the chart.
document.addEventListener("pointermove", (event) => {
  const wrap = event.target.closest?.(".spark-wrap");
  if (!wrap) return;
  state.chartHover = wrap;
  const count = wrap.dataset.values.split(",").length;
  const box = wrap.getBoundingClientRect();
  const fraction = Math.min(1, Math.max(0, (event.clientX - box.left) / box.width));
  // Points sit by their time (ui.js sparkLayout), so the nearest one is found by position.
  const xs = (wrap.dataset.x || "").split(",").map(Number);
  const placed = xs.length === count && xs.every(Number.isFinite);
  const i = placed ? sparkIndexAt(xs, fraction) : Math.round(fraction * (count - 1));
  const html = sparkReadout(wrap.dataset, i);
  if (!html) return;
  const cursor = wrap.querySelector(".spark-cursor");
  const dot = wrap.querySelector(".spark-dot");
  const tip = wrap.querySelector(".spark-tip");
  const x = (placed ? xs[i] : i / (count - 1)) * box.width;
  const value = Number(wrap.dataset.values.split(",")[i]);
  const top = Number(wrap.dataset.top) || 1;
  const height = Number(wrap.dataset.height) || 44;
  tip.innerHTML = html;
  tip.hidden = cursor.hidden = false;
  cursor.style.left = `${x}px`;
  if (dot) {
    dot.style.left = `${x}px`;
    dot.style.top = `${height - 2 - (Math.min(value, top) / top) * (height - 4)}px`;
    dot.hidden = false;
  }
  const half = tip.offsetWidth / 2;
  tip.style.left = `${Math.min(Math.max(x, half), Math.max(half, box.width - half))}px`;
});
document.addEventListener("pointerout", (event) => {
  const wrap = event.target.closest?.(".spark-wrap");
  if (!wrap || wrap.contains(event.relatedTarget)) return;
  for (const part of wrap.querySelectorAll(".spark-cursor, .spark-dot, .spark-tip")) part.hidden = true;
  if (state.chartHover !== wrap) return;
  state.chartHover = null;
  if (state.breakdownPending) {
    renderBreakdownBody(); // catch up on what arrived while reading
    renderMetricBody();
  }
  if (state.pendingRender) renderSoon();
});

start();
schedulePoll();
setInterval(renderConnection, 5000);
