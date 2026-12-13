// Run with: node --test tests/js/
// Long node lists: tags, the node-grid's own selection, the reader's filters, problems first.
import test from "node:test";
import assert from "node:assert/strict";
import { selectNodes, problemsFirst, filterNodes, nodeGroups, inGroup, nodeFilters, groupSelect, defaultNodeFilters, NODE_FILTER_MIN } from "../../assets/js/nodefilter.js";
import { renderWidget } from "../../assets/js/widgets.js";
import { renderNodes } from "../../assets/js/nodes.js";
import { renderServices, defaultServiceFilters } from "../../assets/js/services.js";
import { renderPage } from "../../assets/js/dashboard.js";
import { setOption, renderLayoutEditor, newEditor } from "../../assets/js/layout.js";

const now = new Date().toISOString();
const up = (id, extra = {}) => ({ id, name: id, status: "online", lastSuccess: now, role: "Worker", tags: [], metrics: { cpuPercent: 5, memoryPercent: 20, diskPercent: 10 }, services: [], ...extra });
const nodes = [
  up("nas", { role: "Storage", tags: ["rack-a", "storage"] }),
  up("web", { role: "Web server", tags: ["rack-a"], services: [{ name: "nginx", state: "failed" }] }),
  up("pi", { role: "Sensors", tags: ["home"] }),
  { ...up("gpu", { role: "Worker", tags: ["rack-b", "gpu"] }), status: "offline", error: "timeout" },
  up("old"), // from a registry without tags
];
delete nodes[4].tags;

test("a widget picks nodes by ids, any of its tags and a role, each one given must match", () => {
  const ids = (list) => list.map((n) => n.id);
  assert.deepEqual(ids(selectNodes(nodes)), ["nas", "web", "pi", "gpu", "old"]);
  assert.deepEqual(ids(selectNodes(nodes, { tags: ["rack-a", "gpu"] })), ["nas", "web", "gpu"]);
  assert.deepEqual(ids(selectNodes(nodes, { role: "WORK" })), ["gpu", "old"]);
  assert.deepEqual(ids(selectNodes(nodes, { ids: ["nas", "gpu"], tags: ["rack-a"] })), ["nas"]);
});

test("problems come first and the registry order is kept otherwise", () => {
  assert.deepEqual(problemsFirst(nodes).map((n) => n.id), ["web", "gpu", "nas", "pi", "old"]);
  assert.deepEqual(nodes.map((n) => n.id), ["nas", "web", "pi", "gpu", "old"]); // not sorted in place
});

test("the reader filters by text, status and a tag or role", () => {
  const f = (over) => filterNodes(nodes, { ...defaultNodeFilters(), ...over }).map((n) => n.id);
  assert.deepEqual(f({ q: "STOR" }), ["nas"]); // role and tags match too
  assert.deepEqual(f({ q: "home" }), ["pi"]);
  assert.deepEqual(f({ status: "problem" }), ["web", "gpu"]);
  assert.deepEqual(f({ status: "ok" }), ["nas", "pi", "old"]);
  assert.deepEqual(f({ group: "tag:rack-a" }), ["nas", "web"]);
  assert.deepEqual(f({ group: "role:Worker" }), ["gpu", "old"]);
  assert.deepEqual(f({ group: "tag:rack-a", status: "ok" }), ["nas"]);
  assert.deepEqual(nodeGroups(nodes), { tags: ["gpu", "home", "rack-a", "rack-b", "storage"], roles: ["Worker"] }); // only shared roles
  assert.equal(inGroup(nodes[0], ""), true);
  assert.equal(groupSelect([up("a"), up("b", { role: "Other" })], "", "id=x"), ""); // nothing to choose
  assert.ok(groupSelect(nodes, "tag:<x>", "id=x").includes("tag: &lt;x&gt;")); // a gone tag stays visible, escaped
});

const many = Array.from({ length: NODE_FILTER_MIN + 2 }, (_, i) => up(`n${i}`, { tags: [i % 2 ? "odd" : "even"] }));
many[7] = { ...many[7], status: "offline" };

test("node-grid: tags and role pick the cards, problems first, a filter bar only for a long grid", () => {
  const cards = (html) => [...html.matchAll(/class="node-card [^"]*" href="#nodes\/([^"]+)"/g)].map((m) => m[1]);
  const short = renderWidget({ type: "node-grid", tags: ["rack-a", "home"] }, { nodes }, { history: () => [], slot: "t-0" });
  assert.deepEqual(cards(short), ["web", "nas", "pi"]);
  assert.ok(!short.includes("node-filter"));
  assert.ok(renderWidget({ type: "node-grid", tags: ["nope"] }, { nodes }, { slot: "t-1" }).includes("No nodes match"));

  const long = renderWidget({ type: "node-grid" }, { nodes: many }, { slot: "t-2" });
  assert.equal(cards(long)[0], "n7");
  assert.ok(long.includes('data-node-scope="grid-t-2"') && long.includes(`${many.length} nodes`));
  nodeFilters("grid-t-2").group = "tag:odd";
  nodeFilters("grid-t-2").status = "ok";
  const filtered = renderWidget({ type: "node-grid" }, { nodes: many }, { slot: "t-2" });
  assert.deepEqual(cards(filtered), ["n1", "n3", "n5", "n9"]);
  assert.ok(filtered.includes(`4 of ${many.length}`));
  // Another grid keeps its own filters; renderPage gives each widget its place.
  const page = renderPage({ id: "home", widgets: [{ type: "node-grid" }, { type: "node-grid" }] }, { nodes: many }, { history: () => [] });
  assert.ok(page.includes('data-node-scope="grid-home-0"') && page.includes('data-node-scope="grid-home-1"'));
});

test("the Nodes page filters its table and the Services page narrows nodes by tag or role", () => {
  const data = { nodes, projects: [] };
  const rows = (html) => [...html.matchAll(/<tr class="node-row[^"]*" data-href="#nodes\/([^"]+)"/g)].map((m) => m[1]);
  assert.deepEqual(rows(renderNodes(data, {})), ["nas", "web", "pi", "gpu", "old"]);
  Object.assign(nodeFilters("nodes"), { q: "", status: "problem", group: "" });
  const html = renderNodes(data, {});
  assert.deepEqual(rows(html), ["web", "gpu"]);
  assert.ok(html.includes("2 of 5") && html.includes('id="node-q-nodes"') && html.includes("Problems (2)"));
  nodeFilters("nodes").q = "zzz";
  assert.ok(renderNodes(data, {}).includes("No nodes match"));
  Object.assign(nodeFilters("nodes"), defaultNodeFilters());

  const hosts = (h) => [...h.matchAll(/class="host-name" href="#nodes\/([^"]+)"/g)].map((m) => m[1]);
  assert.equal(hosts(renderServices(data, defaultServiceFilters())).length, 5);
  const services = renderServices(data, { ...defaultServiceFilters(), group: "tag:rack-a" });
  assert.deepEqual(hosts(services), ["nas", "web"]);
  assert.ok(services.includes('id="service-group"') && services.includes('value="tag:rack-a" selected'));
});

test("the layout editor offers the registry's tags for node-grid", () => {
  const catalog = {
    widgets: { "node-grid": { description: "Cards", options: { tags: { type: "tag-list", description: "Tags" }, role: { type: "string", description: "Role" } } } },
    common_widget_options: { title: { type: "string", description: "Title" } },
    metrics: {},
  };
  const w = { type: "node-grid" };
  setOption(w, "tags", catalog.widgets["node-grid"].options.tags, ["gpu"]);
  assert.deepEqual(w.tags, ["gpu"]);
  setOption(w, "tags", catalog.widgets["node-grid"].options.tags, []);
  assert.equal("tags" in w, false);
  const live = { version: 1, spec: { schema: 1, title: "Lab", nav: ["home"], pages: [{ id: "home", title: "Home", widgets: [{ type: "node-grid", tags: ["gone"] }] }] } };
  const ed = newEditor(live);
  ed.widget = 0;
  const html = renderLayoutEditor(ed, { nodes, projects: [] }, catalog, { history: () => [] });
  for (const tag of ["gpu", "rack-a", "gone"]) assert.ok(html.includes(`data-kind="tag-list" value="${tag}"`), tag);
  assert.ok(html.includes('value="gone" checked'));
  const none = renderLayoutEditor(ed, { nodes: [up("a")], projects: [] }, { ...catalog }, { history: () => [] });
  assert.ok(none.includes('value="gone"')); // a tag the widget names stays even when no node has it
});
