// Run with: node --test tests/js/
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { relativeUrl } from "../../assets/js/api.js";
import { renderSettings } from "../../assets/js/settings.js";

const settings = (overrides = {}, locked = {}, mcp = {}) => ({
  revision: "r1",
  canEdit: true,
  editNote: null,
  values: { poll_seconds: 15, history_days: 90, check_hosts: [], lifecycle: { quiet_days: 30, sunset_days: 90 }, alerts: { enabled: true, repeat_hours: 0, rules: {} } },
  schema: { poll_seconds: { min: 5, max: 3600 }, history_days: { min: 1, max: 400 }, lifecycle_days: { min: 1, max: 3650 }, repeat_hours: { min: 0, max: 168 }, check_hosts: { max: 50 }, rules: [] },
  locked: {
    access: { enabled: false, users: [], counts: {} }, notify: [{ type: "ntfy", to: "ntfy.sh" }], bind: "192.168.1.10", port: 8187, hubHostname: "192.168.1.10",
    publicMcp: { enabled: false }, sshKey: { path: "/k", exists: true }, registry: "/r", stateDir: "/s", collectorPort: 61208, edit: "Edit it", ...locked,
  },
  backups: [],
  configPath: "/c/config.json",
  health: { release: "dev" },
  setup: { dashboard: "http://localhost:8187/", hub: "localhost", nodes: [], commands: [], docs: [], mcp: { overSsh: "claude mcp add --scope user labmon -- ssh pat@homebox labmon mcp", overHttp: null, publicUrl: null, ...mcp } },
  ...overrides,
});
const view = (data) => ({ data, draft: structuredClone(data.values) });

test("API paths are relative, so a path prefix in front of the hub works", () => {
  assert.equal(relativeUrl("/api/overview"), "api/overview");
  assert.equal(relativeUrl("api/overview"), "api/overview");
  const html = readFileSync(new URL("../../index.html", import.meta.url), "utf8");
  assert.doesNotMatch(html, /(href|src)="\/(?!\/)/);
});

test("an open hub hides Save and Send a test from other machines and says why", () => {
  const note = "This hub has no access policy, so its settings cannot be changed in the browser. Edit config.json on the hub and restart it.";
  const html = renderSettings(view(settings({ canEdit: false, editNote: note })), "config");
  assert.ok(html.includes(note));
  assert.doesNotMatch(html, /data-settings-action="save"/);
  assert.doesNotMatch(html, /data-settings-action="test"/);
  assert.match(html, /anyone who can reach the hub can edit/);
  const editable = renderSettings(view(settings({}, { bind: "tailscale" })), "config");
  assert.match(editable, /data-settings-action="save"/);
  assert.match(editable, /anyone on the tailnet can edit/);
});

test("the setup tab labels MCP over HTTP for how this hub is reached", () => {
  const html = renderSettings(view(settings({}, {}, {
    overHttp: "claude mcp add --scope user --transport http labmon http://localhost:8187/mcp",
    overHttpNote: "Over HTTP through an SSH tunnel to the hub",
    overHttpToken: 'claude mcp add --scope user --transport http labmon http://localhost:8187/mcp --header "Authorization: Bearer TOKEN"',
  })), "setup");
  assert.match(html, /ssh pat@homebox labmon mcp/);
  assert.match(html, /Over HTTP through an SSH tunnel/);
  assert.doesNotMatch(html, /Tailscale login/);
  assert.match(html, /labmon token add/);
  const off = renderSettings(view(settings()), "setup");
  assert.match(off, /MCP over HTTP is off/);
  assert.doesNotMatch(off, /Authorization: Bearer/);
});
