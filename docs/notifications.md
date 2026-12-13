# Notification targets

LabMon sends alerts to the targets listed under `alerts.notify` in the hub
config, at most 5. Each target gets every alert, unless it sets the optional
routing fields `min_severity`, `kinds`, `quiet_hours` or `agent_detail`,
which every type of target takes (see
[Send each alert where it belongs](operations.md#send-each-alert-where-it-belongs)).
The alert rules, digests and retries are described in
[Alerts and notifications](operations.md#alerts-and-notifications).

After you change a target, restart the hub, then send a test from
**Settings → Configuration → Send a test**, or on the hub:

```sh
labmon alerts test
```

A failed test names the problem without the secret: `SendRejected: HTTP 401`
(the service refused the token or URL), `SmtpRejected: SMTP 535` (the mail
server refused the login), `PasswordNotFound: ...` (the password file or
variable is missing), or the kind of network error.

> [!CAUTION]
> Targets hold secrets: an ntfy topic, a bot token, a Discord or Slack webhook
> URL (it contains a token), an SMTP password. Keep the config at mode 0600.
> LabMon never logs them or shows them in the dashboard; it shows only the
> type and the server's host name.

## ntfy

```json
{"type": "ntfy", "url": "https://ntfy.sh/pick-a-long-random-topic"}
```

| Field | Required | Value |
|---|---|---|
| `url` | Yes | The topic URL, `http://` or `https://`. |
| `token` | No | An ntfy access token, sent as `Authorization: Bearer`. |

A problem is sent with high priority; warnings and resolves with the default.

## Webhook

```json
{"type": "webhook", "format": "discord", "url": "https://discord.com/api/webhooks/123/abc"}
```

| Field | Required | Value |
|---|---|---|
| `url` | Yes | Where LabMon POSTs, `http://` or `https://`, without a user name or password in it. |
| `format` | No | The body to send: `json` (the default), `discord`, `slack`, `gotify` or `apprise`. |

| `format` | For | `url` | Body |
|---|---|---|---|
| `json` | Your own service | Any | `title`, `status`, `severity`, `text`, `key`, `at`, `hub`; a digest also has `events`. |
| `discord` | A Discord channel (**Edit channel → Integrations → Webhooks**) | `https://discord.com/api/webhooks/<id>/<token>` | `content`: the title in bold, then the text. Markdown is escaped, mentions are off, and it is cut at 2000 characters. |
| `slack` | A Slack incoming webhook; Mattermost takes the same body | `https://hooks.slack.com/services/...` | `text`: the title in bold, then the text, cut at 3000 characters. |
| `gotify` | A Gotify server (create an application for the token) | `https://<gotify>/message?token=<app token>` | `title`, `message`, `priority` (8 for a problem, 5 otherwise). |
| `apprise` | An Apprise API server, see [below](#through-apprise) | `http://<apprise>:8000/notify/<key>` | `title`, `body`, `type` (`failure`, `warning` or `success`). |

A plain `json` webhook does not work with Discord or Slack: they answer
HTTP 400. Set the `format`.

## Telegram

```json
{"type": "telegram", "bot_token": "123456:ABC...", "chat_id": "123456789"}
```

| Field | Required | Value |
|---|---|---|
| `bot_token` | Yes | The token that @BotFather gave your bot. |
| `chat_id` | Yes | The chat's number, or `@channel` for a public channel. Send your bot a message first. |

## Email

```json
{"type": "email", "host": "smtp.example.com", "username": "me@example.com",
 "password_file": "~/.config/labmon/smtp-password", "to": "me@example.com"}
```

| Field | Required | Value |
|---|---|---|
| `host` | Yes | The SMTP server's host name or address. |
| `security` | No | `starttls` (the default), `ssl` (TLS from the start), or `none`. |
| `port` | No | Default 587 for `starttls`, 465 for `ssl`, 25 for `none`. |
| `username` | No | The SMTP login. With it, give exactly one of the next three. |
| `password_file` | | A file that holds only the password: an absolute path, or one that starts with `~`. |
| `password_env` | | The name of an environment variable of the hub that holds the password. |
| `password` | | The password itself, in the config. |
| `from` | No | The sender. Default: the `username`, if it is an email address. |
| `to` | Yes | One address, or a list of 1 to 10. |

The subject is the alert's title and first line; the body is the alert.

**Encryption.** With `starttls` and `ssl`, LabMon checks the server's
certificate against the hub's trusted certificates, and a server that does
not offer STARTTLS fails instead of sending in the clear. `none` is for a
relay on the hub or your LAN that takes mail without a login: LabMon refuses a
`username` with `security: none`.

**The password.** Most providers want an app password, not your account
password (Gmail and iCloud need two-step verification for one). Prefer
`password_file`, readable only by you. Create it on the hub, paste the
password, then press Ctrl-D:

```sh
(umask 077; cat > ~/.config/labmon/smtp-password)
```

The hub reads the file each time it sends, so a new password needs no
restart. `password_env` reads the variable from the hub's own environment
(on Linux, `systemctl --user edit labmon-hub` and add
`Environment=NAME=...` under `[Service]`); `labmon alerts test` reads it from
your shell, so set it there too or use **Send a test** in Settings. On a macOS
hub, use `password_file`: each install or update writes the hub's launchd file
again, and other users of the Mac can read it.

A server that answers with a 5xx code (a wrong password, a refused address)
is not tried again; 4xx codes and network errors are. If the server takes the
message for some addresses and refuses others, LabMon reports it, for example
`SMTP 550 for 1 of 2 recipients`, and does not try again, so the others do not
get the alert twice. Errors give the code and the number of addresses, never
the addresses.

## Other services

LabMon sends to these targets only, and the hub uses nothing but the Python
standard library, so it does not include Apprise or other notification
libraries. To reach Pushover, Matrix, Signal, Microsoft Teams, SMS and the
rest, send to a service that forwards.

### Through ntfy

ntfy is the simplest way to your phone: the ntfy app on Android and iOS, or
the web app on a desktop, shows the alert. You can run your own ntfy server
instead of ntfy.sh. To forward from ntfy to anything else, run the ntfy
command on a machine you choose; it runs a command for each message, with
the title in `$title` and the text in `$message`:

```sh
ntfy subscribe https://ntfy.example.com/labmon-topic 'my-forwarder "$title" "$message"'
```

### Through Home Assistant

Home Assistant sends to its companion app and to every notify service you
have set up. Add an automation with a webhook trigger:

```yaml
alias: LabMon alerts
triggers:
  - trigger: webhook
    webhook_id: labmon-pick-a-long-random-id
    allowed_methods: [POST]
    local_only: true
actions:
  - action: notify.mobile_app_your_phone
    data:
      title: "{{ trigger.json.title }}"
      message: "{{ trigger.json.text }}"
```

Then add a plain webhook target:

```json
{"type": "webhook", "url": "http://homeassistant.local:8123/api/webhook/labmon-pick-a-long-random-id"}
```

The webhook ID works like a password. If the hub reaches Home Assistant
through a Tailscale address and the automation does not run, Home Assistant
may not count that address as local: set `local_only: false`.

### Through Apprise

[Apprise](https://github.com/caronc/apprise) knows more than 100 services.
Run its API server on a machine you choose (here on the hub, reachable only
from the hub), save your Apprise URLs under a key, and point a webhook with
`"format": "apprise"` at that key:

```sh
docker run -d --name apprise -p 127.0.0.1:8000:8000 caronc/apprise:latest
curl -X POST -d 'urls=pover://user@token' http://127.0.0.1:8000/add/labmon
```

```json
{"type": "webhook", "format": "apprise", "url": "http://127.0.0.1:8000/notify/labmon"}
```

Anyone who can reach the Apprise API server can send messages through your
accounts, so do not expose it beyond the machines that need it.
