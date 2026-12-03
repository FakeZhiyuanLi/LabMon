// Keyboard shortcuts. "g" then a letter goes to a page; single keys act on the current one.

import { esc } from "./format.js";

export const GO = { h: "", n: "nodes", s: "services", c: "catalog", p: "projects", t: "tasks", a: "activity", l: "layout", m: "settings" };
const GO_TEXT = { h: "Home (the first page)", n: "Nodes", s: "Services", c: "Catalog", p: "Projects", t: "Tasks", a: "Activity", l: "Edit layout", m: "LabMon settings" };
export const KEYS = [
  ["/", "Search this page (or everything)"],
  ["⌘K", "Search everything (Ctrl+K elsewhere)"],
  ["r", "Refresh now"],
  [",", "Customize this view"],
  ["[", "Collapse or expand the sidebar"],
  ["?", "Show these shortcuts"],
  ["Esc", "Close a dialog"],
];

export function helpHTML() {
  const row = (keys, text) => `<tr><td>${keys}</td><td>${esc(text)}</td></tr>`;
  return (
    `<table class="keys-table"><tbody>` +
    Object.entries(GO_TEXT).map(([key, text]) => row(`<kbd>g</kbd> <kbd>${esc(key)}</kbd>`, text)).join("") +
    KEYS.map(([key, text]) => row(`<kbd>${esc(key)}</kbd>`, text)).join("") +
    `</tbody></table>`
  );
}

const typing = (el) => el && (/^(INPUT|SELECT|TEXTAREA)$/.test(el.tagName) || el.isContentEditable);

// Returns a keydown handler. `actions` supplies go(route), refresh(), customize(), toggleSidebar(), help(), search().
export function shortcutHandler(actions, { anyDialogOpen = () => false, now = () => Date.now() } = {}) {
  let pendingG = 0;
  return (event) => {
    if (event.metaKey || event.ctrlKey || event.altKey || anyDialogOpen() || typing(event.target)) return false;
    const key = event.key;
    if (pendingG && now() - pendingG < 1500) {
      pendingG = 0;
      if (key in GO) {
        event.preventDefault();
        actions.go(GO[key]);
        return true;
      }
      return false;
    }
    pendingG = 0;
    const single = { g: () => (pendingG = now()), r: actions.refresh, ",": actions.customize, "[": actions.toggleSidebar, "?": actions.help, "/": actions.search };
    const run = single[key];
    if (!run) return false;
    event.preventDefault();
    run();
    return true;
  };
}
