---
title: Add nodes
description: Enroll a Tailscale machine with a verified three-step handshake, or add any Linux machine over SSH.
---

There are two kinds of node:

- A **Tailscale node** runs Glances, bound to its Tailscale address. This is
  the usual choice for machines on your tailnet, including macOS.
- An **SSH node** is any Linux machine with Python 3.9+ that the hub can SSH
  to (a VPS, a NAS, a Raspberry Pi on your LAN). It needs no Glances, no open
  port and no Tailscale.

Both get the same cards, charts, alerts, services, containers and history.
SSH nodes are marked "SSH".

## Add a Tailscale node

Enrollment is a three-step handshake. You approve each node on the hub, and no
secret ever leaves the hub.

### 1. Build a bundle on the hub

```sh
python3 scripts/node_enroll.py bundle nas --role "Storage and backups"
python3 scripts/node_enroll.py deliver nas      # optional: copies it over existing SSH
```

The bundle holds no secrets, expires after 24 hours by default and carries a
one-time nonce. `bundle` prints its SHA-256. If you copy it by hand, compare
the checksum on the node.

### 2. Prepare the node

On the **node**, unpack the bundle (if you did not use `deliver`) and run:

```sh
python3 prepare_node.py check
python3 prepare_node.py all
```

This installs your public SSH key, a pinned Glances in a venv, the service
reader, and a systemd user unit (Linux) or a LaunchAgent (macOS). Glances is
bound to the node's Tailscale IP. The script then writes an evidence manifest.
The bundle's
[README](https://github.com/FakeZhiyuanLi/LabMon/blob/main/agent/README.md)
explains each step.

### 3. Verify and approve on the hub

```sh
python3 scripts/node_enroll.py enroll nas
```

`enroll` pulls the manifest over SSH with strict host-key checking. It then
checks each claim against what the hub observes itself:

- the nonce;
- the Tailscale nodekey and IPv4 address;
- the SSH host key;
- the checksum of the service reader;
- whether the collector can be reached.

It writes the registry only after you type the node id to confirm. The running
hub notices the change and starts collecting from the new node within one poll
(15 seconds by default). You do not need to restart it.

After approval you can run `python3 prepare_node.py remove-key` on the node if
you want the hub's enrollment key gone.

## Add a machine without Tailscale, over SSH

First connect from the hub once yourself and check the host key fingerprint,
so it is in your `~/.ssh/known_hosts`. LabMon never trusts a host key on first
sight. Then, on the **hub**:

```sh
python3 scripts/node_enroll.py ssh-add nas --target admin@nas.lan --role "Storage and backups"
```

It uses your own SSH access once to:

- copy three read-only readers to `~/.local/share/labmon-agent` on the node;
- suggest a service list in `~/.config/labmon-agent/services.json`, with an
  `environments` block when Incus, Podman or Docker is there, so the node's
  containers and VMs show up too;
- add the hub's own monitoring key (`~/.config/labmon/ssh/labmon_ed25519`,
  created on first use) to the node's `authorized_keys` with `restrict` and a
  forced command, so that key can only print readings: no shell, no
  forwarding, no other command.

It then reads the node once through that key, shows the result and the host
key fingerprint, and adds the node to the registry after you type its id.

:::caution[Pinned host keys]
The hub pins the host key. If the node ever presents a different one, the hub
stops reading it, marks it **SSH host key changed** and alerts at once. See
[When something is wrong](/operations/running/#when-something-is-wrong) for
what to do.
:::

To take the hub's key and readers off an SSH node again (an edited
`services.json` is kept):

```sh
python3 scripts/node_enroll.py ssh-remove --target admin@nas.lan
python3 scripts/node_registry.py retire nas --apply
```

## Manage the registry

```sh
python3 scripts/node_registry.py validate
python3 scripts/node_registry.py check-tailscale     # registry vs. live tailnet
python3 scripts/node_registry.py retire nas --apply  # stop monitoring, keep the record
```

The hub collects **only** the nodes in the registry, at the address recorded
at enrollment. A device that is visible on your tailnet is never added
automatically.

## Next

[Choose which services appear](/start/services/) for each node.
