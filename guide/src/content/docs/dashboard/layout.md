---
title: Edit the layout
description: Change the dashboard's pages and widgets in the browser or through an agent. Every change is a proposal you approve on the hub.
---

The whole dashboard (the sidebar, the pages and the widgets on each page) is
one versioned **layout**, stored as JSON (the *spec*). Nobody changes the live layout
directly. A person or an agent sends a **proposal**, you look at its preview,
and you apply it on the hub. Every applied change becomes a version that you
can roll back.

## In the browser

1. Open **Customize → Edit layout…** (or <kbd>g</kbd> <kbd>l</kbd>). Every page
   of your own also has an **Edit this page** link.
2. Reorder the sidebar, add and rename pages, and add, move, remove and set up
   widgets. The forms are built from the same
   [widget catalog](/reference/widgets/) that agents use.
3. Check the preview below the editor. It shows the page with live data.
4. Click **Send as proposal**. The editor gives you the command to apply it.
5. On the hub, run that command:

   ```sh
   labmon dashboard apply <id>
   ```

Nothing changes until you apply. Open dashboards switch to the new layout
within one poll.

The hub refuses a draft that is based on an older layout, so two editors
cannot overwrite each other. If that happens, open the editor again and redo
the change.

![The layout editor: the dashboard's name and its sidebar pages with buttons to move or remove each, and the Home page's ten widgets with an Add widget control](../../../assets/screens/layout.jpg)

## Through an agent

Ask your agent for the change in plain words, for example *"add a 24-hour disk
chart for the NAS to the home page"*. It reads the widget catalog and the live
layout, writes a proposal and gives you a preview link like:

```text
http://hub.<tailnet>:8187/index.html?proposal=1a2b3c4d
```

Open it. If you like it, run the apply command on the hub, or tell the agent
to apply it if it is connected over SSH. Agents connected over HTTP can only
propose; they cannot apply. See
[Work with your agent](/agents/agent-guide/).

## Undo a change

```sh
labmon dashboard history          # the versions and open proposals
labmon dashboard rollback 3       # go back to version 3
labmon dashboard reset            # go back to the built-in default
```

`rollback` and `reset` each add a new version. History is never deleted.

## What a layout can hold

Each page has a list of widgets: charts, node grids and tables, service lists,
health checks, alert lists, task lists, links and plain-text notes. Two
widgets in a row with `"width": "half"` share a line. The full list, with
every option, is in [Widgets and pages](/reference/widgets/).

### Health checks

An `http-check` widget lists URLs that the hub probes after every poll:
`http(s)://…`, `tcp://host:port` or `tls://host:port`. It shows up or down,
the response time, uptime over 24 hours, 7 and 30 days, and days left on the
certificate. A failed check appears in the attention list and raises an
alert.

The hub only probes registered nodes and the hosts that you list in
`check_hosts` in the [hub configuration](/reference/configuration/). A
proposal that targets any other host is rejected.

A widget holds at most 20 checks, and a layout at most 100 distinct check
URLs across all its widgets. A proposal over either limit is rejected with an
error that names the limit. See [Limits](/reference/configuration/#limits).

To add a health check without an agent:

1. If the host is not a node, add it to the extra health-check hosts on
   **Settings → Configuration**.
2. Open **Customize → Edit layout…**, pick a page of your own and add an
   **http-check** widget with the URL.
3. Click **Send as proposal**, then run the `labmon dashboard apply <id>`
   command it gives you on the hub.

## View settings are separate

Theme, units, density, table columns and hidden sidebar pages are kept in each
browser and are not part of the layout. Change them in **Customize**; see
[Make the view your own](/dashboard/tour/#make-the-view-your-own).
