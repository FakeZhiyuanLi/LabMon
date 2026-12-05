// Activity: what changed and the notes left along the way, by day.

import { esc, dayLabel, timeOnly } from "./format.js";
import { empty } from "./ui.js";

export const defaultActivityFilters = () => ({ q: "", project: "all", notesOnly: false });

// Fold runs of identical automatic entries ("Updated project: X" ×6) into one.
export function collapseRepeats(items) {
  const out = [];
  for (const a of items) {
    const prev = out[out.length - 1];
    if (prev && !isWritten(a) && prev.kind === a.kind && prev.projectId === a.projectId && prev.text === a.text) {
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
// ---- long notes and handoffs, made scannable ------------------------------------------------
// A note shows its first line as a summary (dates, hashes and long paths shortened), its "Next:" step if it has
// one, and the full text behind "Full note". Which notes are open survives the re-render every poll.
export const expandedNotes = new Set();

// Agents write precise but noisy details: long hex digests and deep paths. The summary keeps their tail only.
function tidy(text) {
  return text
    .replace(/\b([0-9a-f]{8})[0-9a-f]{8,}\b/gi, "$1…")
    .replace(/(?:[~\w.-]*\/){2,}([\w.@-]+)/g, (path, last) => (path.length > 28 ? `…/${last}` : path));
}

function clip(text, limit) {
  if (text.length <= limit) return text;
  const cut = text.slice(0, limit);
  // End at a full sentence if one fits in a useful length, else at a clause, else at a word.
  const sentence = cut.lastIndexOf(". ");
  if (sentence > limit * 0.4) return cut.slice(0, sentence + 1);
  const clause = cut.lastIndexOf("; ");
  if (clause > limit * 0.4) return cut.slice(0, clause) + "…";
  return cut.replace(/\s+\S*$/, "") + "…";
}

export function noteSummary(text) {
  const first = String(text || "").split("\n").map((line) => line.trim()).find(Boolean) || "";
  const plain = first.replace(/^[-*]\s+/, "").replace(/^\d{4}-\d{2}-\d{2}(?:[ T]\d{1,2}:\d{2}(?::\d{2})?(?:\s?UTC)?)?:\s*/, "");
  return clip(tidy(plain), 160);
}

export function noteNext(text) {
  const found = String(text || "").match(/(?:^|\n|[.;]\s|\s-\s)\s*-?\s*Next(?: steps?)?:\s*([^\n]+)/i);
  return found ? clip(tidy(found[1].trim()), 140) : "";
}

// "(by name@example.com)" reads as "(by name)": the address adds nothing in a feed.
export const who = (author) => String(author || "").replace(/@[^\s)]+/, "");
const shortAuthors = (text) => String(text || "").replace(/\(by ([^@()\s]+)@[^)\s]+\)/g, "(by $1)");

// The text of one activity entry: a summary for notes and handoffs, the line itself for everything else.
export function activityText(a) {
  const text = String(a.text || "");
  if (!isWritten(a)) return `<span class="act-line">${esc(shortAuthors(text))}</span>`;
  const summary = noteSummary(text);
  const next = noteNext(text);
  const whole = text.replace(/\s+/g, " ").trim();
  const id = String(a.id ?? "");
  return (
    `<span class="act-sum">${esc(summary)}</span>` +
    (next && !summary.includes(next) ? `<span class="act-next"><b>Next</b>${esc(next)}</span>` : "") +
    (whole !== summary
      ? `<details class="act-more" data-note="${esc(id)}"${expandedNotes.has(id) ? " open" : ""}><summary>Full ${a.kind === "handoff" ? "handoff" : "note"}</summary>` +
        `<div class="act-full">${esc(text.trim())}</div></details>`
      : "")
  );
}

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
                  `${activityTag(a)}<div class="act-body">${activityText(a)}${repeatBadge(a)}</div>` +
                  (names[a.projectId] || a.author
                    ? `<span class="feed-meta">${names[a.projectId] ? `<a class="feed-meta" href="#projects/${encodeURIComponent(a.projectId)}">${esc(names[a.projectId])}</a>` : ""}${names[a.projectId] && a.author ? " · " : ""}${a.author ? `by ${esc(who(a.author))}` : ""}</span>`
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
