// Run with: node --test tests/js/
import test from "node:test";
import assert from "node:assert/strict";
import { renderAgents, renderAgentPanel, stretchTip, forHowLong, agentsNeedingYou, clock, tokens, modelName, shortPath } from "../../assets/js/agents.js";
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
  assert.equal(sanitize({ agentsRefreshSeconds: 1 }).agentsRefreshSeconds, 1);
  assert.equal(sanitize({ agentsRefreshSeconds: 3 }).agentsRefreshSeconds, 5, "only the offered rates");
  const html = renderAgents(data, { refreshSeconds: 10, refreshChoices: AGENTS_REFRESH });
  assert.match(html, /<select id="agents-rate" data-agents-rate/);
  assert.match(html, /<option value="10" selected>10 s<\/option>/);
});

test("within a group the most recent change comes first", () => {
  const finished = (name, since) => session({ session: name, state: "finished", detail: name, sinceSeconds: since });
  const html = renderAgents({ projects: [], agents: { sessions: [finished("old", 2520), finished("new", 20), finished("mid", 840)], counts: { finished: 3 } } });
  const at = (name) => html.indexOf(`data-agent-id="ms1:claude:${name}"`);
  assert.ok(at("new") < at("mid") && at("mid") < at("old"));
});

test("each stretch of the hour strip carries what it was about, and each card opens its panel", () => {
  const now = new Date(2026, 11, 5, 12, 0, 0);
  const tip = stretchTip(["working", 900, 300, { turn: 3, tools: 18, toolNames: ["Bash", "Edit"] }], now);
  assert.deepEqual(tip.split("\n").slice(0, 1), ["Working · turn 3"]);
  assert.match(tip, /11:45.* – 11:55.* · 10 min/);
  assert.match(tip, /18 tool calls: Bash, Edit/);
  assert.match(stretchTip(["needs-you", 120, 0, { detail: "Allow Bash?" }], now), /Needs you\n.* – now · 2 min\nAllow Bash\?/);
  const html = renderAgents({ projects: [], agents: { sessions: [session({ session: "x",
    timeline: [["needs-you", 600, 0, { detail: 'Run "rm"?' }]] })], counts: { working: 1 } } }, { now });
  assert.match(html, /data-agent-open="ms1:claude:x" tabindex="0"/);
  assert.match(html, /data-agent-strip/);
  assert.match(html, /data-tip="Needs you\n[^"]*\nRun &quot;rm&quot;\?"/, "the hover text is escaped");
});

test("the agent panel shows everything reported and the history, newest first", () => {
  const now = new Date(2026, 11, 5, 12, 0, 0);
  const id = "ms1:claude:b";
  const detail = { session: data.agents.sessions[1], events: [
    { state: "finished", at: "2026-12-05T11:50:00Z", secondsAgo: 600, seconds: 600, turn: 2, detail: "Tests pass." },
    { state: "working", at: "2026-12-05T11:40:00Z", secondsAgo: 1200, seconds: 600, turn: 2, tools: 7, toolNames: ["shell"] },
  ] };
  const loading = renderAgentPanel(data, id, null, { now, loading: true });
  assert.match(loading, /Loading…/);
  const html = renderAgentPanel(data, id, detail, { now });
  assert.match(html, /<h2 id="detail-title">LabMon<\/h2>/);
  assert.match(html, /<strong>Said:<\/strong> Tests pass\./);
  assert.match(html, /<dt>Context<\/dt><dd>118k tokens of 475k \(25%\)<\/dd>/);
  assert.match(html, /<dt>Folder<\/dt><dd>\/Users\/me\/code\/labmon<\/dd>/);
  assert.ok(html.indexOf("<strong>Finished</strong>") < html.indexOf("<strong>Working</strong>"));
  assert.match(html, /<p>7 tool calls: shell<\/p>/);
  assert.match(html, /History <span class="count">2<\/span>/);
  assert.match(renderAgentPanel(data, "ms1:claude:nobody", null), /Agent not found/);
});

test("an agent whose turn ended while a background command runs shows under Working", () => {
  const html = renderAgents({ projects: [], agents: { sessions: [session({ session: "bg", state: "background", sinceSeconds: 3120, turnSeconds: 3300,
    detail: "Build 142 is underway.", stats: { backgroundTasks: 1 } })], counts: { background: 1 }, workingMachines: 1 } });
  assert.match(html, /group-title">Working <span class="count">1/);
  assert.match(html, /class="pill pill-info">.*Background/);
  assert.match(html, /in the background 52 min/);
  assert.match(html, /Waiting on<\/span> 1 background command; it picks up again when it finishes/);
  assert.match(html, /on 1 machine, 1 in the background/);
});

test("the page offers a window and says when nothing happened within it", () => {
  const choices = [[3600, "1 h"], [21600, "6 h"]];
  const html = renderAgents({ projects: [], agents: { sessions: [], counts: {}, windowSeconds: 21600, timelineSeconds: 21600 } }, { windowSeconds: 21600, windowChoices: choices });
  assert.match(html, /<select id="agents-window" data-agents-window[^>]*><option value="3600">1 h<\/option><option value="21600" selected>6 h<\/option>/);
  assert.match(html, /No agents in the last 6 h/);
  const strip = (timeline) => renderAgents({ projects: [], agents: { sessions: [session({ timeline })], counts: { working: 1 }, timelineSeconds: 21600 } });
  const recent = strip([["idle", 1800, 900], ["working", 900, 0]]);
  assert.match(recent, /<span>30 min ago<\/span><span>now<\/span>/, "the strip starts at the first action, with no blank space before it");
  assert.match(recent, /class="seg seg-idle" style="left:0.00%;width:50.00%"/);
  assert.match(strip([["working", 21600, 0]]), /<span>6 h ago<\/span>/, "an older first action is cut at the window");
  assert.match(strip([]), /<span>1 min ago<\/span>/, "an agent with no history yet gets a minute");
});
