# Changelog

## 0.4.0 (2026-12-03)

The first version prepared for others to install.

- **Set up with an agent.** `SETUP.md` is a step-by-step procedure for coding
  agents; `labmon setup check` reports whether a machine can be the hub,
  which tailnet devices can be monitored and what to ask the owner;
  `labmon setup ssh-check USER@HOST` checks a machine without Tailscale.
  `node_enroll.py enroll --check` verifies a node without registering it.
- **More systems.** launchd and Homebrew services and Apple Silicon CPU
  temperature on macOS; Macs as SSH nodes; OpenRC, runit and SysV services;
  the real data volume on Macs and NAS systems; Raspberry Pi throttling and
  under-voltage.
- **What uses each node:** a sortable process view (program names only).
- **Service history:** uptime, an hourly strip and state changes for every
  service, container and VM.
- **Settings page:** LabMon's own health, safe config changes from the
  browser with backups, and setup details.
- **Last activity and sunsetting:** quiet and sunset tags, sunset
  candidates, archived projects.
- **Dashboard:** an operations-console design, a top bar with search, an icon
  rail, view settings, keyboard shortcuts, sortable node table, a layout
  editor, and a service catalog that agents publish to.
- Earlier: alerts (ntfy, webhooks, Telegram), health checks, SSH nodes,
  temperatures and throttling, logins, MCP over stdio and HTTP, versioned
  layouts with proposals.
