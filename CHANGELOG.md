# Changelog

## Unreleased

**Upgrading from 0.4.1.** Steps to take, in this order. Each is explained in
the entries below and in "Upgrade" in `docs/operations.md`.

1. **The hub.** Back up (`labmon backup`), then `git pull` in `~/LabMon` and
   restart the hub (`systemctl --user restart labmon-hub`, or on macOS
   `launchctl kickstart -k gui/$(id -u)/local.labmon.hub`). The database
   upgrades itself.
2. **Every Tailscale (Glances) node** needs an update bundle to get the new
   readers (storage health, GPUs, crash-looping services, data disks and ZFS
   pools), the `[amp_storage]` section of `glances.conf` and the new service
   unit. On the hub:

   ```sh
   python3 scripts/node_enroll.py update-bundle <id>
   python3 scripts/node_enroll.py deliver <id>
   ```

   Then on the node, in the folder `deliver` printed:
   `python3 prepare_node.py update`. The new unit no longer runs Glances in a
   systemd sandbox (`PrivateTmp`, `ProtectSystem`, `ProtectHome`): in a user
   unit that sandbox showed other users' processes as `nobody` and stopped
   rootless Podman. `NoNewPrivileges` and the CPU, memory and task limits
   stay, but Glances can now write wherever the node's user can. The unit also
   checks that the collector's Python environment still runs, and `update`
   rebuilds it when a distribution upgrade broke it.
3. **Every SSH node:** run `ssh-add` again with the same id and `--target`
   (and `--port`, if you used it), for example
   `python3 scripts/node_enroll.py ssh-add nas --target admin@nas.lan`. For a
   registered node this reinstalls the readers (now with `read_storage.py`)
   and keeps the registry record; `--role` is not needed.
4. **New alert rules are on by default:** `gpu_temperature_c` (90 °C),
   `pool_degraded` and `smart_failed`. They start to fire once a node's
   readers are updated. A ZFS pool that is ONLINE but that `zpool status -x`
   lists with read, write, checksum or data errors counts as degraded until
   you deal with the errors and run `zpool clear <pool>`. Turn a rule off in
   Settings or under `alerts.rules` in the config.
5. **Alerts clear a little below their limit now:** disk 2 points, memory 3
   points, temperature 3 °C. A disk alert at 90% clears once the disk is
   below 88%, not as soon as it drops below 90%.
6. **Hubs without an access policy:** alert mutes, like Settings, can be
   changed only from the hub machine; other viewers do not see the buttons.
7. **Hubs with an access policy:** an `Authorization: Bearer lmt_...` header
   is now a LabMon access token, and a wrong or revoked one gets `401` with no
   fallback to the caller's Tailscale login. Other bearer values (a proxy's own
   OAuth or OIDC token) are still ignored. A proxy or `tailscale serve` on the
   hub that forwards to the hub's Tailscale address is refused (LabMon would
   otherwise see every caller as the hub's owner); bind the hub to `127.0.0.1`
   and set `access.tailscale_serve` instead. `labmon setup check` warns about
   such setups.
8. **`labmon mcp-config`:** the `over_tailnet` key of its output is now
   `over_http`, with a `with_token` block. Update scripts that read it.
9. **The node registry** now uses `tags` and `offline_alert` itself and checks
   them strictly. A registry that already used either name for something else
   (for example `"tags": "gpu"` or upper-case tags) is refused at start and on
   reload, with an error that names the key; fix or rename those values.
10. **Agent hooks:** run `python3 scripts/labmon.py hooks install --claude`
    (and/or `--codex`) `--url http://<hub>:8187/mcp` again on each agent
    machine to copy the current hook scripts and add any hooks you are
    missing. Hooks on Windows are experimental.
11. **Fewer disk writes, one trade-off:** uptime counts are kept in memory
    and written every 10 minutes and when the hub stops normally (`systemctl`,
    `launchctl`, Ctrl-C). A crash or `kill -9` loses up to 10 minutes of them.

More from testing LabMon in setups unlike its author's: what NAS, laptop,
multi-user and large labs asked for.

Alerts and notifications:

- **Mute alerts for a while** (maintenance, a move, a node you are fixing).
  On a node's page choose **Mute alerts** for 1 hour, 8 hours, 1 day or 7
  days, or on the hub run `labmon alerts mute --node nas --hours 4 --note
  "disk swap"` or `--match "node:*:service:backup*"`; `labmon alerts mutes`
  lists them and `labmon alerts unmute ID` ends one (`silence` works as a
  name too). Muted alerts still fire and show, marked Muted; only their
  messages are held back. One that still holds when the mute ends is sent
  then. At most 100 mutes, each up to 720 hours; the activity feed says who
  muted what.
- **Laptops and machines that sleep.** Set `"offline_alert": false` on a node
  in the registry (or a number of minutes, to be told only after that long).
  Such a node shows grey as **Asleep, last seen ...** instead of as a problem,
  and `labmon status` and the `nodes_status` tool say `asleep` too.
- **Alerts say what changed when they clear**, for example "Disk on nas is
  back below 90%", and a reading that hovers at a limit fires once instead of
  every few minutes. The alert list keeps what was wrong for a resolved alert,
  with the resolve text beside it.
- **Choose what each target gets:** `min_severity`, `kinds` (`node`,
  `check`, `tls`, `tailnet`, `agent`), `agent_detail`, and **quiet hours**
  (`"quiet_hours": {"from": "22:00", "to": "07:00"}` under `alerts` or per
  target). During quiet hours messages are held, not dropped, and go out
  together when they end; an alert that fired and cleared meanwhile is not
  sent, and neither is a "waiting for you" message about an agent you already
  answered. Held messages are kept in memory only.
- **More places to send alerts:** webhooks with `"format"` `discord`,
  `slack`, `gotify` or `apprise`, and an **email** target (SMTP with
  STARTTLS, TLS or neither; the password from a file or an environment
  variable). A new guide page, "Notification targets", shows bridges through
  ntfy, Home Assistant and Apprise.
- **A storm is one line** in the activity feed, not one line per alert.
- Messages for an alert that was muted, or that cleared while muted, are not
  sent later from the quiet-hours hold or the retry queue; a firing message
  dropped this way is sent when the mute ends if the alert still holds. A
  retry that falls due during quiet hours waits for them to end, and a
  resolve held meanwhile still cancels it.

Nodes:

- **GPUs:** NVIDIA (`nvidia-smi`), AMD and Apple GPUs show how busy they are,
  their memory and temperature, with history, a tile and a chart panel. A GPU
  that is powered down is not woken to read it.
- **Storage health:** ZFS pools, Linux RAID arrays (`/proc/mdstat`), drive
  temperatures and, if you turn it on in the node's `services.json`
  (`"storage": {"smart": true}`), SMART health. `smartctl` never wakes a
  sleeping drive, and a `zpool` or `smartctl` stuck on a failing pool or
  drive is not started again on every refresh. On an SSH node, a `zfs list`
  stuck on a suspended pool no longer holds up the whole read. A storage
  panel on the node page; at most 32 pools and 32 drives per node.
- **ZFS ARC** that the system can free counts as available memory, as Glances
  does, so a ZFS box no longer looks full.
- **Logins on distributions without utmp** (Arch, openSUSE Tumbleweed) come
  from `loginctl` and `wtmpdb`.
- **Containers:** `{"type": "docker", "container": "*"}` watches every
  container, new and stopped ones included, and `"compose_project"` one
  Compose project; setup now suggests `"*"`. A container stopped with
  `docker stop` is stopped, not failed; one killed for memory, or whose
  restart policy gave up, is failed with the reason. A running container
  whose health check fails is `running (unhealthy)`.
- **Proxmox VE and libvirt guests** (`"proxmox"` and `"libvirt"` in the
  `environments` sources). Not yet checked on a real Proxmox or libvirt host.
- **Backups and scheduled jobs:** `"timer"` entries check a systemd timer's
  last run and result, and `"file"` entries the age of a file, against
  `max_hours`.
- **NAS appliances** (Unraid, TrueNAS, Synology, OpenMediaVault):
  `ssh-add --agent-dir DIR` keeps the readers in a folder that survives a
  reboot, and refuses one other users can write. A node whose reader is gone
  shows `reader_missing` with what to do. A new guide page covers each
  appliance.

Polling and scale:

- **Each node is read on its own schedule**, by at most 32 readers at once,
  and health checks run on their own timer, so a slow or dead node delays
  only itself. Settings > Health names the slowest node.
- A collector that takes the connection but answers nothing is a timeout. One
  that is only slow on its full reading (a busy Glances) is read plugin by
  plugin instead and stays online.
- **Fewer disk writes:** a node's stored snapshot is rewritten when it
  changes or once a minute, and uptime counts every 10 minutes. The sizing
  table in "Polling and disk use" shows disk use by node count.
- **Self-signed health checks:** an `https://` or `tls://` check may set
  `"verify": false` or pin `"fingerprint": "sha256:..."`, and still reports
  when the certificate expires.

Access:

- **Access tokens** for agents and scripts that Tailscale cannot identify
  (a hub without Tailscale, a tagged server): `labmon token add NAME --role
  read|propose|write` prints one once; `labmon token list` and `revoke NAME`
  manage them. The hub keeps only hashes (`access-tokens.json`), and accepts
  no token from a file that other users can change.
- **Tagged devices** get a role with a `"tag:<name>"` entry in
  `access.users`.
- **`public_origins`** (up to 10 addresses) lets you open the hub through a
  reverse proxy, `tailscale serve` or a path prefix such as
  `https://example.com/labmon`.
- **Behind `tailscale serve`:** with `"bind": "127.0.0.1"` and
  `"access": {"tailscale_serve": true, ...}` the hub reads the login that
  serve passes on. Every other proxy on the hub must then remove the
  `Tailscale-User-*` headers; `labmon setup check` warns when another address
  is listed.

Agents:

- **`labmon hooks install --claude --codex --url http://<hub>:8187/mcp`**
  adds LabMon's agent hooks to Claude Code and Codex, keeping your other hooks
  and a backup of the file. On an agent machine run it from a LabMon checkout
  as `python3 scripts/labmon.py hooks install ...`. `--token-file FILE` makes
  the hooks send an access token; a token is never moved to another hub's
  address. `--dry-run` shows the change without any token in it.
- **Hooks catch up after an outage:** a report the hub did not get (no
  network, hub restarting) is sent again for up to an hour, and the hub
  ignores reports that arrive late or twice.
- **Windows:** the hooks start their background work without `fork`. This is
  experimental and not yet tested on Windows.
- **`nodes_status` counts running containers the way the dashboard does:**
  an Incus guest reported as `Running` counted as stopped, and a stale entry
  counted as running.

Dashboard:

- **Node tags and filters.** Give nodes `"tags"` in the registry (up to 16
  per node). The Nodes page has a filter bar (text, status, tag or role), the
  Services page a tag and role choice, and the `node-grid` widget takes
  `tags` and `role` options. Nodes with problems come first.
- **Charts place readings by time** and break the line where readings are
  missing, so a laptop that slept shows a gap instead of a straight line.
- **Phone layout:** the top bar fits a phone screen, the page bar
  shows that it scrolls, and the process table drops columns that do not fit.

Fixes from testing LabMon in setups unlike its author's: a Mac hub, no
Tailscale, Headscale, tagged machines, a NAS with Docker, a dozen Linux
distributions, Raspberry Pis and labs of up to 200 nodes.

- **A Mac hub starts.** Started by launchd, the hub could not run the
  `tailscale` command (the app's binary needs `TERM`, and launchd's PATH lacks
  `/usr/local/bin` and `/opt/homebrew/bin`), so it restarted every 15 seconds
  while the installer said "Started". The hub now finds Tailscale there, and
  the installer checks that the hub stayed up and prints its log if not.
- **Never started open by accident.** On a tagged machine, or when the
  owner's login cannot be read, the installer now stops and asks for
  `--owner LOGIN` instead of starting a hub that anyone on the tailnet can
  change. Headscale logins without a domain (`alice`) are accepted. Without an
  access policy, settings can be changed only on the hub itself. Public bind
  addresses are refused.
- **A hub without Tailscale is supported** (Tailscale stays the recommended
  way): `deploy/install-hub.sh --no-tailscale` serves the dashboard on
  `127.0.0.1` for an SSH tunnel. `labmon setup check` now warns instead of
  blocking when Tailscale is missing, and the installer no longer copies an
  example config that then failed at every start. `tailnet_domain` is optional
  when `bind` is an address.
- **Enrollment never touches your own SSH key.** Bundles now carry a
  dedicated hub key (`ssh/labmon_enroll_ed25519`) for reading the manifest.
  Before, `prepare_node.py all` restricted the operator's own key, which locked
  them out where their keys live outside `~/.ssh/authorized_keys` (NixOS, LDAP).
- **Node setup says what is wrong before installing:** no systemd user
  session (Alpine and other OpenRC systems: use an SSH node), no
  `python3-venv`, no curses (openSUSE), a 32-bit Pi without a compiler, and
  Python older than 3.9 (it re-runs itself with a newer `python3.x` when
  there is one). It waits for the collector to answer and fails if it never
  does, instead of reporting success.
- **Containers:** one in a restart loop is now failed, not running, so it
  alerts; a user without Docker access no longer gets a "missing" alert for
  every container.
- **Alerts:** many at once go out as one digest instead of one message each,
  and a full queue no longer drops them; an alert that cleared before its
  message was sent is not sent. After the hub slept or restarted, holds start
  again, so no false alert fires on wake.
- **Shorter history needs confirmation**, since it deletes data for good.
- **About 4 times fewer disk writes** (and half the CPU per poll): the hub
  keeps SQLite's log open and uses `synchronous=NORMAL`. A 5-node hub wrote
  3.7 GB a day before and 0.8 GB now, which matters on an SD card.

The rest of the problems that testing marked for fixing before release.

- **Every disk is watched, not just one.** Data disks, ZFS pools, mergerfs
  and Unraid shares now show on the node and alert on their own, so a pool at
  97% no longer hides behind "Disk 8%". Read-only volumes, disk images and
  macOS system volumes are left out, and an Incus or LXD storage pool is kept.
  On SSH nodes, ZFS use comes from `zfs list`, which counts snapshots. The main
  disk keeps its alert, so an alert that is firing does not resolve and fire
  again on upgrade. Tailscale (Glances) nodes already send every data disk,
  so those show, and can alert, as soon as the hub is upgraded; ZFS pools and
  mergerfs and Unraid shares show after an update bundle
  (`node_enroll.py update-bundle <id>`, then `prepare_node.py update` on the
  node). SSH nodes send only `/` and one data volume until their readers are
  replaced: run `ssh-add` again with the same id and `--target`.
  See "Upgrade the readers and Glances on a node" in `docs/operations.md`.
- **A crash-looping systemd service is failed, not running**, with the number
  of restarts, the same as containers already were. The node's service reader
  (`read_services.py`) decides this, so a node shows it only after its readers
  are updated: an update bundle for a Tailscale node; for an SSH node,
  `ssh-add` again with the same id and `--target`. See "Upgrade the readers and Glances on a
  node" in `docs/operations.md`.
- **A message that could not be sent is tried again**, for each target: after
  the first try fails, up to 4 more tries, waiting 30 seconds, 1.5, 3 and 5
  minutes after each failed try (10 minutes in all), then it is given up. A
  target that answers with HTTP 4xx (such as a wrong token or chat ID) is not
  tried again, except 408 and 429, which are; no answer, 5xx and other
  statuses are. Every failure is logged, with the HTTP status when there was
  one. When an alert resolves before its message got through, the resolve
  message says so. Health shows messages still waiting.
- **No health check is ignored without saying so.** A layout may have up to
  100 different check URLs, and one with more is refused with an error that
  says how many to remove (before, checks past the 50th were never run and
  showed "Waiting for the first check" forever). The catalog allows 30
  distinct health URLs (`too_many_checks`); cards that share a URL count once. A check the hub cannot run shows as "Not checked".
- **`ssh-add --check`** shows what would be installed and registered, with
  the host-key fingerprint, and changes nothing, so you (or your agent) can
  confirm first.
- **`ssh-add` on an old Python** (such as Python 3.6 on RHEL or Rocky 8)
  hands over to a newer `python3.x` when one is installed, or says which
  version it found and how to install a newer one. `labmon setup ssh-check`
  looks for the same `python3.x`, so it no longer calls such a machine
  incompatible. It suggests checking SSH
  keys only when SSH itself failed.
- **Host firewalls.** `prepare_node.py` warns when firewalld, ufw or the NixOS
  firewall would block the collector port, with the command that opens only
  that port on the Tailscale interface, and a failed reachability check
  mentions firewalls. For firewalld it reads the zone that holds
  `tailscale0`, so a zone that already lets the port in (such as Fedora
  Workstation's) gets no warning.
- **MagicDNS off is detected.** `labmon setup check` warns that tailnet names,
  including the dashboard and hook URLs, will not resolve.
- **Without Tailscale, a config that locks everyone out is reported** at
  startup and by `setup check`: a LAN address with an access policy, and
  `"*"` or logins, which only Tailscale can identify. A refused visitor is
  told why and where to read more. Who may connect is unchanged.
- **The activity feed names who created or deleted a task**, as it already
  did for other changes.
- **Docs:** the guide's introduction and the website no longer say Tailscale
  is required, and "Without Tailscale" explains LAN binds and what to change
  when you move to Tailscale later. The `write` role is described as it is:
  it can also change Settings, including turning alerts off. The agent-led
  setup checks an SSH node before adding it and uses the hub's real URLs.

Security fixes found in a review before the first release.

- **A Glances without known vulnerabilities.** New bundles install Glances
  4.5.9 on Python 3.10 and newer. Glances 4.4.1, which LabMon installed
  before, has 24 published CVEs; several are in the REST API that each node
  serves. Python 3.9 can still only run 4.4.1, so `prepare_node.py` builds the
  collector's venv with a newer Python when the node has one, and prints a
  warning when it does not. Running `prepare_node.py install` again now
  upgrades an existing collector and restarts it.
- Every collector package is pinned by version **and hash**
  (`agent/glances-requirements.txt`); pip refuses a file that does not match.
  `scripts/check_pins.py` checks the pins against PyPI's advisories.
- The collector answers only requests addressed to the node's own tailnet
  address or name (Glances' Host check), and no longer asks PyPI whether a
  newer Glances exists.
- **`remove-key` can no longer lock you out.** The enrollment bundle carries
  your own public SSH key. `prepare_node.py remove-key` used to delete every
  line with that key, including the one you log in to the node with;
  `restrict-key` rewrote it. Both now touch only the line that enrollment
  added, unless you pass `--login-key`.
- To bring a node that is already enrolled up to date, see "Upgrade Glances
  on a node" in `docs/operations.md`.

Dashboard:

- **A larger chart behind every resource.** Select CPU, memory, disk,
  network, temperature, throttling or CPU clock on a node's page for a side
  panel with its own range (1 hour to 90 days), axes, the average, peak and
  low with their times, related charts, the busiest programs, and for disks
  the pace and an estimate of when the disk is full. The address
  (`#nodes/<node>/<resource>`) opens the same panel.
- **More things open what they are about.** Metric cells in the node table,
  warnings and Needs-attention items, alerts, chart widgets, the trends and
  named nodes in a total's breakdown, and monitored devices on the Tailnet
  page now open the matching chart, service history, task or node.
- **Agents page.** A new built-in page (second in the default navigation)
  shows every coding agent session that reports to the hub, grouped as
  Working (and Quiet: no news for 20 minutes), Needs you, Finished, Idle and
  Recently ended, with the machine, project, folder and one line of detail.
  `#agents/wall` is a large view for a monitor; the tab title counts the agents
  waiting for you, and they also appear in Home's Needs attention. The state
  comes from `integrations/hooks/labmon_agent_state.py`, a hook for Claude
  Code and Codex that sends only state changes and one short line, never the
  conversation. New tools `agents_status` (read) and `agent_report` (write, for
  the hook), `labmon agents`, `GET /api/agents` and `POST /api/agents/seen`.
  Alert rules `agent_waiting_minutes` (default 3) and `agent_finished` (off)
  notify your targets without filling the activity feed.
  The page fetches only the agents every 5 seconds while it is open (2 to 30,
  set on the page or under Customize, per browser; Paused refresh pauses it).
  Each card shows a running clock for the current turn, the branch and number
  of changed files, an activity strip for the last hour, and the model, turns,
  tool calls and context size (with a meter where the window is known), in the
  dashboard's console style; the top row is stat tiles like Home's. The hook
  sends those numbers, read from the end of the agent's transcript, and a tool
  count at most every 15 seconds while it works.
  Each hook call costs the agent about 35 ms (it was 70 to 140 ms): only light
  modules load up front, and Git, the transcript and the report run in the
  background process.
- **Nodes after day one.**
  - `node_enroll.py update-bundle <id>` builds a bundle that brings a
    registered node's collector up to date, and `prepare_node.py update` on
    the node reinstalls the readers and Glances and rewrites `glances.conf`
    and the service unit (where the Host check and the no-update-check
    setting live), without touching SSH keys or the service list. It keeps the
    collector's password; `--rekey` gives a new one, for `password_refused` or
    nodes added before 0.4.1. This replaces the manual `scp` and `pip` steps,
    which left out the settings.
  - `prepare_node.py remove-key` and `restrict-key` work with a bundle of any
    age, so the uninstall steps work months later.
  - `node_registry.py remove <id>` deletes a retired node's record (dry run
    by default, with a backup and a receipt), so the same id can be added
    again; `bundle` now says which command to use for a registered or retired
    node.
- **Fixes from a full review (2026-12-04).**
  - Process names never carry arguments: a program that rewrites its title
    (sshd, nginx, setproctitle, Chromium) showed its command line. The reader
    keeps only the program, and the hub drops arguments again for older readers.
  - A missed poll no longer resolves a node's alerts and fires them again:
    while a node is not reporting, or its service list is stale, its alerts
    keep their state.
  - Docker that cannot be reached shows containers as unavailable, not
    missing (no more failed-service alerts for each one), and an Incus, Podman
    or Docker that fails keeps its last-known containers and VMs, marked
    stale, instead of dropping them.
  - Shared context: the latest handoff and notes no longer drop out after a
    busy session (project_context and project pages fetch them apart); `/`, `~`
    and top-level folders are refused as workspaces, a folder containing your
    home never matches, and a folder above the repository ranks below its
    remote (`repo_root`); self-hosted remotes on short names, IPs and ports
    match; credentials are stripped from remotes; the session hook puts its
    instructions first and quotes every line written by people or agents.
- **Shared context between agent sessions.** Projects list their
  workspaces (folders and Git repositories, optionally for one machine:
  `ms1:~/code/app`), set in the editor under "Where the work happens". The new
  read-only `project_context` tool (CLI: `labmon project context`) finds the
  project for a folder or Git remote, or by name, and returns its fields, open
  tasks, the latest handoff, recent notes, its services' state and its catalog
  cards, with a note that this is information, not permission. `note_add`
  takes `kind: "handoff"` (CLI: `--handoff`) for end-of-session summaries,
  which lead the project's page and panel and show as Handoff in Activity.
  Notes now record who wrote them. `integrations/hooks/labmon_context.py` is a
  session-start hook for Claude Code and Codex that adds the context before
  the first prompt; the skill and `integrations/instructions.md` tell agents
  to leave a handoff.
- **Projects open in a side panel.** Select a project card (or its name) on
  the Projects page or a node's page for its status, links, next step,
  description, dependent services, open tasks and recent notes, with Edit and
  a link to the full page. A dependent service opens its history, with a way
  back to the project. A modified click on the name still opens the page.
- **Resolved alerts are green.** On Activity and the activity widget, an alert
  that cleared is tagged Resolved in green instead of a red Alert.
- **Layout fixes.** A node page with nothing for the side column gives its
  services the full width, and the side-by-side panels stack when the page is
  narrow instead of squeezing logins to a letter per line. Service lists keep
  room for the name next to a long status. In the history panel the status dot
  sits centred in its badge, the "for …" text uses the regular font, every
  uptime has the same caption, and the details line up. Activity tags fit their
  text instead of filling the row, and section headings wrap on small screens.

## 0.4.1 (2026-12-03)

- **Collector passwords.** Each node added from a bundle gets its own random
  password for its Glances collector. The hub keeps it in
  `~/.config/labmon/collector-passwords.json` (mode 0600, included in
  `labmon backup`); the bundle carries only the salted hash Glances checks,
  so it still holds no secret. Enrollment checks that the collector refuses
  requests without the password. Nodes added earlier keep working without
  one; add them again to give them one.
- **`labmon setup acl`** prints Tailscale grants that let only the hub reach
  the collectors, and only the people in the access policy reach the
  dashboard. LabMon never edits your tailnet policy.
- The Settings page lists collectors that have no password.
- Fixes found by setting LabMon up in a clean Debian container: enrolling the
  hub itself, an owner key that is not `id_rsa`, a warning before install
  when there is no SSH key, and clearer messages.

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
