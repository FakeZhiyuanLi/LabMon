// Activity: what changed and the notes left along the way, by day.

import { esc, dayLabel, timeOnly } from "./format.js";
import { empty } from "./ui.js";

export const defaultActivityFilters = () => ({ q: "", project: "all", notesOnly: false });

// Fold runs of identical automatic entries ("Updated project: X" ×6) into one.
export function collapseRepeats(items) {
  const out = [];
  for (const a of items) {
    const prev = out[out.length - 1];
    if (prev && a.kind !== "note" && prev.kind === a.kind && prev.projectId === a.projectId && prev.text === a.text) {
      out[out.length - 1] = { ...prev, repeat: (prev.repeat || 1) + 1 };
    } else {
      out.push(a);
    }
  }
  return out;
}

export const repeatBadge = (a) => (a.repeat > 1 ? ` <span class="repeat">×${a.repeat}</span>` : "");

// The label in front of an activity line. The hub writes "Resolved: …" when an alert clears.
export const isResolvedAlert = (a) => a.kind === "alert" && /^Resolved:/.test(a.text || "");
// Notes and handoffs are written by people and agents; everything else is recorded by LabMon.
export const isWritten = (a) => a.kind === "note" || a.kind === "handoff";
export function activityTag(a) {
  if (a.kind === "handoff") return '<span class="tag tag-handoff">Handoff</span>';
  if (a.kind === "note") return '<span class="tag">Note</span>';
  if (isResolvedAlert(a)) return '<span class="tag tag-ok">Resolved</span>';
  if (a.kind === "alert") return '<span class="tag tag-alert">Alert</span>';
  return "";
}


export function renderActivity(data, filters) {
  const projects = data.projects || [];
  const names = Object.fromEntries(projects.map((p) => [p.id, p.name]));
  const items = (data.activity || []).filter(
    (a) =>
      (filters.project === "all" || a.projectId === filters.project) &&
      (!filters.notesOnly || a.kind === "note" || a.kind === "handoff") &&
      (!filters.q || (a.text + " " + (names[a.projectId] || "")).toLowerCase().includes(filters.q.toLowerCase())),
  );
  const toolbar =
    `<div class="toolbar"><label class="search"><span aria-hidden="true">⌕</span><input id="activity-search" type="search" placeholder="Search activity…" aria-label="Search activity" value="${esc(filters.q)}"></label>` +
    `<select id="activity-project" aria-label="Filter by project"><option value="all">All projects</option>` +
    projects.map((p) => `<option value="${esc(p.id)}"${p.id === filters.project ? " selected" : ""}>${esc(p.name)}</option>`).join("") +
    `</select><label class="check"><input id="activity-notes" type="checkbox"${filters.notesOnly ? " checked" : ""}> Notes only</label></div>`;
  const days = new Map();
  for (const a of collapseRepeats(items)) {
    const key = dayLabel(a.createdAt);
    if (!days.has(key)) days.set(key, []);
    days.get(key).push(a);
  }
  const body = days.size
    ? [...days.entries()]
        .map(
          ([day, list]) =>
            `<section class="group"><h2 class="group-title">${esc(day)}</h2><ul class="timeline">` +
            list
              .map(
                (a) =>
                  `<li class="${isWritten(a) ? "is-note" : ""}"><time>${esc(timeOnly(a.createdAt))}</time><div>` +
                  `${activityTag(a)}<span class="${isWritten(a) ? "note-text" : ""}">${esc(a.text)}${repeatBadge(a)}</span>` +
                  (names[a.projectId] || a.author
                    ? `<span class="feed-meta">${names[a.projectId] ? `<a class="feed-meta" href="#projects/${encodeURIComponent(a.projectId)}">${esc(names[a.projectId])}</a>` : ""}${names[a.projectId] && a.author ? " · " : ""}${a.author ? `by ${esc(a.author)}` : ""}</span>`
                    : "") +
                  `</div></li>`,
              )
              .join("") +
            `</ul></section>`,
        )
        .join("")
    : empty("Nothing matches", "Try another project or clear the search.");
  return (
    `<header class="page-head"><div><h1>Activity</h1><p class="lede">Changes, notes and alerts, saved on the hub and shared across your devices.</p></div>` +
    `<button class="btn" type="button" data-action="new-note">Add note</button></header>` +
    toolbar +
    body
  );
}
