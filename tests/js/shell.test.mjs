// Run with: node --test tests/js/
// The top bar's search, the icon rail and chart readout data.
import test from "node:test";
import assert from "node:assert/strict";
import { searchEntities, resultsHTML } from "../../assets/js/jump.js";
import { icon } from "../../assets/js/icons.js";
import { navHTML } from "../../assets/js/dashboard.js";
import { sparkline } from "../../assets/js/ui.js";

const data = {
  nodes: [{ id: "media", name: "media", role: "Jellyfin box", services: [{ name: "Jellyfin" }, { name: "Sonarr" }], environments: [{ name: "proj-web", kind: "Incus" }] }],
  projects: [{ id: "p1", name: "Media server", description: "jellyfin for the living room" }],
  tasks: [{ id: "t1", title: "Fix jellyfin metadata", status: "todo", projectId: "p1" }, { id: "t2", title: "Old jellyfin task", status: "done", projectId: "p1" }],
  catalog: { services: [{ id: "media-mcp", name: "Media library MCP", summary: "Search the library", tags: ["media"] }] },
};
const spec = { nav: ["home", "nodes", "catalog"], pages: [{ id: "home", title: "Home", widgets: [] }] };

test("search finds nodes, services, containers, projects, open tasks and cards; names that start with the words rank first", () => {
  const hits = searchEntities(data, spec, "jelly");
  // The node matches by its role; shorter matches rank before longer ones.
  assert.deepEqual(hits.map((h) => h.kind), ["service", "task", "node", "project"]);
  assert.equal(hits[0].href, "#nodes/media");
  assert.ok(!hits.some((h) => h.label === "Old jellyfin task")); // done tasks are left out
  assert.deepEqual(searchEntities(data, spec, "proj web").map((h) => h.kind), ["container"]);
  assert.equal(searchEntities(data, spec, "media mcp")[0].href, "#catalog/media-mcp");
  assert.equal(searchEntities(data, spec, "nodes")[0].href, "#nodes");
  assert.deepEqual(searchEntities(data, spec, "   "), []);
  assert.deepEqual(searchEntities(null, spec, "x"), []);
});

test("results are escaped and mark the active one", () => {
  const html = resultsHTML([{ kind: "node", label: "<b>x</b>", sub: "Node", href: "#nodes/x" }], 0);
  assert.ok(html.includes("&lt;b&gt;x&lt;/b&gt;") && !html.includes("<b>x</b>"));
  assert.match(html, /aria-selected="true"/);
  assert.match(resultsHTML([], 0), /No matches/);
});

test("the nav has an icon and a label per page, with the title as a tooltip", () => {
  const html = navHTML(spec);
  assert.equal((html.match(/<svg class="icon"/g) || []).length, 3);
  assert.match(html, /title="Catalog"/);
  assert.match(html, /class="nav-label">Nodes</);
  assert.match(icon("nope"), /<svg/); // unknown names fall back to the page icon
});

test("sparklines carry their values, times and format for the hover readout", () => {
  const points = [{ at: "2026-12-03T00:00:00Z", cpuPercent: 10.123 }, { at: "2026-12-03T00:01:00Z", cpuPercent: null }, { at: "2026-12-03T00:02:00Z", cpuPercent: 20 }];
  const html = sparkline(points, "cpuPercent", { max: 100 });
  assert.match(html, /data-spark-format="pct"/);
  assert.match(html, /data-values="10.12,20"/);
  assert.match(html, /data-times="1796256000,1796256120"/);
  assert.match(html, /fill="url\(#spark-fill\)"/);
  assert.match(sparkline(points.slice(0, 1), "cpuPercent"), /Collecting history/);
});
