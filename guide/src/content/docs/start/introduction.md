---
title: What LabMon is
description: A small, free, self-hosted dashboard and alerts for the machines on your Tailscale tailnet, which your agent can read and change with your approval.
---

LabMon is a small, self-hosted dashboard for the machines on your
[Tailscale](https://tailscale.com) tailnet, and for any Linux or macOS machine
you can reach over SSH. It shows how each machine is doing, tells your phone
when something breaks, and keeps track of what runs where.

You can change the dashboard in the browser, or **ask an agent** (Claude Code,
Codex CLI, Gemini CLI and others) to do it. The agent proposes a change, you
open a preview link, and the change goes live only when you approve it.

![The LabMon home page in the demo: a banner saying seven things need attention, cluster totals for nodes, CPU, memory, disk, network and services, a list of what needs attention beside the firing alerts, and two charts; the sidebar lists Home, Agents, Nodes, Services, Catalog, Projects, Tasks, Activity, Tailnet and Settings](../../../assets/screens/home.jpg)

## What it shows

- **Node health.** Live CPU, memory, disk, network, temperature, CPU clock and
  uptime for each machine, with thermal throttling. A day of history at full
  detail and 90 days of hourly averages.
- **Processes and services.** The busiest processes on each machine, the
  services you choose (systemd, launchd, Docker, pm2 and others), and its
  containers and VMs (Incus, Podman, Docker, Proxmox VE, libvirt).
- **Alerts.** LabMon tells you when a machine stops reporting, a disk fills
  up, a service fails, a health check goes down, or a certificate or Tailscale
  key is about to expire. It sends alerts through ntfy, Discord, Slack, Gotify,
  Telegram, email or a webhook, and keeps the history.
- **Health checks.** HTTP(S), TCP and TLS checks with uptime over 24 hours,
  7 and 30 days, and certificate expiry.
- **Who is logged in.** If you turn it on for a machine: current sessions,
  recent logins and failed SSH logins.
- **Your whole tailnet.** Every device Tailscale knows: online, last seen, key
  expiry, tags and exit nodes.
- **Projects and tasks.** A small tracker for what runs where, with notes and
  an activity feed. Things that have been quiet for a long time are listed as
  sunset candidates.
- **A service catalog for your agents.** When an agent builds a service, it
  publishes a card that says how to reach and use it. You approve it, and the
  next agent finds it instead of asking you.

## What you need

- A Tailscale tailnet with MagicDNS on (recommended). LabMon is built for
  Tailscale. Without it, the hub runs on `127.0.0.1` and you open it through
  an SSH tunnel, with some limits; see
  [Without Tailscale](/start/install/#without-tailscale).
- **For the hub** (the machine that runs the dashboard): one always-on Linux
  or macOS machine, on your tailnet, with Python 3.9 or newer. A small Linux
  box or a Raspberry Pi is enough.
- **For each machine you want to watch:** Linux or macOS with Python 3.9 or
  newer and an SSH server. It does not need Tailscale if the hub can reach it
  over SSH.

You need no root access, database server, Docker, Node.js or cloud account.
LabMon is free and open source (MIT). See the [FAQ](/start/faq/) for Windows,
Docker, Raspberry Pi and other questions.

## Do I need an agent?

No. The dashboard has its own layout editor, and every change an agent can
make, you can make with the `labmon` command. An agent is a faster way to ask
for changes and to ask questions such as *"why is the NAS slow?"*. LabMon
itself needs no API key; your agent's usage is billed by its own provider.

## How it is built

The **hub** is one Python process that uses only the standard library and
keeps its data in one SQLite file. It serves the dashboard on its Tailscale
address only (on `127.0.0.1` only, for a hub without Tailscale). Each **node** runs [Glances](https://github.com/nicolargo/glances)
and a few small read-only readers. A machine without Tailscale runs nothing
permanently: the hub reads it over SSH with a key that can do nothing else.
See [Architecture](/reference/architecture/) for the details.

:::caution[Status: early]
LabMon was taken out of a personal homelab setup. The parts are tested on
Linux and macOS, but the packaging is new. Expect rough edges, and read the
[security model](/reference/security/) before you install it.
:::

## Words in this guide

| Word | Meaning |
|---|---|
| **Hub** | The one machine that runs the dashboard and collects the readings. |
| **Node** | A machine that the hub watches. |
| **Registry** | The hub's list of nodes (`nodes.json`). |
| **Bundle** | A one-time folder that you copy to a new node to add it. |
| **Layout** | The dashboard's pages and widgets. It is stored as JSON, called the *spec*. |
| **Proposal** | A layout change that waits for your approval. |
| **Role** | What a Tailscale login may do on the hub: `read`, `propose` or `write`. |
| **MCP** | Model Context Protocol: the standard way that coding agents call tools. |
| **Poll** | One round in which the hub reads every node (every 15 seconds by default). |

## LabMon and other tools

| Feature | LabMon | [Beszel](https://beszel.dev) | [Netdata](https://www.netdata.cloud) | [Uptime Kuma](https://uptime.kuma.pet) |
|---|---|---|---|---|
| Host metrics | Every 15 s | Yes | Every second | No |
| Uptime and certificate checks | HTTP, TCP, TLS | No | Some | Many kinds |
| Alerts to your phone | ntfy, Discord, Slack, Gotify, Telegram, email, webhook | Yes | Yes | Many services |
| Built for Tailscale | Yes | No | No | No |
| Projects and tasks | Yes | No | No | No |
| Changed by agents, with your approval | Yes | No | No | No |
| Hub needs | Python 3.9 | Go or Docker | Agent per node | Node.js or Docker |

Pick Netdata for deep, per-second metrics; Uptime Kuma for many kinds of
external checks and notification services; Beszel for a polished metrics hub
with Docker stats. Pick LabMon if your machines live on a tailnet and you want
one small page that also tracks what runs where, and that your agent can read
and change.

## Next

- [Try the demo](/start/demo/) on your own computer in a minute.
- [Set it up with your agent](/start/with-an-agent/), or
  [install the hub](/start/install/) yourself.
