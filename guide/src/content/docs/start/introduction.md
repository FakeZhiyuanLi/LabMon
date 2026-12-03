---
title: What LabMon is
description: A small, self-hosted dashboard for the machines on your Tailscale tailnet, which your agent can read and change with your approval.
---

LabMon is a small, self-hosted dashboard for the machines on your
[Tailscale](https://tailscale.com) tailnet, and for any Linux machine you can
reach over SSH. You **customize it by asking an agent** (Claude Code, Codex
CLI, Gemini CLI and others) instead of editing config by hand. The agent
proposes a layout, you open a preview link, and the change goes live only
when you approve it.

![The LabMon home page with made-up nodes: a status banner, cluster totals, things that need attention beside firing alerts, 7- and 30-day charts, and node cards](../../../assets/screenshot.jpg)

## What it shows

- **Node health.** Live CPU, memory, disk, network, temperature, CPU clock and
  uptime for each node, with thermal throttling (counted on Intel, inferred
  from clocks and heat elsewhere). A day of history at poll resolution and 90
  days of hourly averages.
- **Who is logged in.** If you turn it on for a node: current sessions,
  recent logins and failed SSH logins, with optional alerts.
- **Alerts.** A node stops reporting, a disk fills up, a service fails, a
  health check goes down, a certificate or a Tailscale key is about to
  expire: LabMon tells you through ntfy, a webhook or Telegram, and keeps the
  history.
- **Services and environments.** The systemd units, Docker containers and pm2
  apps on each node, and each node's containers and VMs (Incus, Podman,
  Docker).
- **Health checks.** HTTP(S), TCP and TLS checks with uptime over 24 hours,
  7 and 30 days, and certificate expiry.
- **Your whole tailnet.** Every device Tailscale knows: online, last seen, key
  expiry, tags, exit nodes, and which ones LabMon monitors.
- **Projects and tasks.** A shared tracker for what runs where, with notes and
  an activity feed. Projects and services that have been quiet for a long
  time are listed as sunset candidates.
- **A service catalog for your agents.** When an agent builds a service, it
  publishes a card that says how to reach and use it. You approve it, and the
  next agent finds it instead of asking you.

## How it is built

The **hub** is one Python process that uses only the standard library and
keeps its data in SQLite. It serves the dashboard on its Tailscale address
only. Each **node** runs [Glances](https://github.com/nicolargo/glances) plus a
small read-only service reader, or, for a machine without Tailscale, three
read-only readers that the hub calls over SSH with a key that can do nothing
else. You need no database server, no Node.js build and no cloud account.
See [Architecture](/reference/architecture/) for the details.

:::caution[Status: early]
LabMon was taken out of a personal homelab setup. The parts are tested, but
the packaging is new. Expect rough edges, and read the
[security model](/reference/security/) before you install it.
:::

## LabMon and other tools

| | LabMon | [Beszel](https://beszel.dev) | [Netdata](https://www.netdata.cloud) | [Uptime Kuma](https://uptime.kuma.pet) |
|---|---|---|---|---|
| Host metrics | Yes, every 15 s | Yes | Yes, every second | No |
| Uptime and certificate checks | HTTP, TCP, TLS | No | Some | Yes, many kinds |
| Alerts to your phone | ntfy, webhook, Telegram | Yes | Yes | Yes, many services |
| Built for Tailscale | Binds to the tailnet only; logins come from Tailscale; device list | No | No | No |
| Project and task tracker | Yes | No | No | No |
| Changed by AI agents, with your approval | Yes (MCP and CLI) | No | No | No |
| Hub needs | Python 3.9, standard library only | Go binary or Docker | Agent on each node, optional cloud | Node.js or Docker |

Pick Netdata for deep, per-second metrics; Uptime Kuma for many kinds of
external checks and notification services; Beszel for a polished metrics hub
with Docker stats. Pick LabMon if your machines live on a tailnet and you want
one small page that also tracks what runs where, and that your agent can read
and change.

## Next

- [Try the demo](/start/demo/) on your own computer in a minute.
- [Install the hub](/start/install/) when you are ready.
