---
title: Find your way around
description: The dashboard's pages, search, keyboard shortcuts and view settings.
---

Open `http://<hub>.<your-tailnet>.ts.net:8187/` from any device on your
tailnet, using the hub's full Tailscale name. The top bar has search and
**Customize**; the sidebar on the left lists the pages.

On your phone, connect the Tailscale app and open the same address in its
browser. The layout adapts to narrow screens: the page bar under the top bar
scrolls sideways (a glow at its edge shows there is more), and the process
table keeps only the program, user, CPU and memory columns.

## The pages

| Page | Shortcut | What it shows |
|---|---|---|
| **Home** | <kbd>g</kbd> <kbd>h</kbd> | The overall status, cluster totals (each opens its breakdown), what needs attention, firing alerts, charts and node cards (problems first). Its widgets are yours to change. |
| **Agents** | | Every Claude Code and Codex session on your machines: which need you, which work, which finished. See [Watch your coding agents](/dashboard/agents/). |
| **Nodes** | <kbd>g</kbd> <kbd>n</kbd> | Every node with live metrics. Filter by name, role or tag, by status, or by one tag or role; click a heading to sort; open a node for its history, services and containers. |
| **Services** | <kbd>g</kbd> <kbd>s</kbd> | Every listed service on every node, with filters by name, node, tag or role, and status. Each shows how long it has been running or when it last ran. |
| **Catalog** | <kbd>g</kbd> <kbd>c</kbd> | What runs in the homelab and how to use it, with each service's health, and cards waiting for your approval. |
| **Projects** | <kbd>g</kbd> <kbd>p</kbd> | The project tracker, with last activity and sunset candidates. See [Projects and tasks](/dashboard/projects/). |
| **Tasks** | <kbd>g</kbd> <kbd>t</kbd> | A task board across projects. |
| **Activity** | <kbd>g</kbd> <kbd>a</kbd> | Changes, notes and alerts, with who made each change. |
| **Tailnet** | | Every device on your tailnet: online, last seen, key expiry, tags and exit nodes. |
| **Settings** | <kbd>g</kbd> <kbd>m</kbd> | LabMon's own health, the settings you can change in the browser, and setup details. See [Settings, health and setup](/operations/running/#settings-health-and-setup). |

Your layout can add pages of its own and reorder or hide these; hidden pages
stay reachable by link. See [Edit the layout](/dashboard/layout/).

## Many nodes

Give nodes `tags` in the registry (see
[Other files](/reference/configuration/#other-files)), for example `rack-a`,
`gpu` or `office`. Then:

- the **Nodes** and **Services** pages can show one tag, or one role that
  several nodes share, and the text filter also matches tags;
- a node-grid widget can show only nodes with some tags or a role (`tags` and
  `role` in [the widget's options](/reference/widgets/#node-grid)), so a page
  per rack or site needs no list of node ids;
- a node grid with more than 8 nodes gets its own filter box.

Node cards always show nodes with a problem first, then those that need a
look. Filters last until you reload the page.

## What makes up a total

Click any total on the home page, or move to it with <kbd>Tab</kbd> and press
<kbd>Enter</kbd>. A panel opens on the right with what makes up the number. It
updates with every poll while it is open.

| Total | The panel shows |
|---|---|
| **Nodes online** | Every node, problems first with the reason, how old its data is, its response time, and whether the hub reads it through Tailscale or SSH. |
| **CPU** | Cores in use, the busiest and hottest node and the highest load; each node with its cores, load, temperature and last 24 hours; the busiest programs across all nodes. CPU per program is per core, so 100% is one core. |
| **Memory**, **Disk** | Used and free, the fullest node and the one with the most room; each node with its last 24 hours. Memory also lists the busiest programs. |
| **Network** | Traffic in and out, and each node compared with the busiest one, with its last 24 hours. |
| **Services**, **Environments** | What is not running first, then the rest by node. Select one for its history; **Back** returns to the panel. |

![The CPU breakdown panel open beside the home page: 21.6% of 40 cores in use, the busiest node, the hottest node at 92 °C and the highest load, then each node with its cores, load, temperature and a 24-hour chart](../../../assets/screens/breakdown.jpg)

A totals widget limited to some nodes breaks down only those nodes. Programs
are listed by name only, never with their arguments. <kbd>Esc</kbd> closes the
panel, and so does going to another page.

## Read a chart

Hover any chart (in a breakdown, on a node's page or in a chart widget) for
the value at that moment. On a phone, drag along the chart. The readout shows:

- the exact value, its date and time, and how long ago that was;
- what else the hub recorded then: busy cores, temperature and clock speed
  with CPU; gigabytes used of the node's size with memory and disk (marked
  ≈, because they use today's size); in and out together for network;
- **highest in view** or **lowest in view** at the peak and the low.

![A node's CPU chart in the side panel, with range buttons from 1 hour to 90 days; the pointer rests on the chart and the readout shows CPU 61.9%, about 5 of 8 cores busy, the temperature and clock speed, and the time](../../../assets/screens/chart.jpg)

A chart spans its whole range up to now, and each point sits at the time it
was read. Where the hub has no readings (the node was asleep, down or
unreachable) the line stops and starts again after the gap, so an outage
shows as an empty stretch instead of a line drawn across it.

On the 7-, 30- and 90-day ranges each point is an hourly average, and the
readout says which hour. Each 24-hour chart in a breakdown has a line under
it with the average, the peak and when it was, and the low. A refresh waits
while you read a chart, so the readout does not disappear under a still
pointer.

## Search

The search box in the top bar (<kbd>⌘K</kbd>, or <kbd>Ctrl</kbd>+<kbd>K</kbd>
on Windows and Linux) jumps to any page, node, service, container, project,
task or catalog card. <kbd>/</kbd> searches the current page.

![The search box with the word media typed in, listing the node media, the catalog card Media library MCP and the project Media server](../../../assets/screens/search-closeup.jpg)

## Keyboard shortcuts

Press <kbd>?</kbd> in the dashboard for this list.

| Keys | Action |
|---|---|
| <kbd>g</kbd> then a letter | Open a page (see the table above); <kbd>g</kbd> <kbd>l</kbd> opens the layout editor |
| <kbd>/</kbd> | Search this page (or everything) |
| <kbd>⌘K</kbd> / <kbd>Ctrl</kbd>+<kbd>K</kbd> | Search everything |
| <kbd>r</kbd> | Refresh now |
| <kbd>,</kbd> | Customize this view |
| <kbd>[</kbd> | Collapse or expand the sidebar |
| <kbd>?</kbd> | Show the shortcuts |
| <kbd>Esc</kbd> | Close a dialog |

Shortcuts do nothing while you type in a field.

## Make the view your own

**Customize** (the ⚙ button, or <kbd>,</kbd>) holds settings that only change
how *this browser* shows things. They are stored in the browser, not on the
hub, so each device can differ:

- light, dark or system theme;
- compact density;
- °C or °F;
- the refresh rate, or paused;
- how often the Agents page updates, and how far back it looks;
- which columns the node table shows;
- which pages appear in the sidebar.

Hover over any chart to read its value at that time.

![The Customize dialog: theme, density, temperature unit, refresh rate, the Agents page's update rate and window, the node table's columns, a link to LabMon settings and the pages shown in the sidebar](../../../assets/screens/customize-closeup.jpg)

## Reading node health

![A node's page for gpu, marked Needs a look because its CPU is at 92 °C and throttling: charts for CPU, memory, disk, network, temperature and throttling with range buttons, its services and project, and its busiest processes](../../../assets/screens/node.jpg)

- A node is **not reporting** when the hub cannot reach it. After 5 minutes
  (by default) this raises an alert.
- **Disk** is the node's main data volume (`/`, or the data volume on a Mac
  or NAS). Every other file system is listed under **Disk**, and one that is
  at least 80% full also shows on the node's card. Each one alerts on its own
  at 90% (by default).
- **Throttling** is counted on Intel CPUs, read from the speed limit on macOS,
  and inferred from heat, load and clocks on other CPUs (for example AMD).
- **GPU** appears on nodes with an NVIDIA, AMD or Apple Silicon GPU: its load
  over time, and a **GPUs** panel with each GPU's memory, temperature and
  power.
- **Storage health** appears on nodes with ZFS pools, RAID arrays or drive
  sensors: each pool's health, and each drive's temperature and (if turned
  on) SMART result.
- History is kept for a day at every poll and for 90 days as hourly averages.
  Charts of 7 days and longer use the hourly averages.

## Who can see and change it

Everyone you let reach the hub on your tailnet can see the dashboard. What
they can change depends on their Tailscale login's role (`read`, `propose` or
`write`). If the header says **Open to your tailnet**, the hub has no access
policy and anyone on your tailnet can edit. See
[Give other people access](/reference/security/#give-other-people-access).

## Next

- [Edit the layout](/dashboard/layout/) in the browser.
- [Connect your agent](/agents/providers/) and let it change the layout for you.
