// Run with: node --test tests/js/
import test from "node:test";
import assert from "node:assert/strict";
import { pendingChanges, settingsInput, renderSettings } from "../../assets/js/settings.js";
import { lifeNote } from "../../assets/js/ui.js";
import { quietness, sunsetPanel } from "../../assets/js/projects.js";
import { shortAge } from "../../assets/js/format.js";

const DAY = 86400000;
const iso = (msAgo) => new Date(Date.now() - msAgo).toISOString();

test("pending changes read like the hub's own wording", () => {
  const saved = { poll_seconds: 15, check_hosts: [], alerts: { enabled: true, rules: { disk_percent: 90, memory_percent: null } } };
  const draft = { poll_seconds: 30, check_hosts: ["x.org"], alerts: { enabled: false, rules: { disk_percent: 90, memory_percent: 90 } } };
  assert.deepEqual(pendingChanges(saved, draft), ["alerts.enabled on → off", "alerts.rules.memory_percent off → 90", "check_hosts none → x.org", "poll_seconds 15 → 30"]);
  assert.deepEqual(pendingChanges(saved, saved), []);
});

test("form fields update the draft", () => {
  const draft = { poll_seconds: 15, check_hosts: [], lifecycle: { quiet_days: 30, sunset_days: 90 }, alerts: { enabled: true, repeat_hours: 0, rules: { memory_percent: null, throttling: true } } };
  const el = (dataset, extra) => ({ dataset, value: "", checked: false, ...extra });
  settingsInput(el({ setting: "poll_seconds" }, { value: "20" }), draft);
  settingsInput(el({ setting: "check_hosts" }, { value: "A.example.org\nb.lan, c.lan" }), draft);
  settingsInput(el({ setting: "lifecycle.sunset_days" }, { value: "120" }), draft);
  settingsInput(el({ rule: "memory_percent", part: "on", fallback: "90" }, { checked: true }), draft);
  settingsInput(el({ rule: "throttling", part: "bool" }, { checked: false }), draft);
  assert.equal(draft.poll_seconds, 20);
  assert.deepEqual(draft.check_hosts, ["a.example.org", "b.lan", "c.lan"]);
  assert.equal(draft.lifecycle.sunset_days, 120);
  assert.equal(draft.alerts.rules.memory_percent, 90);
  assert.equal(draft.alerts.rules.throttling, false);
  assert.equal(settingsInput(el({}), draft), false);
});

test("the settings page shows loading and errors", () => {
  assert.match(renderSettings({ data: null }, ""), /Loading LabMon/);
  assert.match(renderSettings({ data: null, error: "nope" }, ""), /not available/);
});

test("ages for services and containers say when tracking began", () => {
  const running = lifeNote({ stateSince: iso(3 * DAY), stateSinceExact: false, firstSeen: iso(3 * DAY) }, true);
  assert.equal(running.text, "for 3d+");
  assert.match(running.title, /since at least/);
  assert.equal(lifeNote({ stateSince: iso(DAY), stateSinceExact: true, lastRunningAt: iso(40 * DAY) }, false).text, "last ran 40 days ago");
  assert.equal(lifeNote({ stateSince: iso(DAY), stateSinceExact: true, lastRunningAt: null }, false).text, "never seen running");
  assert.equal(lifeNote({}, true).text, "");
  assert.equal(shortAge(iso(90 * 60000)), "2h");
});

test("projects go quiet, then become sunset candidates; archived and done never do", () => {
  const rules = { quiet_days: 30, sunset_days: 90 };
  assert.equal(quietness({ status: "active", lastActivityAt: iso(10 * DAY) }, rules), null);
  assert.equal(quietness({ status: "active", lastActivityAt: iso(40 * DAY) }, rules).text, "Quiet");
  assert.equal(quietness({ status: "planned", lastActivityAt: iso(100 * DAY) }, rules).text, "Sunset?");
  assert.equal(quietness({ status: "archived", lastActivityAt: iso(400 * DAY) }, rules), null);
  const html = sunsetPanel({ lifecycle: { ...rules, candidates: [{ kind: "project", id: "p1", name: "<Old>", reason: "no activity for 100 days" }, { kind: "service", id: "a/x", node: "a", name: "x", reason: "not running for 95 days" }] } });
  assert.match(html, /data-action="archive-project" data-id="p1"/);
  assert.ok(html.includes("&lt;Old&gt;"));
  assert.equal((html.match(/archive-project/g) || []).length, 1); // only projects can be archived
  assert.equal(sunsetPanel({ lifecycle: { candidates: [] } }), "");
});
