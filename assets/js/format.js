// Pure formatting helpers. No DOM access; the only state is the temperature unit.

export const esc = (value) =>
  String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

export const isNum = (n) => typeof n === "number" && Number.isFinite(n);

export function num(n, digits = 0) {
  if (!isNum(n)) return "—";
  return n.toLocaleString(undefined, { maximumFractionDigits: digits, minimumFractionDigits: digits });
}

export const pct = (n, digits = 0) => (isNum(n) ? num(n, digits) + "%" : "—");

// Temperatures arrive in °C; the viewer may prefer °F (a view setting).
let tempUnit = "c";
export const setTempUnit = (unit) => {
  tempUnit = unit === "f" ? "f" : "c";
};
export const temp = (celsius, digits = 0) =>
  isNum(celsius) ? (tempUnit === "f" ? num((celsius * 9) / 5 + 32, digits) + " °F" : num(celsius, digits) + " °C") : "—";

export function bytes(value, digits = 1) {
  if (!isNum(value)) return "—";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let v = value;
  let i = 0;
  while (Math.abs(v) >= 1024 && i < units.length - 1) {
    v /= 1024;
    i += 1;
  }
  return num(v, i === 0 ? 0 : digits) + " " + units[i];
}

export const rate = (value) => (isNum(value) ? bytes(value) + "/s" : "—");

const toDate = (value) => {
  const d = value instanceof Date ? value : new Date(value);
  return Number.isNaN(d.getTime()) ? null : d;
};

export function ago(value, now = Date.now()) {
  const d = toDate(value);
  if (!d) return "never";
  const s = Math.max(0, Math.round((now - d.getTime()) / 1000));
  if (s < 10) return "just now";
  if (s < 60) return s + "s ago";
  const m = Math.round(s / 60);
  if (m < 60) return m + " min ago";
  const h = Math.round(m / 60);
  if (h < 48) return h + " h ago";
  return Math.round(h / 24) + " days ago";
}

// "3d", "5h", "12m": compact ages for dense rows.
export function shortAge(value, now = Date.now()) {
  const d = toDate(value);
  if (!d) return "";
  const m = Math.max(0, Math.round((now - d.getTime()) / 60000));
  if (m < 60) return `${m}m`;
  if (m < 2880) return `${Math.round(m / 60)}h`;
  return `${Math.round(m / 1440)}d`;
}

export const daysSince = (value, now = Date.now()) => {
  const d = toDate(value);
  return d ? (now - d.getTime()) / 86400000 : null;
};

export function dateTime(value) {
  const d = toDate(value);
  if (!d) return "—";
  return new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }).format(d);
}

export function timeOnly(value) {
  const d = toDate(value);
  if (!d) return "";
  return new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" }).format(d);
}

export function dayLabel(value, now = new Date()) {
  const d = toDate(value);
  if (!d) return "Unknown date";
  const key = (x) => x.toDateString();
  const yesterday = new Date(now);
  yesterday.setDate(now.getDate() - 1);
  if (key(d) === key(now)) return "Today";
  if (key(d) === key(yesterday)) return "Yesterday";
  return new Intl.DateTimeFormat(undefined, { weekday: "long", month: "short", day: "numeric" }).format(d);
}

export function shortDate(value) {
  const d = toDate(value && value.length === 10 ? value + "T12:00:00" : value);
  if (!d) return "";
  return new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric" }).format(d);
}

export function uptime(seconds) {
  if (!isNum(seconds)) return "—";
  const d = Math.floor(seconds / 86400);
  const h = Math.floor((seconds % 86400) / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  if (d) return d + "d " + h + "h";
  if (h) return h + "h " + m + "m";
  return m + "m";
}

export function safeURL(url) {
  try {
    const u = new URL(url);
    return u.protocol === "http:" || u.protocol === "https:" ? u.href : null;
  } catch {
    return null;
  }
}

export const hostOf = (url) => {
  try {
    return new URL(url).host;
  } catch {
    return "";
  }
};

export const LABELS = {
  planned: "Planned", active: "Active", review: "In review", blocked: "Blocked", paused: "Paused", done: "Done", archived: "Archived",
  todo: "To do", in_progress: "In progress",
  low: "Low", medium: "Medium", high: "High", urgent: "Urgent",
};

export const label = (value) => LABELS[value] || value || "—";

export function isOverdue(dueDate, status) {
  if (!dueDate || status === "done") return false;
  return new Date(dueDate + "T23:59:59").getTime() < Date.now();
}
