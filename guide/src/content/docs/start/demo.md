---
title: Try the demo
description: Run LabMon with five made-up machines on your own computer. No tailnet, config or nodes needed.
---

`labmon demo` starts a hub with five made-up machines on `127.0.0.1:8190`. It
needs no tailnet, config or nodes, contacts nothing, and deletes its data when
you stop it. You need `git` and Python 3.9 or newer.

```sh
git clone https://github.com/FakeZhiyuanLi/LabMon.git ~/LabMon
python3 ~/LabMon/scripts/labmon.py demo
```

Then open <http://127.0.0.1:8190/> in a browser. Stop the demo with
<kbd>Ctrl</kbd>+<kbd>C</kbd>.

## Things to try

- Press <kbd>?</kbd> to see the keyboard shortcuts, and <kbd>g</kbd> then
  <kbd>n</kbd> to open the Nodes page.
- Press <kbd>⌘K</kbd> (or <kbd>Ctrl</kbd>+<kbd>K</kbd>) and search for a node,
  service or project.
- Hover over a chart to read its value at that time.
- Open **Customize** (<kbd>,</kbd>) to switch the theme, units and density.
- Open **Customize → Edit layout…** to see the layout editor. In the demo
  nothing you change is kept.

The demo is the same dashboard as a real hub, but without the MCP tools for
agents. See [Find your way around](/dashboard/tour/) for a tour of the pages.

## Next

[Install the hub](/start/install/) on a machine on your tailnet.
