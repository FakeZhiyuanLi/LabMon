// Run with: node --test tests/js/
import test from "node:test";
import assert from "node:assert/strict";
import { renderAgents, forHowLong, agentsNeedingYou, clock, tokens, modelName, shortPath } from "../../assets/js/agents.js";
import { attentionItems } from "../../assets/js/health.js";
import { BUILTIN_PAGES } from "../../assets/js/dashboard.js";

const session = (over) => ({ id: "ms1:claude:" + (over.session || "s"), tool: "claude", host: "ms1", session: "s", cwd: "/Users/me/code/labmon",
  projectId: "p1", state: "working", detail: null, sinceSeconds: 120, lastEventSeconds: 12, turns: 4, turnSeconds: 247, lastTurnSeconds: 610,
  stats: { model: "claude-opus-5-5", effort: "high", branch: "main", changedFiles: 3, contextTokens: 142000, tools: 61, lastTool: "Bash" },
  timeline: [["idle", 3600, 1800], ["working", 1800, 0]], ...over });
const data = {
  projects: [{ id: "p1", name: "LabMon" }],
  agents: {
    sessions: [
      session({ session: "a", state: "needs-you", detail: "Allow <Bash>?", sinceSeconds: 300 }),
      session({ session: "b", state: "finished", detail: "Tests pass.", tool: "codex", host: "rack1", turnSeconds: null,
                stats: { model: "gpt-6.2-sol", contextTokens: 118000, contextWindow: 475000, tools: 88 } }),
      session({ session: "c", state: "quiet", projectId: null }),
      session({ session: "d", state: "ended" }),
    ],
    counts: { "needs-you": 1, finished: 1, quiet: 1, ended: 1 }, needsYou: 1, finished: 1, machines: 2, workingMachines: 1,
    longestWaitSeconds: 300, turns: 16, toolCalls: 249, timelineSeconds: 3600,
  },
};

test("the page leads with working agents and shows each one's figures, escaped", () => {
  const html = renderAgents(data);
  const order = ["Working", "Needs you", "Finished", "Recently ended"].map((t) => html.indexOf(`group-title">${t} `));
  assert.deepEqual([...order].sort((x, y) => x - y), order);
  assert.ok(order.every((i) => i > 0));
  assert.match(html, /class="pill pill-warn">.*Needs you/);
  assert.match(html, /Allow &lt;Bash&gt;\?/);
  assert.doesNotMatch(html, /<Bash>/);
  assert.match(html, /class="agent-clock">4:07</, "the turn's running clock");
  assert.match(html, /class="agent-branch"[^>]*>main <em>±3<\/em>/);
  assert.match(html, /<dt>Model<\/dt><dd title="opus 5.5">opus 5.5<\/dd><small>high effort<\/small>/);
  assert.match(html, /<dt>Context<\/dt><dd title="118k · 25%">118k · 25%<\/dd><span class="meter meter-ok"/, "a known context window gets a meter");
  assert.match(html, /<dt>Tools<\/dt><dd title="61">61<\/dd>/);
  assert.match(html, /Last tool<\/span> Bash · under a minute ago/);
  assert.match(html, /turn took 10:10/);
  assert.match(html, /class="seg seg-working" style="left:50.00%;width:50.00%"/);
  assert.match(html, />labmon</, "without a project, the folder names the card");
  assert.match(html, /Need you<\/span><strong class="num">1<\/strong><small>longest waiting 5 min/);
  assert.match(html, /16<\/strong><small>249 tool calls · 2 machines/);
  assert.doesNotMatch(html, /Mark seen|data-agent-seen/);
});

test("the wall view is large and quiet: no links, no ended sessions, the time and the rate", () => {
  const html = renderAgents(data, { wall: true, now: new Date("2026-12-05T10:15:00Z"), refreshSeconds: 5, refreshChoices: [2, 5] });
  assert.match(html, /class="wall-head"/);
  assert.match(html, /Exit wall view/);
  assert.match(html, /agent-strip is-wall/);
  assert.doesNotMatch(html, /agent-project/);
  assert.match(html, /data-agents-rate/);
});

test("an empty page says how to start, and waiting agents reach Needs attention", () => {
  assert.match(renderAgents({ agents: { sessions: [], counts: {} } }), /No agents have reported yet/);
  assert.equal(agentsNeedingYou(data).length, 1);
  const items = attentionItems({ nodes: [], projects: data.projects, agents: data.agents });
  assert.deepEqual(items.map((i) => [i.agent, i.text, i.detail]), [["ms1:claude:a", "Claude Code on ms1 (LabMon) needs you", "Allow <Bash>?"]]);
  assert.equal(BUILTIN_PAGES.agents, "Agents");
});

test("figures read naturally", () => {
  assert.deepEqual([30, 90, 3600, 3660 + 120, 3 * 86400].map(forHowLong), ["under a minute", "2 min", "1 h", "1 h 3 min", "3 days"]);
  assert.deepEqual([5, 247, 3729].map(clock), ["0:05", "4:07", "1:02:09"]);
  assert.deepEqual([950, 142000, 2400000, 12000000, undefined].map(tokens), ["950", "142k", "2.4M", "12M", "—"]);
  assert.deepEqual(["claude-opus-5-5", "claude-haiku-4-5-20251001", "gpt-6.2-sol", ""].map(modelName), ["opus 5.5", "haiku 4.5", "gpt-6.2-sol", "—"]);
  assert.equal(shortPath("/Users/me/Desktop/ThomasTheDankEngineCode/Python/LCP/desktop"), "…/LCP/desktop");
  assert.equal(shortPath("/home/me/code/app"), "~/code/app");
});

test("the page offers its own update rate, kept per browser", async () => {
  const { sanitize, AGENTS_REFRESH, DEFAULTS } = await import("../../assets/js/prefs.js");
  assert.equal(DEFAULTS.agentsRefreshSeconds, 5);
  assert.equal(sanitize({ agentsRefreshSeconds: 2 }).agentsRefreshSeconds, 2);
  assert.equal(sanitize({ agentsRefreshSeconds: 1 }).agentsRefreshSeconds, 5, "only the offered rates");
  const html = renderAgents(data, { refreshSeconds: 10, refreshChoices: AGENTS_REFRESH });
  assert.match(html, /<select id="agents-rate" data-agents-rate/);
  assert.match(html, /<option value="10" selected>10 s<\/option>/);
});
