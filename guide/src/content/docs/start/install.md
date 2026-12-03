---
title: Install the hub
description: Install the LabMon hub on a Linux or macOS machine on your tailnet.
---

The hub is the machine that runs the dashboard. It must be on your tailnet and
have Python 3.9 or newer. Linux (systemd) and macOS are supported.

## 1. Run the installer

```sh
git clone https://github.com/FakeZhiyuanLi/LabMon.git ~/LabMon
cd ~/LabMon
deploy/install-hub.sh          # Linux (systemd user unit) or macOS (LaunchAgent)
```

On the first run, the installer writes `~/.config/labmon/config.json` from
`tailscale status`:

- this machine is the hub;
- your tailnet's domain is filled in;
- only your own Tailscale login may make changes.

Then it starts the hub and links the `labmon` command into
`~/.local/bin/labmon`.

If Tailscale is not up, the installer copies `config/labmon.example.json`
instead and stops, so that you can edit it. Either way the config looks like
this:

```json
{
  "tailnet_domain": "example-tailnet.ts.net",
  "hub_node": "hub",
  "bind": "tailscale",
  "port": 8187,
  "state_dir": "~/.local/state/labmon",
  "node_user": "labmon",
  "registry": "nodes.json"
}
```

Every key is explained in [Hub configuration](/reference/configuration/).

## 2. Start the hub (if the installer stopped)

If the installer stopped for you to edit the config, start the hub with the
command it printed:

```sh
systemctl --user enable --now labmon-hub        # Linux
loginctl enable-linger "$(id -un)"              # Linux: keep running after logout
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.labmon.hub.plist   # macOS
```

On macOS the hub runs while you are logged in and logs to
`~/Library/Logs/labmon-hub.log`. On Linux, read its log with
`journalctl --user -u labmon-hub`.

## 3. Open the dashboard

Open `http://<hub_node>.<tailnet_domain>:8187/` from any device on your
tailnet. With an empty registry the dashboard loads and shows no nodes. You
can use the project tracker at once.

:::tip[Check who can change things]
If the header says **Open to your whole tailnet**, the hub has no access
policy and anyone on your tailnet can edit projects and tasks. The installer
normally writes a policy that gives only your login the `write` role. See
[Remote MCP inside your tailnet](/agents/agent-guide/#remote-mcp-inside-your-tailnet)
for the roles, and the [security model](/reference/security/).
:::

## Without a service

For a quick try, or on a system without systemd or launchd, run the server in
the foreground:

```sh
python3 scripts/serve.py --config ~/.config/labmon/config.json
```

## Next

[Add your first node](/start/add-nodes/).
