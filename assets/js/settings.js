// LabMon settings: its own health, the settings that can change here, and how it is set up.
// Locked settings (access, notification targets, addresses, keys) are shown with how to change them on the hub.

import { esc, ago, bytes, uptime, num } from "./format.js";
import { dot, pill, empty } from "./ui.js";

export const SETTINGS_TABS = [["", "Health"], ["config", "Configuration"], ["setup", "Setup"]];
const LEVEL_TEXT = { ok: "Healthy", warn: "Needs a look", problem: "Problem", unknown: "Starting", info: "Note" };

export const cloneValues = (values) => JSON.parse(JSON.stringify(values));

// A notification target's name: "webhook (discord)" for a webhook in another format.
export const targetLabel = (t) => (t.format ? `${t.type} (${t.format})` : t.type);

// Lines like "poll_seconds 15 → 30" for the save bar; matches the hub's own wording.
export function pendingChanges(saved, draft) {
  const flat = (o, prefix = "", out = {}) => {
    for (const [k, v] of Object.entries(o || {})) {
      if (v && typeof v === "object" && !Array.isArray(v)) flat(v, `${prefix}${k}.`, out);
      else out[prefix + k] = v;
    }
    return out;
  };
  const show = (v) => (v === null || v === false || v === undefined ? "off" : v === true ? "on" : Array.isArray(v) ? v.join(", ") || "none" : String(v));
  const a = flat(saved);
  const b = flat(draft);
  return [...new Set([...Object.keys(a), ...Object.keys(b)])]
    .sort()
    .filter((k) => JSON.stringify(a[k]) !== JSON.stringify(b[k]))
    .map((k) => `${k} ${show(a[k])} → ${show(b[k])}`);
}

// One form field changed: update the draft. Returns true when it changed something.
export function settingsInput(el, draft) {
  const key = el.dataset.setting;
  const rule = el.dataset.rule;
  const toInt = (v) => (v === "" || v === null ? null : Number.isFinite(Number(v)) ? Math.round(Number(v)) : v);
  if (key === "poll_seconds" || key === "history_days") draft[key] = toInt(el.value);
  else if (key === "lifecycle.quiet_days" || key === "lifecycle.sunset_days") draft.lifecycle[key.split(".")[1]] = toInt(el.value);
  else if (key === "check_hosts") draft.check_hosts = el.value.split(/[\s,]+/).map((h) => h.trim().toLowerCase()).filter(Boolean);
  else if (key === "alerts.enabled") draft.alerts.enabled = el.checked;
  else if (key === "alerts.repeat_hours") draft.alerts.repeat_hours = toInt(el.value);
  else if (rule && el.dataset.part === "bool") draft.alerts.rules[rule] = el.checked;
  else if (rule && el.dataset.part === "on") draft.alerts.rules[rule] = el.checked ? Number(el.dataset.fallback) : null;
  else if (rule && el.dataset.part === "value") draft.alerts.rules[rule] = el.value === "" ? null : toInt(el.value);
  else return false;
  return true;
}

const tabs = (active) =>
  `<nav class="segmented settings-tabs" aria-label="Settings sections">` +
  SETTINGS_TABS.map(([id, text]) => `<a href="#settings${id ? "/" + id : ""}"${id === active ? ' aria-current="page"' : ""}>${esc(text)}</a>`).join("") +
  `</nav>`;

const stat = (label, value, sub = "") => `<div class="stat"><span class="stat-label">${esc(label)}</span><strong class="num">${esc(value)}</strong><small>${esc(sub)}</small></div>`;

function healthTab(s) {
  const h = s.health;
  const issues = h.checks.filter((c) => c.level === "warn" || c.level === "problem").length;
  const title = h.level === "ok" ? "LabMon is healthy" : `${issues} ${issues === 1 ? "thing needs" : "things need"} a look`;
  const rows = h.checks
    .map((c) => `<li class="svc-row level-${esc(c.level)}">${dot(c.level === "info" ? "neutral" : c.level)}<span class="svc-name">${esc(c.title)}${c.detail ? `<small>${esc(c.detail)}</small>` : ""}</span><span class="svc-state">${esc(LEVEL_TEXT[c.level] || c.level)}</span></li>`)
    .join("");
  return (
    `<section class="hero hero-${esc(h.level)}">${dot(h.level)}<div><h1>${esc(title)}</h1><p>LabMon ${esc(h.version || "")} · release ${esc(h.release)} · running since ${esc(ago(h.startedAt))} · Python ${esc(h.python)} on ${esc(h.platform)}</p></div></section>` +
    (s.restartNeeded.length ? `<div class="callout callout-warn">${dot("warn")}The config file changed by hand (${esc(s.restartNeeded.join(", "))}). Restart LabMon on the hub to use it: <code>systemctl --user restart labmon-hub</code></div>` : "") +
    `<div class="stats">` +
    stat("Uptime", uptime(h.uptimeSeconds), `since ${new Date(h.startedAt).toLocaleString()}`) +
    stat("Last poll", h.lastPoll ? `${num(h.lastPoll.seconds, 1)} s` : "—", h.lastPoll ? `every ${h.pollSeconds} s · ${ago(h.lastPoll.at)}` : "waiting") +
    stat("Nodes reporting", `${h.nodes.reporting} / ${h.nodes.total}`, h.nodes.reporting === h.nodes.total ? "all reachable" : "some unreachable") +
    stat("Database", bytes(h.databaseBytes), h.freeBytes !== null ? `${bytes(h.freeBytes)} free` : "") +
    stat("Release", h.release, "running now") +
    `</div><section class="panel"><div class="section-head"><h2>Self-checks <span class="count">${h.checks.length}</span></h2></div><ul class="svc-rows">${rows}</ul></section>`
  );
}

function number(id, setting, value, { min, max }, disabled, extra = "") {
  return `<input id="${id}" class="num-input" type="number" inputmode="numeric" min="${min}" max="${max}" step="1" value="${esc(value ?? "")}" data-setting="${setting}"${disabled}${extra}>`;
}

function ruleRow(rule, value, disabled) {
  const id = `rule-${rule.name}`;
  if (rule.type === "bool") {
    return `<tr><th scope="row"><label for="${id}">${esc(rule.text)}</label></th><td colspan="2"><label class="toggle"><input id="${id}" type="checkbox" data-rule="${rule.name}" data-part="bool"${value ? " checked" : ""}${disabled}><span>${value ? "On" : "Off"}</span></label></td><td class="muted">default ${rule.default ? "on" : "off"}</td></tr>`;
  }
  const on = value !== null && value !== undefined;
  const fallback = on ? value : rule.suggested ?? rule.default ?? rule.min;
  return (
    `<tr><th scope="row"><label for="${id}">${esc(rule.text)}</label></th>` +
    `<td><label class="toggle"><input type="checkbox" aria-label="Turn on: ${esc(rule.text)}" data-rule="${rule.name}" data-part="on" data-fallback="${esc(fallback)}"${on ? " checked" : ""}${disabled}><span>${on ? "On" : "Off"}</span></label></td>` +
    `<td>${on ? `<input id="${id}" class="num-input" type="number" min="${rule.min}" max="${rule.max}" step="1" value="${esc(value)}" data-rule="${rule.name}" data-part="value"${disabled}> <span class="muted">${esc(rule.unit || "")}</span>` : `<span class="muted">—</span>`}</td>` +
    `<td class="muted">default ${rule.default === null ? "off" : `${rule.default} ${esc(rule.unit || "")}`}</td></tr>`
  );
}

function configTab(s, view) {
  const d = view.draft;
  const disabled = s.canEdit ? "" : " disabled";
  const changes = pendingChanges(s.values, d);
  const L = s.locked;
  const saveBar =
    `<div class="save-bar${changes.length ? " has-changes" : ""}">` +
    `<div class="save-summary">${changes.length ? `<strong>${changes.length} unsaved change${changes.length === 1 ? "" : "s"}</strong><small>${esc(changes.join(" · "))}</small>` : `<span class="muted">${s.canEdit ? "No unsaved changes" : esc(s.editNote || "You can view these settings but not change them")}</span>`}</div>` +
    (s.canEdit ? `<button type="button" class="btn ghost" data-settings-action="discard">Discard</button><button type="button" class="btn primary" data-settings-action="save"${view.saving ? " disabled" : ""}>${view.saving ? "Saving…" : "Save changes"}</button>` : "") +
    `</div>`;
  const notify = L.notify.length
    ? `<ul class="svc-rows">${L.notify.map((t) => `<li class="svc-row">${dot("ok")}<span class="svc-name">${esc(targetLabel(t))}<small>${esc(t.to || "")}</small></span></li>`).join("")}</ul>`
    : `<p class="muted-note">No notification targets. Alerts appear in the activity feed only.</p>`;
  const testResult = view.testResult
    ? `<ul class="svc-rows">${view.testResult.sent.map((r) => `<li class="svc-row level-${r.ok ? "ok" : "problem"}">${dot(r.ok ? "ok" : "problem")}<span class="svc-name">${esc(targetLabel(r))}</span><span class="svc-state">${r.ok ? "Sent" : esc(r.error || "Failed")}</span></li>`).join("")}</ul>`
    : "";
  const access = L.access.enabled
    ? L.access.users.length
      ? L.access.users.map((u) => `<code class="catalog-code">${esc(u.login)}</code> ${esc(u.role)}`).join("<br>")
      : Object.entries(L.access.counts).map(([role, n]) => `${n} ${esc(role)}`).join(" · ")
    : `<span class="text-warn">Off: anyone ${L.bind === "tailscale" ? "on the tailnet" : "who can reach the hub"} can edit projects and tasks</span>`;
  const locked = [
    ["Access policy", access],
    ["Dashboard address", `<code class="catalog-code">${esc(L.bind)}:${esc(L.port)}</code> · ${esc(L.hubHostname)}`],
    ["Public endpoint for chat apps", L.publicMcp.enabled ? `<code class="catalog-code">${esc(L.publicMcp.url)}</code>` : "Off"],
    ["SSH key for SSH nodes", `<code class="catalog-code">${esc(L.sshKey.path)}</code>${L.sshKey.fingerprint ? `<br><small class="muted">${esc(L.sshKey.fingerprint)}</small>` : L.sshKey.exists ? "" : ` <span class="muted">(not created yet)</span>`}`],
    ["Node registry", `<code class="catalog-code">${esc(L.registry)}</code>`],
    ["Data folder", `<code class="catalog-code">${esc(L.stateDir)}</code>`],
    ["Collector port on nodes", esc(L.collectorPort)],
  ];
  return (
    `<div class="split split-even settings-grid">` +
    `<section class="panel"><div class="section-head"><h2>Collection</h2></div>` +
    `<label class="setting-row" for="set-poll"><span><b>Poll every</b><small>How often the hub reads every node (5–3600 seconds).</small></span><span>${number("set-poll", "poll_seconds", d.poll_seconds, s.schema.poll_seconds, disabled)} <span class="muted">seconds</span></span></label>` +
    `<label class="setting-row" for="set-history"><span><b>Keep hourly history for</b><small>Charts for 7, 30 and 90 days use it (1–400 days).</small></span><span>${number("set-history", "history_days", d.history_days, s.schema.history_days, disabled)} <span class="muted">days</span></span></label>` +
    `<label class="setting-row" for="set-quiet"><span><b>Call things quiet after</b><small>Projects without activity, and services or containers not running, get a Quiet tag.</small></span><span>${number("set-quiet", "lifecycle.quiet_days", d.lifecycle.quiet_days, s.schema.lifecycle_days, disabled)} <span class="muted">days</span></span></label>` +
    `<label class="setting-row" for="set-sunset"><span><b>Suggest archiving after</b><small>They are listed as sunset candidates on the Projects page.</small></span><span>${number("set-sunset", "lifecycle.sunset_days", d.lifecycle.sunset_days, s.schema.lifecycle_days, disabled)} <span class="muted">days</span></span></label>` +
    `<label class="setting-row stack" for="set-hosts"><span><b>Extra health-check hosts</b><small>Hosts that health checks and catalog cards may probe besides your nodes, one per line (at most ${s.schema.check_hosts.max}).</small></span>` +
    `<textarea id="set-hosts" rows="4" data-setting="check_hosts" spellcheck="false"${disabled}>${esc(d.check_hosts.join("\n"))}</textarea></label></section>` +
    `<section class="panel"><div class="section-head"><h2>Notifications</h2>${s.canEdit && L.notify.length ? `<button type="button" class="btn small" data-settings-action="test"${view.testing ? " disabled" : ""}>${view.testing ? "Sending…" : "Send a test"}</button>` : ""}</div>` +
    notify + testResult +
    `<p class="muted-note">Targets hold secrets, so they are changed in the config file on the hub, not here.</p></section>` +
    `</div>` +
    `<section class="panel"><div class="section-head"><div><h2>Alert rules</h2><p>An alert fires when its condition lasts long enough, appears in the activity feed and is sent to your targets.</p></div>` +
    `<label class="toggle"><input id="set-alerts" type="checkbox" data-setting="alerts.enabled"${d.alerts.enabled ? " checked" : ""}${disabled}><span>${d.alerts.enabled ? "Alerts on" : "Alerts off"}</span></label></div>` +
    `<div class="table-scroll"><table class="node-table rules-table"><thead><tr><th scope="col">Alert when</th><th scope="col">Rule</th><th scope="col">Threshold</th><th scope="col">Default</th></tr></thead><tbody>` +
    s.schema.rules.map((r) => ruleRow(r, d.alerts.rules[r.name], disabled)).join("") +
    `</tbody></table></div>` +
    `<label class="setting-row" for="set-repeat"><span><b>Repeat a firing alert every</b><small>0 sends it once.</small></span><span>${number("set-repeat", "alerts.repeat_hours", d.alerts.repeat_hours, s.schema.repeat_hours, disabled)} <span class="muted">hours</span></span></label></section>` +
    saveBar +
    `<section class="panel"><div class="section-head"><div><h2>Set on the hub</h2><p>${esc(L.edit)}</p></div></div>` +
    `<dl class="facts settings-facts">${locked.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${v}</dd>`).join("")}</dl>` +
    `<p class="muted-note">Config file <code class="catalog-code">${esc(s.configPath)}</code>${s.backups.length ? ` · every save keeps a backup beside it (latest: ${esc(s.backups[s.backups.length - 1])})` : " · every save keeps a backup beside it"}</p></section>`
  );
}

function copyRow(id, value, label) {
  return `<div class="copy-row"><input id="${id}" readonly value="${esc(value)}" data-select-all aria-label="${esc(label)}"><button type="button" class="btn small" data-copy="#${id}">Copy</button></div>`;
}

function setupTab(s) {
  const u = s.setup;
  const nodes = u.nodes
    .map((n) => `<tr><th scope="row"><a href="#nodes/${encodeURIComponent(n.id)}"><span><strong>${esc(n.name || n.id)}</strong></span></a></th><td>${pill(n.transport === "ssh" ? "info" : "ok", n.transport === "ssh" ? "SSH" : "Tailscale")}</td><td><code class="catalog-code">${esc(n.address || "")}</code></td></tr>`)
    .join("");
  return (
    `<div class="split split-even settings-grid">` +
    `<section class="panel"><div class="section-head"><h2>Connect an agent</h2></div>` +
    `<p class="muted-note">Over SSH to the hub (works for every agent that runs a command):</p>${copyRow("setup-mcp-ssh", u.mcp.overSsh, "MCP over SSH")}` +
    (u.mcp.overHttp ? `<p class="muted-note">${esc(u.mcp.overHttpNote || "Over your tailnet, as your Tailscale login:")}</p>${copyRow("setup-mcp-http", u.mcp.overHttp, "MCP over HTTP")}` : `<p class="muted-note">MCP over HTTP is off until the config has an access policy.</p>`) +
    (u.mcp.overHttpToken ? `<p class="muted-note">With an access token, for agents Tailscale cannot identify (make one on the hub with <code>labmon token add NAME --role write</code> and put it in <code>LABMON_TOKEN</code>):</p>${copyRow("setup-mcp-token", u.mcp.overHttpToken, "MCP over HTTP with an access token")}` : "") +
    (u.mcp.publicUrl ? `<p class="muted-note">Chat apps (public endpoint):</p>${copyRow("setup-mcp-public", u.mcp.publicUrl, "Public MCP URL")}` : "") +
    `</section>` +
    `<section class="panel"><div class="section-head"><h2>This hub</h2></div><dl class="facts settings-facts">` +
    `<dt>Dashboard</dt><dd><code class="catalog-code">${esc(u.dashboard)}</code></dd><dt>Hub</dt><dd>${esc(u.hub)}</dd>` +
    `<dt>Release</dt><dd>${esc(s.health.release)}</dd><dt>Config</dt><dd><code class="catalog-code">${esc(s.configPath)}</code></dd>` +
    `<dt>Docs</dt><dd>${u.docs.map(([t, href]) => `<a class="text-link" href="${esc(href)}" target="_blank" rel="noopener noreferrer">${esc(t)}</a>`).join(" · ")}</dd></dl></section>` +
    `</div>` +
    `<section class="panel panel-table"><div class="section-head table-head"><h2>Registered nodes <span class="count">${u.nodes.length}</span></h2></div>` +
    (nodes ? `<div class="table-scroll"><table class="node-table"><thead><tr><th scope="col">Node</th><th scope="col">Reached over</th><th scope="col">Collector</th></tr></thead><tbody>${nodes}</tbody></table></div>` : empty("No nodes registered")) +
    `</section>` +
    `<section class="panel"><div class="section-head"><h2>Commands on the hub</h2></div><table class="keys-table"><tbody>` +
    u.commands.map(([t, c]) => `<tr><td><code class="catalog-code">${esc(c)}</code></td><td>${esc(t)}</td></tr>`).join("") +
    `</tbody></table></section>`
  );
}

export function renderSettings(view, tab) {
  const head = `<header class="page-head"><div><h1>LabMon settings</h1><p class="lede">LabMon's own health, the settings you can change here, and how this hub is set up.</p></div>${tabs(tab || "")}</header>`;
  if (view.error) return head + empty("Settings are not available", view.error);
  if (!view.data) return head + `<div class="loading" aria-busy="true">Loading LabMon's settings…</div>`;
  if (tab === "config") return head + configTab(view.data, view);
  if (tab === "setup") return head + setupTab(view.data);
  return head + healthTab(view.data);
}
