// Run with: node --test tests/js/
// View settings, the sortable node table, shortcuts and the layout editor's pure edits.
import test from "node:test";
import assert from "node:assert/strict";
import { sanitize, nextSort, settingsHTML, DEFAULTS, updatePrefs, resetPrefs } from "../../assets/js/prefs.js";
import { temp, setTempUnit } from "../../assets/js/format.js";
import { nodeTable, sortNodes } from "../../assets/js/nodes.js";
import { temperatureLevel } from "../../assets/js/health.js";
import { shortcutHandler, helpHTML } from "../../assets/js/shortcuts.js";
import { move, slugify, addPage, removePage, newWidget, setOption, localProblems, renderLayoutEditor, layoutClick, newEditor } from "../../assets/js/layout.js";
import { resolveRoute, navHTML } from "../../assets/js/dashboard.js";

test("settings fall back to defaults for anything unknown", () => {
  assert.deepEqual(sanitize(null), JSON.parse(JSON.stringify(DEFAULTS)));
  const p = sanitize({ theme: "neon", density: "compact", tempUnit: "f", refreshSeconds: 7, nodeColumns: ["uptime", "cpu", "bogus"], nodeSort: { key: "rm -rf", dir: "asc" }, hiddenPages: ["tailnet", 3] });
  assert.equal(p.theme, "system");
  assert.equal(p.density, "compact");
  assert.equal(p.tempUnit, "f");
  assert.equal(p.refreshSeconds, 15);
  assert.deepEqual(p.nodeColumns, ["cpu", "uptime"]); // known columns only, in table order
  assert.deepEqual(p.nodeSort, { key: "", dir: "desc" });
  assert.deepEqual(p.hiddenPages, ["tailnet"]);
});

test("sorting cycles: biggest first, smallest first, then the hub's order", () => {
  let s = nextSort({ key: "", dir: "desc" }, "cpu");
  assert.deepEqual(s, { key: "cpu", dir: "desc" });
  s = nextSort(s, "cpu");
  assert.deepEqual(s, { key: "cpu", dir: "asc" });
  assert.deepEqual(nextSort(s, "cpu"), { key: "", dir: "desc" });
  assert.deepEqual(nextSort(s, "name"), { key: "name", dir: "asc" });
});

const nodes = [
  { id: "a", name: "a", status: "online", role: "Long role text", metrics: { cpuPercent: 10, temperatureC: 91 }, services: [] },
  { id: "b", name: "b", status: "online", metrics: { cpuPercent: 50 }, services: [{ name: "x", state: "failed" }] },
  { id: "c", name: "c", status: "offline", metrics: {}, services: [] },
];

test("node sort puts missing values last either way", () => {
  assert.deepEqual(sortNodes(nodes, { key: "temperature", dir: "desc" }).map((n) => n.id), ["a", "b", "c"]);
  assert.deepEqual(sortNodes(nodes, { key: "temperature", dir: "asc" }).map((n) => n.id), ["a", "b", "c"]);
  assert.deepEqual(sortNodes(nodes, { key: "cpu", dir: "desc" }).map((n) => n.id), ["b", "a", "c"]);
  // Services: a node without a service list sorts last; failed services count most.
  assert.deepEqual(sortNodes(nodes, { key: "services", dir: "desc" }).map((n) => n.id), ["b", "a", "c"]);
});

test("the node table shows only the chosen columns, a temperature column and the full role on hover", () => {
  const html = nodeTable(nodes, { columns: ["cpu", "temperature"], sort: { key: "cpu", dir: "desc" } });
  assert.equal((html.match(/<th scope="col"/g) || []).length, 3);
  assert.match(html, /aria-sort="descending"/);
  assert.match(html, /temp-problem[^>]*>91 °C/);
  assert.match(html, /title="a — Long role text"/);
  assert.match(html, /colspan="2"/); // the offline node spans the chosen metric columns
  assert.equal(temperatureLevel(85), "warn");
});

test("temperatures follow the chosen unit", () => {
  setTempUnit("f");
  assert.equal(temp(100), "212 °F");
  setTempUnit("c");
  assert.equal(temp(100), "100 °C");
  assert.equal(temp(null), "—");
  updatePrefs({ tempUnit: "f" });
  assert.equal(temp(0), "32 °F");
  resetPrefs();
  assert.equal(temp(0), "0 °C");
});

test("the settings dialog lists columns and sidebar pages", () => {
  const html = settingsHTML(sanitize({ hiddenPages: ["tailnet"] }), [["home", "Home"], ["tailnet", "Tailnet"]], { canEditLayout: true });
  assert.match(html, /name="nodeColumns" value="temperature" checked/);
  assert.match(html, /name="navShown" value="home" checked/);
  assert.match(html, /name="navShown" value="tailnet">/);
  assert.match(html, /href="#layout"/);
  assert.doesNotMatch(settingsHTML(DEFAULTS, [], {}), /#layout/);
});

test("hidden pages leave the nav; the editor route resolves", () => {
  const spec = { nav: ["home", "nodes", "tailnet"], pages: [{ id: "home", title: "Home", widgets: [] }] };
  assert.doesNotMatch(navHTML(spec, ["tailnet"]), /#tailnet/);
  assert.equal(resolveRoute(spec, "layout"), "layout");
});

test("shortcuts: g then a letter, single keys, never while typing", () => {
  const calls = [];
  const actions = { go: (r) => calls.push("go:" + r), refresh: () => calls.push("refresh"), customize: () => calls.push("customize"), toggleSidebar: () => calls.push("sidebar"), help: () => calls.push("help"), search: () => calls.push("search") };
  const handle = shortcutHandler(actions, { now: () => 1000 });
  const key = (k, target = { tagName: "BODY" }) => handle({ key: k, target, preventDefault() {} });
  key("g");
  key("n");
  key("r");
  key("?");
  key("r", { tagName: "INPUT" });
  assert.deepEqual(calls, ["go:nodes", "refresh", "help"]);
  assert.match(helpHTML(), /<kbd>g<\/kbd> <kbd>c<\/kbd>/);
});

const catalog = {
  widgets: {
    "metric-chart": { description: "One metric", options: { node: { type: "node", required: true }, metric: { type: "enum", values: ["cpuPercent", "temperatureC"], required: true }, range: { type: "enum", values: ["1h", "24h"] } } },
    links: { description: "Links", options: { items: { type: "links", required: true } } },
    text: { description: "Note", options: { body: { type: "text", required: true } } },
  },
  common_widget_options: { title: { type: "string" }, width: { type: "enum", values: ["full", "half"] } },
  metrics: { cpuPercent: "CPU", temperatureC: "Temperature" },
};
const data = { nodes: [{ id: "alpha", name: "alpha" }], projects: [] };

test("layout edits: move, pages, widgets and options", () => {
  assert.deepEqual(move([1, 2, 3], 0, 1), [2, 1, 3]);
  assert.deepEqual(move([1, 2, 3], 0, -1), [1, 2, 3]);
  assert.equal(slugify("Lab & Network!", new Set()), "lab-network");
  assert.equal(slugify("Home", new Set(["home"])), "home-2");
  assert.equal(slugify("2024 plans", new Set()), "page-2024-plans");
  assert.ok(slugify("x".repeat(80), new Set()).length <= 32);
  const draft = { title: "LabMon", nav: ["home", "nodes"], pages: [{ id: "home", title: "Home", widgets: [] }] };
  const id = addPage(draft, "Nodes"); // "nodes" is a built-in page, so the id must differ
  assert.equal(id, "nodes-2");
  assert.deepEqual(draft.nav, ["home", "nodes", "nodes-2"]);
  removePage(draft, id);
  assert.deepEqual(draft.nav, ["home", "nodes"]);
  const w = newWidget("metric-chart", catalog, data);
  assert.deepEqual(w, { type: "metric-chart", node: "alpha", metric: "cpuPercent" });
  setOption(w, "range", catalog.widgets["metric-chart"].options.range, "24h");
  setOption(w, "title", catalog.common_widget_options.title, "");
  assert.deepEqual(w, { type: "metric-chart", node: "alpha", metric: "cpuPercent", range: "24h" });
  setOption(w, "range", catalog.widgets["metric-chart"].options.range, "");
  assert.equal("range" in w, false);
});

test("missing required options are flagged before sending", () => {
  const draft = { title: "", nav: ["home"], pages: [{ id: "home", title: "Home", widgets: [newWidget("links", catalog, data), newWidget("text", catalog, data)] }] };
  const paths = localProblems(draft, catalog).map((p) => p.path);
  assert.deepEqual(paths, ["title", "pages[0].widgets[0].items", "pages[0].widgets[1].body"]);
});

test("the editor escapes titles and moves the sidebar", () => {
  const live = { version: 4, spec: { schema: 1, title: "Lab<b>", nav: ["home", "nodes"], pages: [{ id: "home", title: "<i>Home</i>", widgets: [] }] } };
  const ed = newEditor(live);
  const html = renderLayoutEditor(ed, data, catalog, { history: () => [] });
  assert.ok(html.includes("Lab&lt;b&gt;") && html.includes("&lt;i&gt;Home&lt;/i&gt;"));
  assert.ok(!html.includes("<i>Home</i>"));
  const button = { dataset: { layout: "nav-down", index: "0" } };
  assert.equal(layoutClick(button, ed, catalog, data, { querySelector: () => null }), true);
  assert.deepEqual(ed.draft.nav, ["nodes", "home"]);
  assert.deepEqual(live.spec.nav, ["home", "nodes"]); // the live spec is never touched
});
