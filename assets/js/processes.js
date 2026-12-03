// The process view on a node's page: what uses its CPU and memory, sortable, like top or htop.
// The node reports program names only (never arguments), from LabMon's read_processes.py.

import { esc, bytes, num, ago, isNum } from "./format.js";

export const defaultProcessView = () => ({ node: null, data: null, error: "", sort: { key: "cpuPercent", dir: "desc" }, q: "", group: false });

const COLUMNS = [
  ["name", "Process", "asc"],
  ["pid", "PID", "asc"],
  ["user", "User", "asc"],
  ["cpuPercent", "CPU", "desc"],
  ["memoryPercent", "Memory %", "desc"],
  ["memoryBytes", "Memory", "desc"],
  ["threads", "Threads", "desc"],
  ["state", "State", "asc"],
];
const STATE_TEXT = { R: "running", S: "sleeping", D: "disk wait", Z: "zombie", T: "stopped", I: "idle", U: "waiting" };

// Clicking a heading sorts by it; clicking again flips the direction.
export function nextProcessSort(sort, key) {
  const first = (COLUMNS.find(([k]) => k === key) || [])[2] || "desc";
  if (sort.key !== key) return { key, dir: first };
  return { key, dir: sort.dir === "asc" ? "desc" : "asc" };
}

// One row per program: process count, summed CPU, memory and threads, like btop's combined view.
export function groupByName(items) {
  const groups = new Map();
  for (const p of items) {
    const g = groups.get(p.name) || { name: p.name, pid: null, count: 0, users: new Set(), cpuPercent: 0, memoryPercent: 0, memoryBytes: 0, threads: 0, state: "" };
    g.count += 1;
    g.users.add(p.user);
    g.cpuPercent += p.cpuPercent || 0;
    g.memoryPercent += p.memoryPercent || 0;
    g.memoryBytes += p.memoryBytes || 0;
    g.threads += p.threads || 0;
    groups.set(p.name, g);
  }
  return [...groups.values()].map((g) => ({
    ...g, user: [...g.users].join(", "), cpuPercent: Math.round(g.cpuPercent * 10) / 10,
    memoryPercent: Math.round(g.memoryPercent * 100) / 100, threads: g.threads || null,
  }));
}

export function sortProcesses(items, sort) {
  const sign = sort.dir === "asc" ? 1 : -1;
  return [...items].sort((a, b) => {
    const x = a[sort.key];
    const y = b[sort.key];
    const xm = x === null || x === undefined || x === "";
    const ym = y === null || y === undefined || y === "";
    if (xm || ym) return xm === ym ? 0 : xm ? 1 : -1;
    if (typeof x === "string") return x.localeCompare(y) * sign;
    return (x - y) * sign || (b.cpuPercent || 0) - (a.cpuPercent || 0);
  });
}

export function visibleProcesses(view) {
  const words = (view.q || "").toLowerCase().split(/\s+/).filter(Boolean);
  let items = view.data?.items || [];
  if (words.length) items = items.filter((p) => words.every((w) => `${p.name} ${p.user} ${p.pid}`.toLowerCase().includes(w)));
  if (view.group) items = groupByName(items);
  return sortProcesses(items, view.sort);
}

function heading([key, text], sort) {
  const active = sort.key === key;
  const aria = active ? (sort.dir === "asc" ? "ascending" : "descending") : "none";
  return `<th scope="col" aria-sort="${aria}"${["pid", "cpuPercent", "memoryPercent", "memoryBytes", "threads"].includes(key) ? ' class="num-col"' : ""}>` +
    `<button type="button" class="sort-btn" data-sort-proc="${key}">${esc(text)}<span class="sort-arrow" aria-hidden="true">${active ? (sort.dir === "asc" ? "▲" : "▼") : ""}</span></button></th>`;
}

function cpuCell(value) {
  if (!isNum(value)) return `<td class="num-col">—</td>`;
  const width = Math.min(100, value);
  const level = value >= 90 ? "problem" : value >= 50 ? "warn" : "ok";
  return `<td class="num-col cpu-cell"><span class="cpu-bar meter-${level}"><span style="width:${width.toFixed(1)}%"></span></span><span class="num">${esc(num(value, 1))}%</span></td>`;
}

export function renderProcesses(view, cores) {
  const data = view.data;
  const head = `<div class="section-head"><div><h2>Processes${data?.available ? ` <span class="count">${esc(data.total ?? data.items.length)}</span>` : ""}</h2>` +
    `<p>${data?.available ? `The busiest ${data.items.length} by CPU and memory${data.checkedAt ? ` · read ${esc(ago(data.checkedAt))}` : ""} · CPU is per core${isNum(cores) ? `, so this node goes up to ${cores * 100}%` : ""}` : "What uses this node's CPU and memory"}</p></div></div>`;
  if (view.error) return `<section class="panel processes">${head}<p class="muted-note">${esc(view.error)}</p></section>`;
  if (!data) return `<section class="panel processes">${head}<div class="loading" aria-busy="true">Reading processes…</div></section>`;
  if (!data.available) return `<section class="panel processes">${head}<p class="muted-note">${esc(data.hint)}</p></section>`;
  const rows = visibleProcesses(view);
  const body = rows
    .map((p) => (
      `<tr><th scope="row"><span class="proc-name">${esc(p.name)}</span>${view.group && p.count > 1 ? ` <span class="count">×${p.count}</span>` : ""}</th>` +
      `<td class="num-col">${view.group ? "" : esc(p.pid)}</td><td>${esc(p.user)}</td>` +
      cpuCell(p.cpuPercent) +
      `<td class="num-col">${isNum(p.memoryPercent) ? esc(num(p.memoryPercent, 1)) + "%" : "—"}</td>` +
      `<td class="num-col">${esc(bytes(p.memoryBytes))}</td><td class="num-col">${isNum(p.threads) ? esc(p.threads) : "—"}</td>` +
      `<td><span title="${esc(STATE_TEXT[p.state] || p.state || "")}">${esc(view.group ? "" : STATE_TEXT[p.state] || p.state || "")}</span></td></tr>`
    ))
    .join("");
  return (
    `<section class="panel processes">${head}` +
    (data.stale ? `<div class="callout callout-warn">This list is older than a minute; the node may have stopped reporting.</div>` : "") +
    `<div class="toolbar"><label class="search"><span aria-hidden="true">⌕</span><input id="process-search" type="search" placeholder="Filter by process, user or PID…" aria-label="Filter processes" value="${esc(view.q)}"></label>` +
    `<label class="check"><input id="process-group" type="checkbox"${view.group ? " checked" : ""}> Group by program</label></div>` +
    `<div class="table-scroll proc-scroll"><table class="node-table proc-table"><thead><tr>${COLUMNS.map((c) => heading(c, view.sort)).join("")}</tr></thead>` +
    `<tbody>${body || `<tr><td colspan="8" class="muted-note">Nothing matches.</td></tr>`}</tbody></table></div>` +
    `<p class="muted-note">Program names only: LabMon never reads command-line arguments, which can hold passwords.</p></section>`
  );
}
