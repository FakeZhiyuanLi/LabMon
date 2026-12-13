---
title: Questions and answers
description: Short answers to common questions about LabMon - Windows, Docker, Raspberry Pi, cost, resource use, phones, the internet, and what happens when the hub stops.
---

## Before you install

### What does it cost?

Nothing. LabMon is free and open source under the MIT license. It needs no
account, no API key and no paid service. If you use an agent, its usage is
billed by the agent's own provider.

### Which machine should be the hub?

One that is always on and on your tailnet, with Linux or macOS and Python 3.9
or newer. A small Linux box or a Raspberry Pi is enough. A Mac works, but
there the hub runs only while you are logged in. Run
`python3 scripts/labmon.py setup check` in a LabMon clone to check a machine;
it changes nothing. See [Install the hub](/start/install/).

### Can I use it without Tailscale?

Yes, though Tailscale is the way LabMon is meant to run, and some features
need it. Install the hub with `deploy/install-hub.sh --no-tailscale`: it
listens on `127.0.0.1`, you open it through an SSH tunnel, and you add
machines over SSH. Without Tailscale, LabMon cannot tell people apart:
everyone who comes through the tunnel has write access, and agents on other
machines reach remote MCP and the Agents page's hooks only through a tunnel
(with write access, or the role of an access token they send).
See
[Without Tailscale](/start/install/#without-tailscale). Headscale works like
Tailscale.

### Does it work on Windows?

Windows cannot be the hub or a node. WSL works only while Windows is on and
WSL runs. The agent hooks run on Windows (experimental), so Claude Code and
Codex there show on the Agents page; see [Install the agent hooks](/agents/hooks/#windows). Windows machines still appear on the **Tailnet** page, and you can
watch their services with an HTTP or TCP [health check](/dashboard/layout/#health-checks)
after you add them to `check_hosts`. BSD, phones and TVs are the same.

### Can I run it in Docker?

LabMon ships no Docker image or compose file. The hub is one Python process
that uses only the standard library, so it runs without one: install it with
`deploy/install-hub.sh`, or run `scripts/serve.py` under your own supervisor.
It can watch Docker containers on any node; see
[Choose which services appear](/start/services/).

### Does it work on a Raspberry Pi?

Yes, as the hub and as a node. LabMon also alerts you when a Pi reports
under-voltage. A Tailscale node installs a pinned Glances from PyPI. On 64-bit
Raspberry Pi OS nothing is compiled. On 32-bit Raspberry Pi OS one package is
compiled, so install `gcc` and `python3-dev` first; on a Pi Zero W or Pi 1,
add the Pi as an [SSH node](/start/add-nodes/#add-an-ssh-node) instead: it
needs only Python. `prepare_node.py check` tells you which case you are in.
A hub on an SD card writes about 0.5 GB a day with 10 nodes; with more
nodes, an SSD or a USB drive lasts longer.

### How much does it use?

Little. On Linux the hub and the node collector are each limited to 256 MB of
memory by their service units. The hub reads at most 32 nodes at once, so its
memory does not grow when many nodes hang. The database takes about 2 MB per
node for the last 24 hours and about 4 MB per node after 90 days; the hub
writes about 37 to 55 MB a day per node at the default 15-second poll (less per node in larger labs). See
[Polling and disk use](/operations/running/#polling-and-disk-use) for a table
by node count. **Settings → Health** shows the database size and free disk.

### Does it need the internet or a cloud account?

No cloud account and no Tailscale API key. The dashboard loads nothing from
the internet. LabMon uses the internet only to:

- install Glances on a Tailscale node (from PyPI);
- send alerts through public services such as ntfy.sh or Telegram;
- update itself (`git pull`);
- serve chat apps, if you turn on the optional public endpoint.

`labmon demo` contacts nothing.

### Is it safe to put on the internet?

Do not. The dashboard binds only to the hub's Tailscale address, and Tailscale
is its main login (agents and scripts it cannot identify use access tokens). It refuses wildcard and public addresses, and it refuses
requests through a proxy or another name unless you list that address in
`public_origins` (meant for `tailscale serve` and proxies inside your
network). Reach it through your tailnet (or an SSH tunnel) instead. The
optional chat-app endpoint is the only part meant for the internet, and it can
only read and propose. See the [security model](/reference/security/).

## Using it

### Do I need an agent?

No. The dashboard has a layout editor, and the `labmon` command does
everything an agent can. See [Edit the layout](/dashboard/layout/).

### Can I use it on my phone?

Yes. Connect the Tailscale app, then open
`http://<hub>.<your-tailnet>.ts.net:8187/` in the phone's browser. Alerts can
also go to your phone through the ntfy app or Telegram; see
[Alerts and notifications](/operations/running/#alerts-and-notifications).

### Can other people use it?

Yes. Give each Tailscale login a role: `read`, `propose` or `write`. See
[Give other people access](/reference/security/#give-other-people-access).

### How do I stop an alert that keeps firing?

Mute it for a while: on the node's page choose **Mute alerts**, or run
`labmon alerts mute --node nas --hours 4` on the hub. For a laptop that
sleeps at night, set `"offline_alert": false` on its registry record. To stop
an alert for good, change or turn off the rule, or remove the service, check
or node it is about. When many alerts happen at once (a switch fails), they
arrive as one message that lists them. See
[Quiet a noisy alert](/operations/running/#quiet-a-noisy-alert) and
[A node that sleeps](/operations/running/#a-node-that-sleeps).

### How long is my data kept?

Readings at every poll for 24 hours, and hourly averages for 90 days by
default. Projects, tasks and layouts are kept until you delete them. See
[How long data is kept](/reference/configuration/#how-long-data-is-kept).

## When things go wrong

### What happens if the hub stops?

Its service restarts it after a failure. While it is down, nothing is
collected, so charts have a gap, and no alerts are sent. Your nodes are not
affected. Alert state is kept on disk, so a restart neither forgets nor
repeats alerts. Nothing watches the hub itself: to be told when it stops,
point another monitor on your tailnet at
`http://<hub>.<your-tailnet>.ts.net:8187/healthz`.

### How do I move the hub to another machine?

Take a backup on the old hub, install LabMon on the new one, and restore the
backup there. Copy the hub's SSH key too, if you have SSH nodes. See
[Back up and restore](/operations/running/#back-up-and-restore).

### Something else is wrong

See [When something is wrong](/operations/running/#when-something-is-wrong).
