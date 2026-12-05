// Run with: node --test tests/js/
import test from "node:test";
import assert from "node:assert/strict";
import { renderAgents, forHowLong, agentsNeedingYou } from "../../assets/js/agents.js";
import { attentionItems } from "../../assets/js/health.js";
import { BUILTIN_PAGES } from "../../assets/js/dashboard.js";

const session = (over) => ({ id: "ms1:claude:" + (over.session || "s"), tool: "claude", host: "ms1", session: "s", cwd: "/Users/me/code/labmon",
  projectId: "p1", state: "working", detail: null, sinceSeconds: 120, ...over });
const data = {
  projects: [{ id: "p1", name: "LabMon" }],
  agents: {
    sessions: [
      session({ session: "a", state: "needs-you", detail: "Allow <Bash>?", sinceSeconds: 300 }),
      session({ session: "b", state: "finished", detail: "Tests pass.", tool: "codex", host: "rack1" }),
      session({ session: "c", state: "quiet", projectId: null }),
      session({ session: "d", state: "ended" }),
    ],
    counts: { "needs-you": 1, finished: 1, quiet: 1, ended: 1 }, needsYou: 1, finished: 1,
  },
};

test("the page groups agents, working ones first, and escapes what they report", () => {
  const html = renderAgents(data);
  const order = ["Working", "Needs you", "Finished", "Recently ended"].map((t) => html.indexOf(`group-title">${t} `));
  assert.deepEqual([...order].sort((x, y) => x - y), order);
  assert.ok(order.every((i) => i > 0));
  assert.match(html, /agent agent-needs-you/);
  assert.match(html, /Allow &lt;Bash&gt;\?/);
  assert.doesNotMatch(html, /<Bash>/);
  assert.match(html, /waiting for you for 5 min/);
  assert.doesNotMatch(html, /data-agent-seen|Mark seen/);
  assert.ok(html.indexOf("agent-count-working") < html.indexOf("agent-count-needs-you"), "the tally starts with Working too");
  assert.match(html, />labmon</, "without a project, the folder names the card");
  assert.match(html, /<code>~\/code\/labmon<\/code>/);
  assert.match(html, /href="#agents\/wall"/);
});

test("the wall view is large and quiet: no buttons, no ended sessions", () => {
  const html = renderAgents(data, { wall: true, now: new Date("2026-12-05T10:15:00Z") });
  assert.match(html, /class="wall-head"/);
  assert.match(html, /Exit wall view/);
  assert.doesNotMatch(html, /data-agent-seen|Mark seen/);
  assert.match(html, /agent-count-needs-you has"><strong>1</);
});

test("an empty page says how to start, and waiting agents reach Needs attention", () => {
  assert.match(renderAgents({ agents: { sessions: [], counts: {} } }), /No agents have reported yet/);
  assert.equal(agentsNeedingYou(data).length, 1);
  const items = attentionItems({ nodes: [], projects: data.projects, agents: data.agents });
  assert.deepEqual(items.map((i) => [i.agent, i.text, i.detail]), [["ms1:claude:a", "Claude Code on ms1 (LabMon) needs you", "Allow <Bash>?"]]);
  assert.equal(BUILTIN_PAGES.agents, "Agents");
});

test("durations read naturally", () => {
  assert.deepEqual([30, 90, 3600, 3660 + 120, 3 * 86400].map(forHowLong), ["under a minute", "2 min", "1 h", "1 h 3 min", "3 days"]);
});

test("the page offers its own update rate, kept per browser", async () => {
  const { sanitize, AGENTS_REFRESH, DEFAULTS } = await import("../../assets/js/prefs.js");
  assert.equal(DEFAULTS.agentsRefreshSeconds, 5);
  assert.equal(sanitize({ agentsRefreshSeconds: 2 }).agentsRefreshSeconds, 2);
  assert.equal(sanitize({ agentsRefreshSeconds: 1 }).agentsRefreshSeconds, 5, "only the offered rates");
  const html = renderAgents(data, { refreshSeconds: 10, refreshChoices: AGENTS_REFRESH });
  assert.match(html, /<select id="agents-rate" data-agents-rate/);
  assert.match(html, /<option value="10" selected>10 s<\/option>/);
  assert.match(renderAgents(data, { wall: true, refreshSeconds: 5, refreshChoices: AGENTS_REFRESH }), /data-agents-rate/);
});
