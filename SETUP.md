# Set up LabMon (instructions for an agent)

The owner cloned this repository and asked you, their coding agent (Claude
Code, Codex, Gemini CLI, Cursor or another), to set up LabMon. Follow these
steps in order. Each step says what to run, what to check and when to stop.
The owner decides; you do the work and explain it.

LabMon has two parts:

- **The hub** runs the dashboard and collects readings. It runs on one Linux
  or macOS machine, best on the owner's [Tailscale](https://tailscale.com)
  tailnet. A hub without Tailscale is supported with limits (step 1).
  This repository becomes the hub: the service runs from this folder, so it
  must stay where it is.
- **Nodes** are the machines the hub watches: Linux or macOS machines on the
  tailnet (they run [Glances](https://github.com/nicolargo/glances)), or
  Linux or macOS machines without Tailscale that the hub reaches over SSH.

## Rules for the whole setup

1. **Never use `sudo` yourself, and never type a password.** When a step
   needs root (installing a package, starting Tailscale), give the owner the
   exact command and wait for them to say it is done.
2. **Install nothing on a machine the owner did not pick.** Ask before you
   touch each node.
3. **Secrets stay secret.** Notification targets (an ntfy topic URL, a
   webhook URL, a Telegram token) go only into `~/.config/labmon/config.json`
   (mode 0600), and an SMTP password only into its own file (mode 0600).
   Never print them, echo them back, put them in a command line
   that is shown, or commit them.
4. **Do not change Tailscale settings** (ACLs, tags, DNS, device names). If
   one must change, tell the owner what and why, and let them do it.
5. **Approval is the owner's.** Commands that register a node have a typed
   confirmation. Show the owner the summary, and use `--yes` only after they
   approve that node in the chat.
6. **Stop when something is incompatible.** Say exactly what blocks setup and
   the fix for each blocker. Do not work around a blocker in a way the owner
   did not ask for.
7. **Report only what you verified.** A started service is not a working
   dashboard: check it as step 9 says.

All `labmon` and `scripts/...` commands below run in this repository's folder
on the hub, unless a step says "on the node". Every command prints JSON or a
short report; read it.

## 1. Check this machine and the tailnet

Make sure the owner wants **this** machine to be the hub. A machine that is
always on is best (a small Linux box or a Raspberry Pi is enough). If they
want another machine, stop and tell them to clone the repository there and
run you there.

```sh
python3 scripts/labmon.py setup check --json
```

If `python3` is missing, the machine is incompatible until Python 3.9+ is
installed: tell the owner how (`sudo apt install python3`,
`sudo dnf install python3`, Homebrew, or the Xcode Command Line Tools on a
Mac) and stop.

Read `verdict`:

- `incompatible`: tell the owner each `blocker` check with its `fix`, and
  stop. Common blockers: Windows or another unsupported system (the hub
  needs Linux or macOS), Python older than 3.9, Tailscale installed but not
  running or not logged in. Offer to continue when they have fixed it.
- `compatible_with_warnings`: tell the owner each `warn` check with its
  `fix`, and ask whether to continue. If the `tailscale` check warns that
  Tailscale is not installed, recommend installing it (LabMon is built for
  it), and offer the alternative: a hub without Tailscale on `127.0.0.1`,
  opened through an SSH tunnel, with machines added over SSH, and remote MCP
  and agent hooks from other machines only through that tunnel (where every
  caller has write access). Let the owner choose; remember the
  choice for step 3.
- `compatible`: continue.

`devices` lists every device on the tailnet. `supported` says whether LabMon
can monitor it and `note` says how or why not. Phones, TVs, Windows and BSD
are not supported as nodes; they still appear on the dashboard's Tailnet page.
A device with `"appliance": true` (a KVM, router or camera by its name)
usually cannot run Python: ask before you try it. `monitored` is true for
devices this hub already watches.

If `checks` includes `existing`, LabMon is already installed here: this is an
update. Run `git pull`, then step 3, and skip the questions the owner already
answered.

## 2. Ask the owner

Ask the `questions` from step 1 in one message, with your recommendation for
each. You need answers to these before installing:

- **Which machines to monitor.** Offer the supported devices. Suggest the hub
  itself too, so its own vitals show.
- **Machines without Tailscale**, as `user@host`. Check each one before you
  promise anything:

  ```sh
  python3 scripts/labmon.py setup ssh-check user@host --json
  ```

  The owner must have connected to it once themselves, so its host key is in
  `~/.ssh/known_hosts`; LabMon never trusts a host key it has not seen. If
  the verdict is `incompatible`, tell the owner why (for example no Python
  3.9+, or not Linux or macOS). An older `python3` (3.6 on Rocky and RHEL 8)
  is enough when a `python3.9` to `python3.14` is installed next to it:
  ssh-check then names the one `ssh-add` will use.
- **Alerts:** ntfy, Discord, Slack, Gotify, Telegram, email, a webhook, or
  none for now (see [docs/notifications.md](docs/notifications.md)). For
  email, the owner writes the SMTP password into a file themselves
  (`password_file`); you never type it.
- **Other people:** who else may view or change the dashboard. By default
  only the owner's Tailscale login can change things.

If the hub is a Mac, also confirm that it stays logged in: on macOS the hub
runs only while the user is logged in.

## 3. Install the hub

```sh
deploy/install-hub.sh                     # on Tailscale
deploy/install-hub.sh --owner LOGIN       # on a tagged machine (step 1 asked for the owner's login)
deploy/install-hub.sh --no-tailscale      # only if the owner chose a hub without Tailscale
```

It is safe to run again; it never overwrites the config or the node list.
It does this:

- writes `~/.config/labmon/config.json` from `tailscale status`: this machine
  is the hub, the tailnet's domain is filled in, and only the owner's login
  may change things (with `--no-tailscale`: the hub on `127.0.0.1`, and
  changes allowed from the hub machine and SSH tunnels to it);
- installs a systemd user service (Linux) or a LaunchAgent (macOS), starts
  it and checks that it stayed up;
- prints the address to open (or the SSH tunnel to use);
- links the `labmon` command into `~/.local/bin`.

If it exits with an error, it changed nothing in the config, or the hub did
not stay up and it printed the log lines that say why. Tell the owner the
message and its fix. When it asks for `--owner`, ask the owner for their
Tailscale login (as `tailscale whois` shows it: an email, or a plain user
name with Headscale) and run it again with that.

On Linux, if step 1 reported `linger`, run
`loginctl enable-linger "$(id -un)"` so the hub keeps running after logout.
If it says `Access denied`, give the owner
`sudo loginctl enable-linger <user>` to run; do not run sudo yourself.

If `~/.local/bin` is not on `PATH`, use `python3 scripts/labmon.py` wherever
these steps say `labmon`.

## 4. Who may see and change it

If the owner named other people in step 2, add their Tailscale logins to
`access.users` in the config, with one of these roles:

- `read`: view only;
- `propose`: view, and propose layout changes and catalog cards;
- `write`: also edit projects, tasks and notes, and change Settings: turn
  alerts off, loosen alert rules and how often they repeat, change the poll
  interval and history retention (lowering it deletes history, after a
  confirmation), add extra health-check hosts (`check_hosts`) and change the
  quiet and archive thresholds. Tell the owner to give `write` only to people
  they would trust to turn alerts off.

`"*": "read"` gives everyone on the tailnet read access. Logins and `"*"`
need Tailscale: on a hub without Tailscale they never match, so leave
`access` as the installer wrote it (`"local": "write"`, the hub machine and
SSH tunnels to it). Restart the hub
after you change `access` (`systemctl --user restart labmon-hub`, or
`launchctl kickstart -k gui/$(id -u)/local.labmon.hub` on a Mac).

## 5. Add the nodes

Add one node at a time. Before each one, tell the owner what will be
installed on it.

### A machine on the tailnet (Linux or macOS)

The node id must be the machine's Tailscale name (`rack1` for
`rack1.<tailnet>`). The node needs Python 3.9+, an SSH server (Remote Login
on a Mac) and internet access to install Glances from PyPI. Python 3.10 or
newer is better: on 3.9 the collector can only use an older Glances with known
vulnerabilities, and `prepare_node.py` prints a `warning` that you must show
the owner.

The hub needs an SSH key pair: enrolling puts the public key on the node, so
the hub can read the node's answer. If `setup check` reported `ssh-key`, ask
the owner whether to protect the new key with a passphrase, then create it
with `ssh-keygen -t ed25519`.

1. Build a one-time bundle on the hub:

   ```sh
   python3 scripts/node_enroll.py bundle <id> --role "<what it does>"
   ```

2. Get it onto the node:
   - **The node is the hub itself:** unpack it here:
     `mkdir -p ~/labmon-onboarding && tar -xzf <archive from step 1> -C ~/labmon-onboarding`.
   - If this machine can already SSH to the node:
     `python3 scripts/node_enroll.py deliver <id>`. It prints the folder.
   - Otherwise give the owner the bundle path from step 1 and ask them to
     copy it to the node and unpack it.

3. Prepare the node. **On the node**, in the bundle folder:

   ```sh
   python3 prepare_node.py check
   ```

   If it reports problems (Tailscale not logged in, a name that does not
   match, no SSH server, a missing `python3-venv` package), tell the owner
   the fix and wait. When `check` is clean:

   ```sh
   python3 prepare_node.py all
   ```

   It installs the hub's enrollment key (the hub's own key, limited to
   reading the manifest; never the owner's login key), Glances in its own virtual
   environment (bound to the node's Tailscale address only), LabMon's
   readers, and a user service. If you can reach the node over SSH, you may
   run these for the owner with their approval
   (`ssh <node> 'cd <folder> && python3 prepare_node.py all'`); otherwise
   give them the commands.

4. Verify and approve on the hub. The hub reads the node's answer over SSH
   with strict host-key checking, so the node's host key must be in the
   hub's `~/.ssh/known_hosts`, under the node's tailnet name
   (`<id>.<tailnet_domain>`), even when the node is the hub itself. If it is
   not, ask the owner to connect once (`ssh <user>@<id>.<tailnet_domain>`),
   compare the fingerprint with the node's own
   (`ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` there) and accept it.
   Then:

   ```sh
   python3 scripts/node_enroll.py enroll <id> --check
   ```

   Show the owner the `summary`. If every check is `ok` and they approve,
   run `python3 scripts/node_enroll.py enroll <id> --yes`. If a check fails,
   tell them which one and why, and do not register the node.

On a Linux node, tell the owner to run `loginctl enable-linger "$(id -un)"`
there too, so the collector survives logout.

### A machine without Tailscale

After a `compatible` ssh-check, check the machine first. `--check` connects,
shows the summary and the host-key fingerprint, and changes nothing:

```sh
python3 scripts/node_enroll.py ssh-add <id> --target user@host --role "<what it does>" --check
```

Show the owner the `summary` and the host-key fingerprint (rule 5). If they
approve that machine, run it again with `--yes` instead of `--check`:

```sh
python3 scripts/node_enroll.py ssh-add <id> --target user@host --role "<what it does>" --yes
```

It copies read-only readers to the machine, suggests a service list, and adds
the hub's own monitoring key to `authorized_keys` with `restrict` and a
forced command (that key can only print readings). Show the owner the
`summary` from the output.

On a NAS appliance (Unraid, TrueNAS, Synology), read
`guide/src/content/docs/start/appliances.md` first: Unraid and TrueNAS need
`--agent-dir` with a folder that survives a reboot (`/boot/config/labmon` on
Unraid). If a node later shows `reader_missing`, run the same `ssh-add` again
(no `--role` needed): it reinstalls the readers and keeps the registry record.

### Limit the collectors to the hub (the owner's choice)

Run `labmon setup acl` and show the owner its output: Tailscale grants that
let only the hub reach each node's collector port, and only the people in the
access policy reach the dashboard. Do not edit the tailnet policy yourself
(rule 4). Each node added from a bundle already refuses requests without its
own password, so this is a second layer, not a requirement.

## 6. Choose the services each node shows

Each node starts with a suggested list of its services in
`~/.config/labmon-agent/services.json` on the node (systemd, launchd,
Homebrew, OpenRC, runit, SysV, Docker and pm2), and an `environments` block
for Incus, Podman, Proxmox VE or libvirt when the node has them. Show the
owner the list and remove what they do not care about. If they want to know
when a backup stops running, ask which timer or file shows it and add a
`timer` or `file` entry. Never add or remove services they did not
mention. `agent/README.md` describes the file. Changes show within one poll.

## 7. Alerts

If the owner wants alerts, ask them for the target and write it into the
config's `alerts.notify` without printing it:

```json
"alerts": {"notify": [{"type": "ntfy", "url": "https://ntfy.sh/<their-private-topic>"}]}
```

For ntfy, suggest a long random topic name, since anyone who knows it can
read the alerts. Restart the hub, then:

```sh
labmon alerts test
```

Ask the owner whether the test arrived. The default rules (node offline, full
disk, failed service, down health check, heat, expiring certificates and
Tailscale keys) can be changed later in **Settings** on the dashboard.

## 8. Connect the owner's agents (optional)

```sh
labmon mcp-config
```

prints the commands to connect Claude Code, Codex and others to this hub
over SSH or the tailnet. Offer to run the one for the agent the owner uses.

## 9. Check that it works

Wait about 30 seconds after the last change, then:

```sh
labmon status
labmon setup check
```

- `labmon status` must list every node you added as `online`. For one that is
  not, read its `error` and fix it (or tell the owner) before you report.
- Get the dashboard address from the config:

  ```sh
  python3 scripts/labmon_config.py where ~/.config/labmon/config.json
  ```

  It prints `Open http://.../` (for a hub without Tailscale,
  `http://localhost:<port>/` and the SSH tunnel to use). On the hub,
  `curl -s` that address with `healthz` added (for example
  `curl -s http://localhost:8187/healthz`): it must answer
  `{"ok": true, ...}`.
- The dashboard's **Settings** page lists LabMon's own self-checks.

## 10. Report to the owner

Tell the owner, briefly:

- the dashboard address that `labmon_config.py where` printed in step 9
  (for a hub without Tailscale, with the SSH tunnel command);
- the nodes added, and each one you skipped with the reason;
- whether alerts are on and the test arrived;
- anything still open that they must do (for example `enable-linger` on a
  node, or keeping a Mac logged in);
- where to read more: the README, `docs/operations.md`, and **Settings** on
  the dashboard.

## When something goes wrong

| Symptom | What to do |
| --- | --- |
| `setup check` says Tailscale is not connected | The owner runs `tailscale up` (or opens the app) and logs in. |
| `prepare_node.py check`: Tailscale name mismatch | Use the machine's Tailscale name as the node id, or have the owner rename the machine in Tailscale. |
| `prepare_node.py`: venv or pip fails | Debian and Ubuntu need `sudo apt install python3-venv` (the owner runs it). |
| `enroll --check`: the SSH host key is unknown | The owner connects once with `ssh <node>`, checks the fingerprint and accepts it. |
| `enroll --check`: collector unreachable | Glances is not running on the node: check its service there (`systemctl --user status labmon-agent`, or `launchctl print gui/$(id -u)/local.labmon.agent` on a Mac). |
| `enroll --check`: collector unreachable, but it runs on the node | A host firewall on the node may block the collector port (61208). NixOS and firewalld (Fedora, RHEL, Rocky) have one on by default, and ufw may be on. The owner allows the port on the Tailscale interface (it needs root); the guide's "Add nodes" page has the command for each firewall. |
| A node shows `offline` | Is the machine on and on the tailnet? Is its collector running? On Linux, is lingering on? |
| `ssh-check`: no python3 | Python 3.9+ must be installed there first, or the machine cannot be a node. |
| `ssh-check`: Python too old | The owner installs a `python3.9` to `python3.14` there (for example `sudo dnf install python3.12` on Rocky or RHEL 8). The old `python3` can stay: `ssh-add` finds the newer one by name. Run ssh-check again. |
| `bundle`: no SSH public key | Create a key pair on the hub with `ssh-keygen -t ed25519` (step 5). |
| `ssh-check`: "answered, but not with the probe's result" | The key used there is restricted to a fixed command (for example after enrolling that machine as a Tailscale node). Use another account or key. |
| Port 8187 is taken | Set another `port` in the config before starting the hub. |

To remove LabMon later, follow "Uninstall" in `docs/operations.md`.
