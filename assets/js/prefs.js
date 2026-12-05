// View settings for this browser: theme, density, units, refresh rate, node-table columns,
// sidebar pages. Stored in localStorage only; the hub never sees them.

import { esc, setTempUnit } from "./format.js";

const KEY = "labmon.prefs.v1";

export const NODE_COLUMNS = [
  ["status", "Status"],
  ["cpu", "CPU"],
  ["memory", "Memory"],
  ["disk", "Disk"],
  ["network", "Network"],
  ["temperature", "Temperature"],
  ["services", "Services"],
  ["uptime", "Uptime"],
];
export const SORT_KEYS = ["name", ...NODE_COLUMNS.map(([id]) => id)];
const THEMES = ["system", "dark", "light"];
const DENSITIES = ["comfortable", "compact"];
const REFRESH = [15, 30, 60, 0];
// The Agents page fetches only the agents' states, so it can afford to look often.
export const AGENTS_REFRESH = [1, 2, 5, 10, 15, 30];
// How far back the Agents page looks: which agents it lists and how long their strips are (the hub keeps three days).
export const AGENTS_WINDOW = [[3600, "1 h"], [21600, "6 h"], [43200, "12 h"], [86400, "24 h"], [259200, "3 days"]];

export const DEFAULTS = Object.freeze({
  theme: "system",
  density: "comfortable",
  tempUnit: "c",
  refreshSeconds: 15,
  agentsRefreshSeconds: 5,
  agentsWindowSeconds: 21600,
  nodeColumns: NODE_COLUMNS.map(([id]) => id),
  nodeSort: { key: "", dir: "desc" },
  hiddenPages: [],
  sidebarCollapsed: false,
});

const fresh = () => JSON.parse(JSON.stringify(DEFAULTS));

// Anything unknown or malformed falls back to the default, so an old or hand-edited value never breaks the page.
export function sanitize(raw) {
  const p = fresh();
  if (!raw || typeof raw !== "object") return p;
  if (THEMES.includes(raw.theme)) p.theme = raw.theme;
  if (DENSITIES.includes(raw.density)) p.density = raw.density;
  if (raw.tempUnit === "f") p.tempUnit = "f";
  if (REFRESH.includes(raw.refreshSeconds)) p.refreshSeconds = raw.refreshSeconds;
  if (AGENTS_REFRESH.includes(raw.agentsRefreshSeconds)) p.agentsRefreshSeconds = raw.agentsRefreshSeconds;
  if (AGENTS_WINDOW.some(([s]) => s === raw.agentsWindowSeconds)) p.agentsWindowSeconds = raw.agentsWindowSeconds;
  if (Array.isArray(raw.nodeColumns)) {
    const known = NODE_COLUMNS.map(([id]) => id);
    p.nodeColumns = known.filter((id) => raw.nodeColumns.includes(id));
  }
  if (raw.nodeSort && SORT_KEYS.includes(raw.nodeSort.key)) p.nodeSort = { key: raw.nodeSort.key, dir: raw.nodeSort.dir === "asc" ? "asc" : "desc" };
  if (Array.isArray(raw.hiddenPages)) p.hiddenPages = raw.hiddenPages.filter((x) => typeof x === "string" && x.length <= 40).slice(0, 40);
  p.sidebarCollapsed = raw.sidebarCollapsed === true;
  return p;
}

const storage = () => {
  try {
    return globalThis.localStorage || null;
  } catch {
    return null; // storage can be blocked; settings then last for this page only
  }
};

let current = fresh();

export const prefs = () => current;

export function loadPrefs() {
  try {
    current = sanitize(JSON.parse(storage()?.getItem(KEY) || "null"));
  } catch {
    current = fresh();
  }
  setTempUnit(current.tempUnit);
  return current;
}

export function updatePrefs(changes) {
  current = sanitize({ ...current, ...changes });
  setTempUnit(current.tempUnit);
  try {
    storage()?.setItem(KEY, JSON.stringify(current));
  } catch {
    // Quota or privacy mode: keep the settings for this page only.
  }
  return current;
}

export const resetPrefs = () => updatePrefs(fresh());

// Clicking a column header: biggest first, then smallest first, then back to the hub's order.
export function nextSort(sort, key) {
  if (sort.key !== key) return { key, dir: key === "name" ? "asc" : "desc" };
  const first = key === "name" ? "asc" : "desc";
  if (sort.dir === first) return { key, dir: first === "asc" ? "desc" : "asc" };
  return { key: "", dir: "desc" };
}

// Theme, density and the collapsed sidebar are attributes the stylesheet reads.
export function applyPrefs(doc = document) {
  const root = doc.documentElement;
  if (current.theme === "system") delete root.dataset.theme;
  else root.dataset.theme = current.theme;
  root.dataset.density = current.density;
  doc.body?.classList.toggle("sidebar-collapsed", current.sidebarCollapsed);
}

const radios = (name, options, value) =>
  `<div class="segmented" role="radiogroup">` +
  options
    .map(([v, text]) => `<label class="seg-option"><input type="radio" name="${name}" value="${esc(v)}"${String(v) === String(value) ? " checked" : ""}><span>${esc(text)}</span></label>`)
    .join("") +
  `</div>`;

const checks = (name, options, chosen) =>
  `<div class="check-grid">` +
  options
    .map(([v, text]) => `<label><input type="checkbox" name="${name}" value="${esc(v)}"${chosen.includes(v) ? " checked" : ""}> ${esc(text)}</label>`)
    .join("") +
  `</div>`;

// The Customize dialog's body. `navItems` is [[id, title], ...] from the live layout.
export function settingsHTML(p, navItems, { canEditLayout = false } = {}) {
  const shown = navItems.filter(([id]) => !p.hiddenPages.includes(id)).map(([id]) => id);
  return (
    `<p class="muted-note">These settings are saved in this browser only.</p>` +
    `<div class="setting"><span class="setting-label">Theme</span>${radios("theme", [["system", "System"], ["dark", "Dark"], ["light", "Light"]], p.theme)}</div>` +
    `<div class="setting"><span class="setting-label">Density</span>${radios("density", [["comfortable", "Comfortable"], ["compact", "Compact"]], p.density)}</div>` +
    `<div class="setting"><span class="setting-label">Temperature</span>${radios("tempUnit", [["c", "°C"], ["f", "°F"]], p.tempUnit)}</div>` +
    `<div class="setting"><span class="setting-label">Refresh</span>${radios("refreshSeconds", [[15, "15 s"], [30, "30 s"], [60, "1 min"], [0, "Paused"]], p.refreshSeconds)}</div>` +
    `<div class="setting"><span class="setting-label">Agents page</span>${radios("agentsRefreshSeconds", AGENTS_REFRESH.map((s) => [s, s + " s"]), p.agentsRefreshSeconds)}</div>` +
    `<div class="setting"><span class="setting-label">Agents shown</span>${radios("agentsWindowSeconds", AGENTS_WINDOW, p.agentsWindowSeconds)}</div>` +
    `<fieldset class="setting-group"><legend>Node table columns</legend>${checks("nodeColumns", NODE_COLUMNS, p.nodeColumns)}</fieldset>` +
    `<div class="setting-group"><span class="setting-label">LabMon itself</span><p class="muted-note">Its health, alert rules, poll interval and setup details are shared by everyone.</p>` +
    `<a class="btn small" href="#settings" data-close-settings>LabMon settings…</a></div>` +
    `<fieldset class="setting-group"><legend>Pages in the sidebar</legend>${checks("navShown", navItems, shown)}` +
    `<p class="muted-note">Hidden pages still open from links and keyboard shortcuts.</p></fieldset>` +
    (canEditLayout
      ? `<div class="setting-group"><span class="setting-label">Dashboard layout</span><p class="muted-note">Pages, widgets and the sidebar order are shared by everyone. Changes become a proposal that is applied on the hub.</p>` +
        `<a class="btn small" href="#layout" data-close-settings>Edit layout…</a></div>`
      : "")
  );
}
