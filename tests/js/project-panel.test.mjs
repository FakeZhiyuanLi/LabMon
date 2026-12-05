// Run with: node --test tests/js/
import test from "node:test";
import assert from "node:assert/strict";
import { renderProjectPanel, renderProjectList } from "../../assets/js/projects.js";
import { activityTag, isResolvedAlert, renderActivity } from "../../assets/js/activity.js";
import { renderNodes } from "../../assets/js/nodes.js";
import { renderDetail } from "../../assets/js/detail.js";

const now = new Date().toISOString();
const nas = { id: "nas", name: "nas", status: "online", lastSuccess: now, metrics: {}, services: [{ name: "smb", state: "active", subState: "running" }] };
const project = {
  id: "p1", name: "Photos", status: "active", node: "nas", description: "Nightly backup <b>", nextAction: "Test a restore",
  links: [{ label: "Docs", url: "https://example.com/docs" }], services: ["nas/smb", "nas/gone"], owner: "me", updatedAt: now, lastActivityAt: now,
};
const data = {
  nodes: [nas],
  projects: [project],
  tasks: [
    { id: "t1", projectId: "p1", title: "Add offsite copy", status: "in_progress" },
    { id: "t2", projectId: "p1", title: "Old", status: "done" },
  ],
  activity: [{ id: "a1", projectId: "p1", kind: "note", text: "Restore worked", createdAt: now }],
};

test("a project card opens the side panel; its name stays a link to the page", () => {
  const list = renderProjectList(data, { q: "", node: "all", status: "all" });
  assert.match(list, /class="project-row" data-project-open="p1"/);
  assert.match(list, /href="#projects\/p1" data-project-link>Photos</);
});

test("the project panel shows everything about the project and escapes it", () => {
  const html = renderProjectPanel(data, "p1");
  assert.match(html, /id="detail-title">Photos</);
  assert.match(html, /Nightly backup &lt;b&gt;/);
  assert.match(html, /Test a restore/);
  assert.match(html, /href="https:\/\/example.com\/docs"/);
  assert.match(html, /Add offsite copy/);
  assert.doesNotMatch(html, />Old</, "done tasks are counted, not listed");
  assert.match(html, /1 done/);
  assert.match(html, /Restore worked/);
  assert.match(html, /data-history="service\|nas\|smb"/, "a dependent service opens its history");
  assert.doesNotMatch(html, /data-history="service\|nas\|gone"/, "a missing service has no history to open");
  assert.match(html, /href="#projects\/p1">Open project page/);
  assert.match(html, /data-action="edit-project" data-id="p1"/);
  assert.doesNotMatch(html, /undefined|NaN/);
  assert.match(renderProjectPanel(data, "nope"), /Project not found/);
});

test("resolved alerts get a green Resolved tag, firing ones a red Alert tag", () => {
  const resolved = { kind: "alert", text: "Resolved: Disk on ms1 is 93% full" };
  const firing = { kind: "alert", text: "Alert: Disk on ms1 is 90% full" };
  assert.ok(isResolvedAlert(resolved));
  assert.ok(!isResolvedAlert(firing));
  assert.match(activityTag(resolved), /tag tag-ok">Resolved</);
  assert.match(activityTag(firing), /tag tag-alert">Alert</);
  assert.match(activityTag({ kind: "note", text: "x" }), /class="tag">Note</);
  assert.equal(activityTag({ kind: "change", text: "Resolved: not an alert" }), "");
  const page = renderActivity({ projects: [], activity: [{ id: "1", ...resolved, createdAt: now }] }, { q: "", project: "all", notesOnly: false });
  assert.match(page, /tag-ok">Resolved</);
});

test("the node page uses one column when the side column would be empty", () => {
  const alone = renderNodes({ nodes: [nas], projects: [] }, { nodeId: "nas", range: "1h", points: [], processes: null });
  assert.doesNotMatch(alone, /class="split"/);
  const withProject = renderNodes(data, { nodeId: "nas", range: "1h", points: [], processes: null });
  assert.match(withProject, /class="split"/);
  assert.match(withProject, /data-project-open="p1"/);
});

test("the history panel's status line uses the regular font and every uptime has a caption", () => {
  const html = renderDetail({ kind: "service", node: "a", nodeName: "a", name: "web", current: { state: "active", subState: "running" },
    uptime: { "24h": 100, "7d": 100, "30d": 99.5 }, hours: [], events: [], firstSeen: now, lastSeen: now, stateSince: new Date(Date.now() - 2 * 86400000).toISOString() });
  assert.match(html, /class="detail-since"/);
  assert.doesNotMatch(html, /class="age"/);
  assert.equal((html.match(/of the hours observed/g) || []).length, 3);
  assert.match(html, /class="facts drawer-facts"/);
});

test("handoffs are tagged, keep who wrote them, and lead the project panel", () => {
  const handoff = { id: "h1", projectId: "p1", kind: "handoff", text: "Did X.\nNext: Y.", author: "claude-code", createdAt: now };
  assert.match(activityTag(handoff), /tag tag-handoff">Handoff</);
  const withWork = { ...data, projects: [{ ...project, workspaces: ["github.com/me/photos", "ms1:~/code/photos"] }], activity: [handoff, ...data.activity] };
  const panel = renderProjectPanel(withWork, "p1");
  assert.match(panel, /Latest handoff/);
  assert.match(panel, /class="handoff-text">Did X.\nNext: Y.</);
  assert.match(panel, /by claude-code/);
  assert.match(panel, /<code>github.com\/me\/photos<\/code>/);
  assert.match(panel, /Where the work happens/);
  const page = renderActivity({ projects: [project], activity: [handoff] }, { q: "", project: "all", notesOnly: true });
  assert.match(page, /class="is-note"/, "Notes only keeps handoffs");
  assert.match(page, /by claude-code/);
  assert.doesNotMatch(renderProjectPanel(data, "p1"), /Latest handoff|Where the work happens/);
});
