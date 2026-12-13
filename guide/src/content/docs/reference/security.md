---
title: Security model
description: How LabMon decides who can see and change things, and what it can and cannot do on your nodes. Read this before you install it.
---

The security of LabMon rests on these points. Read them before you install it.

## Tailscale is the main authentication

LabMon has no passwords or user accounts of its own.

- **Without an access policy**, anyone who can reach the hub's port on your
  tailnet can read every page and can create or edit projects, tasks and
  notes. Settings (alerts, polling, history) and alert mutes can then be
  changed only from the hub machine: a browser on a hub bound to `127.0.0.1`,
  or an SSH tunnel to it. On a hub bound to a Tailscale or LAN address the
  Settings page is read-only and says so; change them in `config.json` on the
  hub, and mute alerts with `labmon alerts mute` there. The header says **Open to your tailnet** (**Open to your
  network** on a hub without Tailscale) and the hub warns in its log. The
  installer never starts a hub this way by accident: on a tagged machine it
  stops until you name the owner with `--owner`.
- **With a policy**, the hub asks its own `tailscaled` (`tailscale whois`) who
  each caller is, and gives them only the role that the policy names (`read`,
  `propose` or `write`). Nothing the client sends can change who it is,
  except an [access token](#access-tokens), and, only when you turn on
  [`tailscale_serve`](#behind-tailscale-serve-or-a-proxy), the login header
  that `tailscale serve` adds. The installer writes a policy that gives only
  your own login `write`.

Either way, use [Tailscale ACLs or grants](https://tailscale.com/kb/1018/acls)
to limit who can reach `hub:8187` and the nodes' collector port. On the hub,
`labmon setup acl` prints grants for your hub and nodes to paste into your
tailnet policy file. LabMon never edits it.

## Give other people access

Add their Tailscale logins to `access` in the
[hub config](/reference/configuration/), then restart the hub:

```json
"access": {"users": {"you@example.com": "write", "*": "read"}}
```

| Role | Allows |
|---|---|
| `read` | See every page, and use the read-only agent tools. |
| `propose` | Also propose layout changes and catalog cards. |
| `write` | Also edit projects, tasks and notes, mute alerts, and change Settings: alerts on or off, alert rules and how often they repeat, the poll interval, history retention (lowering it deletes history, after a confirmation), the extra health-check hosts (`check_hosts`) and the quiet and archive thresholds (see [What you can change in the browser](/reference/configuration/#what-you-can-change-in-the-browser)). |

Give `write` only to people you would trust to turn alerts off. Every
settings change is in the activity feed with who made it, and the old config
is kept as a backup.

`"*"` means everyone on your tailnet. `"local"` means requests from the hub
machine itself, on `127.0.0.1` (an SSH tunnel to the hub arrives there too).
Access cannot be changed on the Settings page.

### Tagged devices

Tailscale recommends tags for servers, and a tagged device acts for no user,
so neither a login nor `"*"` covers it. Give its tag a role instead:

```json
"access": {"users": {"you@example.com": "write", "tag:kiosk": "read", "tag:ci": "write"}}
```

A device with several matching tags gets the highest of their roles. A tag
entry has exactly the role you write: LabMon does not cap it, because the tag
is named on purpose. A tag covers every device that has it, now and later, so
give `write` only to a tag whose devices you trust as much as a person with
`write`. When a tagged device is refused, the message names the device and its
tags, and the change log records it as `builder (tag:ci)`.

### Access tokens

An agent or script that Tailscale cannot identify (on a tagged server without
a tag entry, off the tailnet, or on another machine than a hub without
Tailscale) can use an access token. Make one on the hub; it is printed once:

```sh
labmon token add ci-server --role write
```

The client sends it as `Authorization: Bearer <token>`, to `/mcp` and the
API. Only a value that starts with `lmt_` counts as a token; any other bearer
value (a proxy's own OAuth or OIDC token) is ignored. The hub checks a token before anything else, gives it the role it was
made with, and refuses a wrong or revoked one outright, without falling back
to the caller's Tailscale identity. It keeps only a SHA-256 hash of each
token, in `access-tokens.json` next to the config (mode 0600), and never logs
one. A token file that other users can change, or that another user owns,
accepts no token until its mode or owner is fixed (Settings > Health says so). A refused token gets `401` with `WWW-Authenticate: Bearer
error="invalid_token"`; if the token file is broken, no token works until it
is fixed, and the refusal and Settings > Health say so. Tokens count only on a hub with an access policy. `labmon token list`
and `labmon token revoke NAME` manage them; see
[Access tokens](/operations/running/#access-tokens).

### Behind tailscale serve or a proxy

The hub accepts requests only for its own name and address, and for the
addresses in `public_origins`. Behind `tailscale serve`, turn on
`"tailscale_serve": true` in `access` so that the hub trusts the login that
serve passes on in `Tailscale-User-Login`. It does so only on a hub bound to
`127.0.0.1`, only for connections from `127.0.0.1`, and only when the option
is on; `"local"` then no longer applies. List the serve address (for example
`https://hub.example-tailnet.ts.net`) in `public_origins` too; the hub warns
when it is missing. See
[Behind a reverse proxy](/operations/running/#behind-a-reverse-proxy-tailscale-serve-or-a-path-prefix).

:::caution
With `tailscale_serve` on, anyone who can reach `127.0.0.1:8187` on the hub
can send `Tailscale-User-Login` themselves and claim any login in the policy,
`write` included. That covers another account on the hub machine and anyone
who can forward a port to it over SSH (`ssh -L`). Without the option such a
caller gets only the `"local"` role, so turning it on can raise their access.
Turn it on only when nobody else has a shell or SSH port forwarding on the hub.
Every other reverse proxy on the hub (nginx, Caddy) must also remove the
`Tailscale-User-*` headers from what it forwards: proxies pass a client's own
headers on by default, so anyone who can reach that proxy could claim any login.
The hub warns when `public_origins` lists an address other than a `*.ts.net`
HTTPS address while the option is on.
:::

A proxy or `tailscale serve` on the hub that forwards to the hub's Tailscale
address (not `127.0.0.1`) would make `tailscale whois` name the hub's owner for
every caller. The hub does not identify such requests, nor requests that carry
`tailscale serve` or Funnel headers while `tailscale_serve` is off, so they are
refused rather than given the owner's role.

Anything that reaches `127.0.0.1` on the hub gets the `"local"` role: another
account on that machine, anyone who may forward a port to it over SSH, and a
reverse proxy on the hub (such as `tailscale serve` or nginx) along with every
user behind it. Do not put a proxy in front of a hub on `127.0.0.1` that gives
`"local"` write access.

Logins, tags and `"*"` need Tailscale: the hub learns who is calling only
from `tailscale whois`. On a hub without Tailscale, or on a LAN address, no
caller but `"local"` is ever identified, so a login, tag or `"*"` never
matches, and an `access` block locks out everyone who does not come from
`127.0.0.1` or send an access token. See
[Without Tailscale](/start/install/#without-tailscale).

## Ports and network access

| Port | Who connects | What for |
|---|---|---|
| TCP 8187 (`port`) | Your devices → hub | The dashboard and `/mcp` |
| TCP 61208 (`collector_port`) | Hub → Tailscale nodes | Glances, every poll |
| TCP 22 | Hub → nodes | Adding a node; for SSH nodes, every poll |
| 8188 (`public_mcp`) | Only on `127.0.0.1` | The optional chat-app endpoint, reached through Tailscale Funnel |
| 8190 | Only on `127.0.0.1` | `labmon demo` |

The hub needs no other network access, except to send alerts to ntfy,
Telegram, your webhook or your mail server.

## The dashboard binds only to the Tailscale IP

With `"bind": "tailscale"` the hub reads its address from `tailscale ip -4` at
startup. It refuses to start if it cannot find one, and it never falls back to
another interface. Wildcard and public bind addresses are rejected in the
config. The node collectors are bound the same way. A hub without Tailscale
binds to the address in `bind`: `127.0.0.1`, reached through an SSH tunnel, is
the supported setup.

Traffic is plain HTTP inside the tailnet; WireGuard encrypts it between
devices. LabMon does not terminate TLS itself. Every connection that leaves
the tailnet has its own encryption: SSH to SSH nodes, HTTPS to ntfy, Telegram
and webhooks, STARTTLS or TLS to a mail server, and TLS from Tailscale Funnel for the optional public endpoint.

## Write requests need a matching Origin

- Every request must carry a `Host` header that is the hub's own name or
  address (a defence against DNS rebinding).
- Every `POST`, `PATCH` and `DELETE` must also carry an `Origin` that exactly
  matches that host and port. A `Sec-Fetch-Site` header other than
  `same-origin` or `none` is rejected.
- Writes accept only `application/json`, with a size limit.

These checks stop other websites from driving the API from your browser. They
are **not** authentication. Every response also forbids framing, so another
site cannot trick you into clicking inside the dashboard.

## Nodes are read-only and opt-in

A Tailscale node exposes only the Glances endpoints that LabMon requests (no
web UI and no history), the service states that you list in `services.json`,
and the names and resource use of its busiest processes (never their
command-line arguments). The hub never runs
commands on Tailscale nodes. It uses SSH only while you add a node, to read
its evidence. The node's setup script installs the hub's key with `restrict`
and a forced `cat` of that evidence, so the key opens no shell. You can remove
that key once the node is added.

Each collector added from a bundle has its own random password, so it
refuses every caller but the hub, even while your tailnet policy lets other
devices reach the port:

- the hub keeps the password in `collector-passwords.json` next to its config
  (mode 0600, included in `labmon backup`);
- the node stores only the salted hash that Glances checks, so the bundle
  still carries no secret;
- adding the node checks that the collector refuses requests without the
  password.

Collectors added before LabMon 0.4.1 have no password until you add the node
again. The Settings page lists them.

The collector runs as a systemd user service with `NoNewPrivileges` and CPU,
memory and task limits, but without a file-system sandbox (`ProtectHome`,
`ProtectSystem`, `PrivateTmp`). In a user service that sandbox needs a user
namespace, and inside one every other user's processes show as `nobody` and
rootless Podman cannot run. So Glances can write wherever the node's user
can, including `~/.ssh/authorized_keys` and `~/.config/systemd/user`: a
compromised Glances could stay on the node as that user. The collector
password, the tailnet-only port and the pinned Glances versions keep others
from reaching it. Run the node setup as a user that has nothing else to
protect if that matters to you, and keep Python 3.10 or newer there so the
node gets the Glances release without known vulnerabilities.

Glances responses are reduced to a fixed set of fields before they are stored
or served. Command output is never forwarded. The process list is kept only in
the hub's memory and never written to the database.

## SSH nodes can only be read

The hub's monitoring key sits in each SSH node's `authorized_keys` with
`restrict` and a forced command, so even a stolen hub key can only fetch
readings. The hub ignores your SSH config and `known_hosts` when it reads: it
connects with its own key only, to the `user@host` in the registry, and
accepts only the host key recorded there. A changed host key stops collection
and raises an alert. Adding a node needs your own SSH access and a host key
you already trust.

## Only the hub applies layout changes

Agents and people with the `propose` or `write` role can submit layout
proposals over HTTP, but **no role can apply, roll back or reset the layout
over HTTP**. Those operations are offered only by `labmon` on the hub, or by
`labmon mcp` over stdio there (for example through `ssh hub labmon mcp`). The
server enforces this, so a remote agent cannot skip your approval even if it
is told to.

- The `write` role can still edit projects, tasks and notes directly, and
  change Settings (see [the roles](#give-other-people-access)). Every change
  is in the activity feed with who made it, and a changed project link is
  listed in full.
- At most 50 proposals can be open at once.
- The spec is plain data checked against a fixed widget catalog: it cannot
  contain HTML or scripts, links must be http(s), and all text is escaped when
  shown.
- A proposal based on an older version is refused rather than overwriting
  newer work.
- Catalog cards follow the same rule: agents propose, only you approve on the
  hub, and the hub refuses text that looks like a credential.

An agent that runs `labmon` on the hub, for example through
`ssh hub labmon mcp`, acts as your account and can apply changes itself. See
[What an agent can do without you](/agents/agent-guide/#what-an-agent-can-do-without-you).

## The public endpoint for chat apps is off by default

It is never the dashboard. It is a separate listener on `127.0.0.1` that
serves only OAuth and `/mcp`, and it reaches the internet only if you turn on
Tailscale Funnel for its port. Its OAuth 2.1 flow:

- Apps register themselves and must use PKCE (S256).
- Each request completes only after you run `labmon connect approve <code>`
  on the hub. Approval is not an MCP tool, so no agent can approve its own
  access.
- Access tokens last an hour and refresh tokens rotate. Codes, tokens and
  client secrets are stored hashed, and an authorization code is spent on
  first use, even when the exchange fails.
- Connected apps get at most the `propose` role: read and propose, never apply
  or edit.
- Anyone can register an app. The endpoint limits what such an app can do:
  - errors are shown on its own page, so there is no open redirect;
  - apps that are never approved are forgotten after an hour;
  - registration is rate-limited;
  - each app may have two requests waiting;
  - the approval page shows the address an app returns to, because its name
    is self-chosen.
- The listener drops a client that stalls for 10 seconds and serves at most 32
  connections at once.

## Health checks and the device list stay inside what you trust

Checks (HTTP, TCP and TLS) run only for the applied layout and for approved
catalog cards, and only against registered nodes and hosts in `check_hosts`.
Only the status, timing and certificate dates are kept; bodies are never
read. The Tailnet page comes from the hub's own `tailscale status`; LabMon
needs no Tailscale API key and changes nothing.

## Alert targets are secrets

Topic URLs and bot tokens live only in the config file (keep it at mode
`0600`). They are never logged, shown in the dashboard or returned by the CLI
or MCP tools, and notifications never follow redirects. Backups include them,
so store backups privately.

## Enrollment is verified and approved by a person

Bundles hold no secrets, expire after 24 hours by default, and carry a
one-time nonce. Identity is checked against Tailscale and `known_hosts`, not
against what the node reports. The registry, backups and receipts are written
with mode `0600`. Glances and every one of its dependencies are pinned to
exact versions.

## Reporting a problem

Report security issues privately to the maintainer before you disclose them
publicly.
