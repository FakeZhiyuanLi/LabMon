// Tailnet: every device the hub's tailscaled can see. Read only.

import { esc, ago, shortDate } from "./format.js";
import { dot, empty } from "./ui.js";

const DAY_MS = 86400000;
export const KEY_WARN_DAYS = 14;

export function keyState(device, now = Date.now()) {
  if (!device.keyExpiry) return { level: "ok", text: "No expiry" };
  const days = (Date.parse(device.keyExpiry) - now) / DAY_MS;
  if (!Number.isFinite(days)) return { level: "unknown", text: "Unknown" };
  if (days < 0) return { level: "problem", text: "Expired" };
  if (days <= KEY_WARN_DAYS) return { level: "warn", text: `${Math.max(0, Math.floor(days))} days left` };
  return { level: "ok", text: shortDate(device.keyExpiry.slice(0, 10)) };
}

const seen = (d) => (d.self ? "This hub" : d.online ? "Online" : d.lastSeen ? `Seen ${ago(d.lastSeen)}` : "Offline");

// The registered node a device is, by its Tailscale address or name; null when it is not monitored.
export function nodeOfDevice(device, nodes = []) {
  if (!device.monitored) return null;
  const addresses = new Set(device.addresses || []);
  const hostname = (url) => {
    try {
      return new URL(url).hostname.replace(/^\[|\]$/g, "");
    } catch {
      return "";
    }
  };
  return nodes.find((n) => addresses.has(hostname(n.source?.url || "")) || n.id === device.name || n.name === device.name) || null;
}

export function deviceRows(devices, limit = devices.length, nodes = []) {
  return devices
    .slice(0, limit)
    .map((d) => {
      const key = keyState(d);
      const node = nodeOfDevice(d, nodes);
      const level = d.online ? "ok" : "idle";
      const badges = [
        d.monitored ? '<span class="tag">Monitored</span>' : "",
        d.exitNode ? '<span class="tag">Exit node in use</span>' : d.offersExitNode ? '<span class="tag">Offers exit node</span>' : "",
      ].join("");
      return (
        `<tr${node ? ` data-href="#nodes/${encodeURIComponent(node.id)}" class="node-row" title="${esc(`Open ${node.name || node.id}`)}"` : ""}>` +
        `<td>${dot(level)} ${node ? `<a class="strong-link" href="#nodes/${encodeURIComponent(node.id)}">${esc(d.name)}</a>` : `<strong>${esc(d.name)}</strong>`} ${badges}<br><small>${esc(d.dnsName)}</small></td>` +
        `<td>${esc(d.os || "")}</td><td>${esc(d.tags.length ? d.tags.join(", ") : d.owner || "")}</td>` +
        `<td>${esc(seen(d))}</td><td class="level-${key.level}">${dot(key.level)} ${esc(key.text)}</td>` +
        `<td>${esc((d.addresses || [])[0] || "")}</td></tr>`
      );
    })
    .join("");
}

export function deviceTable(devices, limit, nodes = []) {
  return (
    `<div class="table-scroll"><table class="node-table device-table"><thead><tr><th>Device</th><th>OS</th><th>Owner or tags</th><th>Seen</th>` +
    `<th>Key expiry</th><th>Address</th></tr></thead><tbody>${deviceRows(devices, limit, nodes)}</tbody></table></div>`
  );
}

export function renderTailnet(data) {
  const tailnet = data.tailnet;
  const head = `<header class="page-head"><div><h1>Tailnet</h1><p class="lede">Every device your hub's Tailscale can see. LabMon only reads this list.</p></div></header>`;
  if (!tailnet) return head + empty("Tailnet view unavailable", "The hub could not find the tailscale command.");
  const devices = tailnet.devices || [];
  if (!devices.length) return head + empty("No devices yet", tailnet.error ? `tailscale status failed (${tailnet.error}).` : "Waiting for the first reading.");
  const expiring = devices.filter((d) => keyState(d).level !== "ok").length;
  const c = tailnet.counts || {};
  const summary =
    `<p class="meta">${c.online ?? 0} of ${c.total ?? devices.length} online · ${c.monitored ?? 0} monitored by LabMon` +
    (expiring ? ` · <span class="text-warn">${expiring} key${expiring === 1 ? "" : "s"} expiring or expired</span>` : "") +
    `</p>`;
  return head + summary + `<section class="panel panel-table">${deviceTable(devices, devices.length, data.nodes || [])}</section>`;
}
