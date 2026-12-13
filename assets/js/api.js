// Thin client for the tracker API served by scripts/serve.py.
// Same-origin only; the server checks Host/Origin on writes. Paths are sent relative to the page, so the
// dashboard also works behind a reverse proxy that serves it under a path prefix (https://example.com/labmon/).

const TIMEOUT_MS = 12000;

export class ApiError extends Error {
  constructor(message, status, current, problems, code) {
    super(message);
    this.status = status;
    this.code = code; // the server's error code, e.g. "confirm_needed"
    this.current = current;
    this.problems = problems; // a refused layout: [{path, message}]
  }
}

export const relativeUrl = (path) => String(path).replace(/^\/+/, "");

async function request(path, { method = "GET", body } = {}) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), TIMEOUT_MS);
  try {
    const response = await fetch(relativeUrl(path), {
      method,
      credentials: "same-origin",
      cache: "no-store",
      signal: controller.signal,
      headers: body ? { "Content-Type": "application/json" } : {},
      body: body ? JSON.stringify(body) : undefined,
    });
    let data = {};
    try {
      data = await response.json();
    } catch {
      // Non-JSON error pages carry no useful message.
    }
    if (!response.ok) {
      const message = data.message || data.error?.message || `Request failed (${response.status})`;
      throw new ApiError(message, response.status, data.current, data.problems, data.error?.code);
    }
    return data;
  } catch (error) {
    if (error.name === "AbortError") throw new ApiError("The tracker took too long to respond.", 0);
    if (error instanceof ApiError) throw error;
    throw new ApiError("Can't reach the tracker. Check your Tailscale connection.", 0);
  } finally {
    clearTimeout(timer);
  }
}

export const api = {
  overview: () => request("/api/overview"),
  agents: (window) => request("/api/agents" + (window ? `?window=${encodeURIComponent(window)}` : "")),
  agentSession: (id) => request(`/api/agents/session/${encodeURIComponent(id)}`),
  dashboard: (proposal) => request("/api/dashboard" + (proposal ? `?proposal=${encodeURIComponent(proposal)}` : "")),
  catalog: () => request("/api/catalog"),
  widgetCatalog: () => request("/api/dashboard/catalog"),
  settings: () => request("/api/settings"),
  itemHistory: (url) => request(url),
  processes: (node) => request(`/api/processes/${encodeURIComponent(node)}`),
  saveSettings: (body) => request("/api/settings", { method: "PATCH", body }),
  testNotification: () => request("/api/settings/test-notification", { method: "POST", body: {} }),
  proposeLayout: (body) => request("/api/dashboard/proposals", { method: "POST", body }),
  history: (node, range) => request(`/api/history?node=${encodeURIComponent(node)}&range=${encodeURIComponent(range)}`),
  createProject: (body) => request("/api/projects", { method: "POST", body }),
  updateProject: (id, body) => request(`/api/projects/${encodeURIComponent(id)}`, { method: "PATCH", body }),
  createTask: (body) => request("/api/tasks", { method: "POST", body }),
  updateTask: (id, body) => request(`/api/tasks/${encodeURIComponent(id)}`, { method: "PATCH", body }),
  deleteTask: (id, revision) =>
    request(`/api/tasks/${encodeURIComponent(id)}?revision=${encodeURIComponent(revision)}`, { method: "DELETE" }),
  addNote: (body) => request("/api/notes", { method: "POST", body }),
  addMute: (body) => request("/api/alerts/mutes", { method: "POST", body }),
  removeMute: (id) => request(`/api/alerts/mutes/${encodeURIComponent(id)}`, { method: "DELETE" }),
};
