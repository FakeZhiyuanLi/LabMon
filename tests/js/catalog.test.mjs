// Run with: node --test tests/js/
import test from "node:test";
import assert from "node:assert/strict";
import { healthLevel, healthText, matchesCard, renderCatalog, renderCatalogCard, projectCards } from "../../assets/js/catalog.js";

const up = { id: "portal", name: "Portal", summary: "Uploads", kind: "http-api", node: "a", health: "http://a/", tags: ["files"],
  healthResult: { status: "up", latencyMs: 12.4, uptime: { "24h": 100 } }, project: "p1", usage: "<script>alert(1)</script>\n# Use" };
const down = { ...up, id: "llm", name: "LLM", kind: "mcp", tags: [], healthResult: { status: "down", error: "timeout" } };
const unchecked = { ...up, id: "cli", name: "Tool", kind: "cli", health: "", healthResult: null };
const data = { nodes: [{ id: "a", name: "a" }], projects: [{ id: "p1", name: "Proj" }] };

test("health levels and text", () => {
  assert.deepEqual([up, down, unchecked].map(healthLevel), ["ok", "problem", "neutral"]);
  assert.equal(healthText(up), "Up · 12 ms");
  assert.equal(healthText(down), "Down · timeout");
  assert.equal(healthText({ ...up, healthResult: null }), "Not checked yet");
  const skipped = { ...up, healthResult: { status: "skipped", error: "not checked" } };
  assert.equal(healthLevel(skipped), "warn");
  assert.match(healthText(skipped), /too many health checks/);
});

test("search matches every word across fields and tags", () => {
  assert.ok(matchesCard(up, { q: "files portal", kind: "all" }));
  assert.ok(!matchesCard(up, { q: "files kubernetes", kind: "all" }));
  assert.ok(!matchesCard(up, { q: "", kind: "mcp" }));
});

test("the page lists cards, counts problems and shows pending proposals with the approve command", () => {
  const html = renderCatalog(data, { services: [up, down], proposals: [{ id: "1a2b3c4d", action: "publish", serviceId: "new", author: "claude-code",
    createdAt: new Date().toISOString(), note: "Built it", card: { ...unchecked, id: "new", name: "New <b>thing</b>" } }] }, { q: "", kind: "all" });
  assert.match(html, /1 down/);
  assert.match(html, /labmon catalog approve 1a2b3c4d/);
  assert.match(html, /New &lt;b&gt;thing&lt;\/b&gt;/);
  assert.ok(!html.includes("<script>"));
});

test("a card's usage notes are escaped, never rendered as HTML", () => {
  const html = renderCatalogCard(data, { services: [up] }, "portal");
  assert.ok(html.includes("&lt;script&gt;alert(1)&lt;/script&gt;"));
  assert.match(html, /href="#projects\/p1"/);
  assert.match(renderCatalogCard(data, { services: [] }, "missing"), /Service not found/);
});

test("a project lists its cards", () => {
  assert.match(projectCards({ services: [up, down] }, "p1"), /#catalog\/portal/);
  assert.equal(projectCards({ services: [up] }, "other"), "");
});
