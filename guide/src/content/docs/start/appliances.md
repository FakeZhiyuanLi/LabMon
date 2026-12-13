---
title: NAS appliances
description: Unraid, TrueNAS, Synology and OpenMediaVault as LabMon nodes - which setup works on each, where the readers go, and the known limits.
---

NAS systems such as Unraid, TrueNAS and Synology DSM are Linux underneath,
but they are not ordinary installs. Some keep the system in memory, some
replace it at every update, and most have no systemd user session for the
Tailscale node setup. On most of them, add the NAS as an
[SSH node](/start/add-nodes/#add-an-ssh-node). It needs Python 3.9 or newer
on the NAS and SSH access with a key.

LabMon has not been tested on every release of these systems. After you add a
NAS, reboot it once and check that it still reports.

## Which setup to use

| System | Setup | Where the readers go |
|---|---|---|
| Unraid | SSH node | `--agent-dir /boot/config/labmon` |
| TrueNAS SCALE | SSH node | a dataset on a pool, for example `--agent-dir /mnt/tank/labmon` |
| TrueNAS CORE | not supported (FreeBSD) | - |
| Synology DSM 7 | SSH node | the home folder (the default) |
| OpenMediaVault | Tailscale node, as on Debian, or SSH node | the home folder (the default) |

To check a NAS before you change anything, run this on the hub. It reports
the system and the Python it found, and installs nothing:

```sh
python3 scripts/labmon.py setup ssh-check root@tower.lan
```

## If a NAS shows "reader missing"

The hub's key still logs in, but the readers (or `python3`) are gone, for
example after a reboot or a system update. If `python3` comes from a plugin
that installs it at boot, wait until it is back. Otherwise run `ssh-add`
again on the hub with the same id and `--target`. For a node that is already
registered, it reinstalls the readers and the key line and keeps the registry
record. It reads the readers' folder from the hub's key line on the NAS, so
you do not have to give `--agent-dir` again.

## The readers' folder must be private

The hub runs the readers in the `--agent-dir` folder as the SSH user (often
root) at every poll. So `ssh-add` refuses a folder that another user owns, or
that a user other than the SSH user can write, and the same for the folders
above it (unless they are like `/tmp`, with the sticky bit). If the path
goes through a symbolic link, `ssh-add` checks and uses the real folder, and
the key line names that folder. Shares such as Unraid's `/mnt/user` are
writable by other users: do not use them.

## Unraid

- Unraid runs from memory. Everything outside the USB flash drive (`/boot`)
  and the array and pools is lost at every reboot, `/root` included. Readers
  in the default `~/.local/share/labmon-agent` are gone after a reboot, so
  put them on the flash drive:

  ```sh
  python3 scripts/node_enroll.py ssh-add tower --target root@tower.lan \
    --role "Storage" --agent-dir /boot/config/labmon
  ```

- Unraid has no systemd, so the Tailscale node setup cannot run there, even
  with the Tailscale plugin.
- Unraid has no Python. Install it with a plugin; the plugin installs it
  again at every boot. Until it is back, the node shows **reader missing**.
- The hub's key line goes in root's `~/.ssh/authorized_keys`. Recent Unraid
  releases keep root's SSH keys on the flash drive. Check that the line is
  still there after a reboot; if it is not, the node shows as unreachable
  until you run `ssh-add` again.
- The flash drive uses FAT, which has no file permissions. The readers hold
  no secrets, but any process on the server can read them.
- User shares (`/mnt/user`) and ZFS pools show as disks.

## TrueNAS SCALE

- A TrueNAS update replaces the system, so keep the readers on a pool. Create
  a dataset (for example `tank/labmon`) that the hub's SSH user owns and that
  no other user can write, and add `--agent-dir /mnt/tank/labmon`.
- SCALE has Python 3, so you install nothing else.
- Root login over SSH is off by default. Use the admin user, or another user
  with a home folder on a pool, and turn on the SSH service.
- TrueNAS keeps each user's SSH keys in its own settings and writes them to
  `~/.ssh/authorized_keys`. After you edit that user in the web interface,
  check that the hub's line is still there, or run `ssh-add` again.
- Tailscale on SCALE runs as an app, not on the host, so the Tailscale node
  setup cannot use it. The hub reaches the NAS over SSH.
- To see Docker apps, the hub's SSH user must be able to run `docker ps`
  without `sudo`.

TrueNAS CORE is FreeBSD. SSH nodes must run Linux or macOS, so CORE cannot be
a node.

## Synology DSM

- Add the NAS as an SSH node. The Tailscale node setup needs a systemd user
  session and a Python that can make a virtual environment; `prepare_node.py
  check` names what is missing.
- Turn on **User home** (Control Panel, User & Group, Advanced), so the SSH
  user has a home folder on a volume. The readers stay there across reboots
  and updates.
- DSM's own `python3` may be older than 3.9. If `ssh-check` says so, install
  a newer Python package; `ssh-add` finds `python3.9` to `python3.14` by
  name.
- SSH refuses a key when the home folder can be written by others. If the
  hub's login fails, run `chmod 755 ~` and `chmod 700 ~/.ssh` on the NAS.
- To see containers, the hub's SSH user must be able to run `docker ps`
  without `sudo`.

## OpenMediaVault

OpenMediaVault is Debian with systemd, so both setups work as on Debian: the
[Tailscale node setup](/start/add-nodes/) or an SSH node.

- Only users in the `_ssh` group may log in over SSH. Add the user in the web
  interface first.
- To see containers, add the user to the `docker` group.
- Data disks under `/srv/dev-disk-by-uuid-*` and mergerfs pools show as
  disks.
