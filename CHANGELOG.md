# Changelog

## Unreleased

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
  replaced: `ssh-remove`, remove the registry record, then `ssh-add` again.
  See "Upgrade the readers and Glances on a node" in `docs/operations.md`.
- **A crash-looping systemd service is failed, not running**, with the number
  of restarts, the same as containers already were. The node's service reader
  (`read_services.py`) decides this, so a node shows it only after its readers
  are updated: an update bundle for a Tailscale node; for an SSH node,
  `ssh-remove`, remove the registry record, then `ssh-add` again. See "Upgrade the readers and Glances on a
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
