// Run with: node --test tests/js/
import test from "node:test";
import assert from "node:assert/strict";
import { noteSummary, noteNext, activityText, expandedNotes, collapseRepeats, who } from "../../assets/js/activity.js";
import { renderWidget } from "../../assets/js/widgets.js";

const BUILD = "Build 140 published to the Testing channel (2026-12-05 04:29 UTC) from desktop/build/releases/LCPDesktop-20261205T035646Z with publish_update.py; the user confirmed after a clean dry run.\n- Appcast now: testing 140, 139.\n- Archive LCPDesktop-0.4.68-140-arm64.zip: 200, SHA-256 8554a000aabbccddeeff00112233.\n- Code still uncommitted on ms1. Next: user feedback on 140 from the Testing channel.";
const NOTE = "2026-12-05: corrected the UC Irvine dates in the betanine.dev timeline from 2024 – 2028 to 2025 – 2028, at the user's request. Live index.html sha256 a9a41090bd7cd9efb1b87870e17e4c29b7578bac0ce2a87ea4e296052fb49b1e; previous copy at ~/backups/betanine.dev/index.html.before-ucidates-20261205 on vps1.";

test("a long note becomes one readable line, with hashes and deep paths shortened", () => {
  const build = noteSummary(BUILD);
  assert.ok(build.length <= 161, build);
  assert.match(build, /^Build 140 published to the Testing channel/);
  assert.match(build, /…\/LCPDesktop-20261205T035646Z/);
  assert.doesNotMatch(build, /desktop\/build\/releases/);
  const note = noteSummary(NOTE);
  assert.match(note, /^corrected the UC Irvine dates/, "a leading date is dropped: the feed shows the time");
  assert.match(note, /at the user's request\.$/, "it ends at the first full sentence");
  assert.doesNotMatch(note, /a9a41090bd7cd9efb1b8/);
  assert.ok(note.length <= 161);
  assert.equal(noteSummary("Short note."), "Short note.");
});

test("the next step is found inside a line or on its own", () => {
  assert.equal(noteNext(BUILD), "user feedback on 140 from the Testing channel.");
  assert.equal(noteNext("Did X.\nNext: ship Y"), "ship Y");
  assert.equal(noteNext("Nothing next here"), "");
});

test("notes show summary, next step and a collapsed full text that stays open across renders", () => {
  const note = { id: "7", kind: "handoff", text: BUILD };
  const html = activityText(note);
  assert.match(html, /class="act-sum">Build 140/);
  assert.match(html, /class="act-next"><b>Next<\/b>user feedback on 140/);
  assert.match(html, /<details class="act-more" data-note="7"><summary>Full handoff<\/summary>/);
  assert.match(html, /class="act-full">Build 140 published[\s\S]*desktop\/build\/releases/, "the full text keeps every detail");
  expandedNotes.add("7");
  assert.match(activityText(note), /data-note="7" open>/);
  expandedNotes.delete("7");
  assert.doesNotMatch(activityText({ id: "8", kind: "note", text: "Short note." }), /act-more|act-next/);
  assert.match(activityText({ id: "9", kind: "project", text: "Updated project: LCP (by someone@example.com)" }), /act-line">Updated project: LCP \(by someone\)</);
  assert.equal(who("someone@example.com"), "someone");
  assert.equal(activityText({ id: "1", kind: "note", text: "<b>x</b>" }).includes("<b>x"), false);
});

test("identical handoffs are never folded into one", () => {
  const same = { kind: "handoff", projectId: "p", text: "Same" };
  assert.equal(collapseRepeats([{ ...same, id: "1" }, { ...same, id: "2" }]).length, 2);
  const auto = { kind: "project", projectId: "p", text: "Updated project: P" };
  assert.equal(collapseRepeats([auto, auto, auto])[0].repeat, 3);
});

test("the recent activity widget shows summaries, not whole notes", () => {
  const data = { nodes: [], projects: [{ id: "p", name: "LCP" }], activity: [{ id: "1", projectId: "p", kind: "handoff", text: BUILD, author: "a@b.c", createdAt: new Date().toISOString() }] };
  const html = renderWidget({ type: "recent-activity" }, data, { range: "24h", history: () => [] });
  assert.match(html, /act-sum/);
  assert.match(html, /by a</);
  assert.doesNotMatch(html.split("act-full")[0], /Appcast now/, "details stay inside the collapsed full text");
});
