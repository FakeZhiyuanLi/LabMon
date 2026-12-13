"""Alert rules, alert state and notifications (ntfy, webhook, Telegram, email).

After every poll the hub turns what it observed into a set of conditions
(a node is unreachable, a disk is full, a service failed, a health check is
down, a certificate or a Tailscale key expires soon). A condition must hold
for its rule's waiting time before it fires, so one missed poll is not an
alert. Firing and resolving are written to the activity feed and sent to the
configured notification targets. State lives in the tracker's SQLite file,
so a restart neither forgets nor repeats an alert.

Config (all optional; alerts are on with these defaults and no targets)::

    "alerts": {
      "enabled": true,
      "rules": {"node_offline_minutes": 5, "disk_percent": 90, "memory_percent": null,
                "service_failed": true, "check_down_minutes": 2, "tls_expiry_days": 14,
                "key_expiry_days": 14, "temperature_c": 90, "throttling": true,
                "ssh_logins": false, "failed_logins": null, "undervoltage": true,
                "gpu_temperature_c": 90, "pool_degraded": true, "smart_failed": true},
      "repeat_hours": 0,
      "quiet_hours": {"from": "22:00", "to": "07:00"},
      "notify": [{"type": "ntfy", "url": "https://ntfy.sh/your-topic", "min_severity": "problem"},
                 {"type": "webhook", "url": "https://example.com/hook", "kinds": ["node", "check"]},
                 {"type": "webhook", "format": "discord", "url": "https://discord.com/api/webhooks/..."},
                 {"type": "telegram", "bot_token": "123:ABC...", "chat_id": "42", "agent_detail": false},
                 {"type": "email", "host": "smtp.example.com", "username": "me@example.com",
                  "password_file": "~/.config/labmon/smtp-password", "to": "me@example.com"}]
    }

A rule set to null (or false) is off. Notification targets hold secrets
(topic URLs, bot tokens, an SMTP password): keep the config file private (mode
0600), or keep the SMTP password in its own file or an environment variable.
They are never logged or shown in the dashboard.

Routing (all optional, per target of any type): ``min_severity`` and ``kinds``
pick which alerts a target gets, ``quiet_hours`` (or the global one) holds its
messages until the quiet hours end, and ``"agent_detail": false`` leaves an
agent's question out of the message. A node may set ``offline_alert`` in the
registry (false, or minutes) when it sleeps. Mutes (``labmon alerts mute``, or
the node page) keep an alert's messages back for a while, by node or key
pattern.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import datetime as dt
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
import http.client
import ipaddress
from collections import OrderedDict
import fnmatch
import json
import os
from pathlib import Path
import re
import smtplib
import ssl
import sys
import threading
import time
from urllib.parse import parse_qs, urlsplit
import uuid

DEFAULT_RULES = {
    "node_offline_minutes": 5,
    "disk_percent": 90,
    "memory_percent": None,
    "service_failed": True,
    "check_down_minutes": 2,
    "tls_expiry_days": 14,
    "key_expiry_days": 14,
    "temperature_c": 90,
    "throttling": True,
    "ssh_logins": False,
    "failed_logins": None,
    "undervoltage": True,
    "agent_waiting_minutes": 3,
    "agent_finished": False,
    "gpu_temperature_c": 90,
    "pool_degraded": True,
    "smart_failed": True,
}
RULE_LIMITS = {
    "node_offline_minutes": (1, 1440), "disk_percent": (1, 100), "memory_percent": (1, 100),
    "check_down_minutes": (1, 1440), "tls_expiry_days": (1, 365), "key_expiry_days": (1, 365),
    "temperature_c": (30, 130), "failed_logins": (1, 100000), "agent_waiting_minutes": (1, 1440),
    "gpu_temperature_c": (30, 130),
}
BOOLEAN_RULES = {"service_failed", "throttling", "ssh_logins", "undervoltage", "agent_finished", "pool_degraded", "smart_failed"}
# Agent alerts tell you an agent needs you or finished. They are sent, but not logged as activity, and
# their end (you answered, or sent the next prompt) is not announced.
AGENT_PREFIX = "agent:"
HOT_HOLD_SECONDS = 300  # a short spike under load is normal
THROTTLE_HOLD_SECONDS = 120
LIKELY_THROTTLE_FREQ_PERCENT = 75  # CPUs without throttle counters: hot, busy and well below their top clock
SERVICE_HOLD_SECONDS = 60  # a unit restarting once should not page anyone
RESOURCE_HOLD_SECONDS = 120
MAX_TARGETS = 5
SEND_TIMEOUT_SECONDS = 10
TELEGRAM_TOKEN = re.compile(r"^\d{3,20}:[A-Za-z0-9_-]{20,100}$")
# A webhook's body: LabMon's own JSON (the default), or what Discord, Slack (and Mattermost), Gotify or an Apprise API
# server expect.
WEBHOOK_FORMATS = ("json", "discord", "slack", "gotify", "apprise")
# Email: the default port for each kind of connection. "none" is for a relay on the hub or the LAN, without a login.
EMAIL_SECURITY = {"starttls": 587, "ssl": 465, "none": 25}
EMAIL_SECRETS = ("password", "password_file", "password_env")
EMAIL_ADDRESS = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@[A-Za-z0-9-]{1,63}(\.[A-Za-z0-9-]{1,63})*$")
HOST_NAME = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9]([A-Za-z0-9-]{0,62})(\.[A-Za-z0-9]([A-Za-z0-9-]{0,62}))*\.?$")
MAX_RECIPIENTS = 10
# Keys that every type of target takes; each type adds its own. All but "type" are the routing keys (ROUTING):
# min_severity, kinds, quiet_hours and agent_detail, which parse_alerts checks before the type's own fields.
COMMON_TARGET_KEYS = ("type", "min_severity", "kinds", "quiet_hours", "agent_detail")
RECENT_LIMIT = 50
# Notifications: this many events or more at once (a switch or the hub's uplink failing) go out as one digest.
DIGEST_AT = 4
DIGEST_LINES = 12
BATCH_SECONDS = 1.0  # wait this long after the first event, so one poll's events travel together
MAX_PENDING = 1000
# A message a target did not take is tried again after these waits (10 minutes in all), then given up. Each target
# keeps its own queue, so one that is down neither delays the others nor gets their messages twice.
RETRY_SECONDS = (30, 90, 180, 300)
MAX_WAIT_SECONDS = 60  # the notifier rechecks the clock at least this often while it waits
NOT_SENT = " (its alert could not be sent when it fired)"
STILL = " (still)"  # ends the text of a repeated firing message (repeat_hours)
# A gap between evaluations this much longer than usual (the hub slept or was paused) restarts the pending holds.
GAP_FACTOR, GAP_MIN_SECONDS = 3, 120
# A threshold alert that has fired clears only this far below its limit, so a reading that hovers at the limit does
# not fire and resolve over and over. An alert still waiting to fire needs the plain limit on every poll.
CLEAR_MARGIN = {"disk": 2, "memory": 3, "temperature": 3}
SEVERITIES = ("info", "warn", "problem")
KINDS = ("node", "check", "tls", "tailnet", "agent")  # an alert key's first part
ROUTING = COMMON_TARGET_KEYS[1:]  # per-target routing, for every type of target
OFFLINE_ALERT_MAX_MINUTES = 10080  # a node's own offline_alert (registry), at most a week
MUTE_MAX_HOURS, MAX_MUTES = 720, 100
MUTE_NODE = re.compile(r"^[a-z][a-z0-9-]{0,62}$")


class AlertConfigError(ValueError):
    pass


@dataclass(frozen=True)
class AlertConfig:
    enabled: bool = True
    rules: dict = field(default_factory=lambda: dict(DEFAULT_RULES))
    repeat_hours: int = 0
    targets: tuple = ()


def _https_url(value, where, allow_http=False):
    try:
        parsed = urlsplit(value) if isinstance(value, str) else None
    except ValueError:
        parsed = None
    schemes = {"https", "http"} if allow_http else {"https"}
    if not parsed or parsed.scheme not in schemes or not parsed.hostname or parsed.username or parsed.password or len(value) > 500:
        raise AlertConfigError(f"{where} must be an {'http(s)' if allow_http else 'https'} URL without credentials")
    return value


def _clock_minutes(value, where):
    found = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)", value) if isinstance(value, str) else None
    if not found:
        raise AlertConfigError(f"{where} must be a time like \"22:00\"")
    return int(found[1]) * 60 + int(found[2])


def _quiet_hours(value, where):
    """{"from": "22:00", "to": "07:00"} (hub's local time) as (start, end) minutes of the day; None is none."""
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != {"from", "to"}:
        raise AlertConfigError(f"{where} must be {{\"from\": \"HH:MM\", \"to\": \"HH:MM\"}} or null")
    start, end = _clock_minutes(value["from"], where + ".from"), _clock_minutes(value["to"], where + ".to")
    if start == end:
        raise AlertConfigError(f"{where}: from and to must differ")
    return (start, end)


def _routing(given, where, quiet):
    """A target's routing fields, checked; only the ones that differ from the default are kept."""
    routing = {}
    if "min_severity" in given:
        if given["min_severity"] not in SEVERITIES:
            raise AlertConfigError(f"{where}.min_severity must be one of " + ", ".join(SEVERITIES))
        if given["min_severity"] != "info":
            routing["min_severity"] = given["min_severity"]
    if "kinds" in given:
        kinds = given["kinds"]
        if not isinstance(kinds, list) or not kinds or any(k not in KINDS for k in kinds):
            raise AlertConfigError(f"{where}.kinds must be a list of " + ", ".join(KINDS))
        routing["kinds"] = tuple(dict.fromkeys(kinds))
    if "agent_detail" in given:
        if not isinstance(given["agent_detail"], bool):
            raise AlertConfigError(f"{where}.agent_detail must be true or false")
        if not given["agent_detail"]:
            routing["agent_detail"] = False
    quiet = _quiet_hours(given["quiet_hours"], where + ".quiet_hours") if "quiet_hours" in given else quiet
    if quiet:
        routing["quiet_hours"] = quiet
    return routing


def parse_alerts(value):
    """Validate the config's "alerts" object; None means the defaults."""
    if value is None:
        return AlertConfig()
    if not isinstance(value, dict) or set(value) - {"enabled", "rules", "repeat_hours", "quiet_hours", "notify"}:
        raise AlertConfigError("alerts may contain enabled, rules, repeat_hours, quiet_hours and notify")
    enabled = value.get("enabled", True)
    if not isinstance(enabled, bool):
        raise AlertConfigError("alerts.enabled must be true or false")
    rules = dict(DEFAULT_RULES)
    given = value.get("rules", {})
    if not isinstance(given, dict) or set(given) - set(DEFAULT_RULES):
        raise AlertConfigError("alerts.rules may contain " + ", ".join(DEFAULT_RULES))
    for name, rule in given.items():
        if name in BOOLEAN_RULES:
            if rule is not None and not isinstance(rule, bool):
                raise AlertConfigError(f"alerts.rules.{name} must be true, false or null")
            rules[name] = bool(rule)
            continue
        low, high = RULE_LIMITS[name]
        if rule is None or rule is False:
            rules[name] = None
        elif type(rule) is not int or not low <= rule <= high:
            raise AlertConfigError(f"alerts.rules.{name} must be null or an integer from {low} to {high}")
        else:
            rules[name] = rule
    repeat = value.get("repeat_hours", 0)
    if type(repeat) is not int or not 0 <= repeat <= 168:
        raise AlertConfigError("alerts.repeat_hours must be an integer from 0 (never) to 168")
    targets = value.get("notify", [])
    if not isinstance(targets, list) or len(targets) > MAX_TARGETS:
        raise AlertConfigError(f"alerts.notify must be a list of at most {MAX_TARGETS} targets")
    quiet = _quiet_hours(value.get("quiet_hours"), "alerts.quiet_hours")
    checked = []
    for index, target in enumerate(targets):
        where = f"alerts.notify[{index}]"
        routing = {}
        if isinstance(target, dict):  # routing first; the type's own fields are checked below
            routing = _routing({k: target[k] for k in ROUTING if k in target}, where, quiet)
            target = {k: v for k, v in target.items() if k not in ROUTING}
        kind = target.get("type") if isinstance(target, dict) else None
        if kind == "ntfy":
            if set(target) - {*COMMON_TARGET_KEYS, "url", "token"}:
                raise AlertConfigError(f"{where}: ntfy takes url and optional token")
            token = target.get("token")
            if token is not None and (not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,200}", token)):
                raise AlertConfigError(f"{where}.token must be an ntfy access token")
            checked.append({"type": "ntfy", "url": _https_url(target.get("url"), where + ".url", allow_http=True), "token": token})
        elif kind == "webhook":
            if set(target) - {*COMMON_TARGET_KEYS, "url", "format"}:
                raise AlertConfigError(f"{where}: webhook takes url and optional format")
            checked.append(_webhook_target(target, where))
        elif kind == "telegram":
            if set(target) - set(COMMON_TARGET_KEYS) != {"bot_token", "chat_id"}:
                raise AlertConfigError(f"{where}: telegram needs bot_token and chat_id")
            if not isinstance(target["bot_token"], str) or not TELEGRAM_TOKEN.fullmatch(target["bot_token"]):
                raise AlertConfigError(f"{where}.bot_token is not a Telegram bot token")
            chat = target["chat_id"]
            if isinstance(chat, bool) or not isinstance(chat, (int, str)) or not re.fullmatch(r"-?\d{1,20}|@[A-Za-z0-9_]{5,32}", str(chat)):
                raise AlertConfigError(f"{where}.chat_id must be a chat id or @channel")
            checked.append({"type": "telegram", "bot_token": target["bot_token"], "chat_id": str(chat)})
        elif kind == "email":
            checked.append(_email_target(target, where))
        else:
            raise AlertConfigError(f"{where}.type must be ntfy, webhook, telegram or email")
        checked[-1].update(routing)
    return AlertConfig(enabled, rules, repeat, tuple(checked))


def _webhook_target(target, where):
    url = _https_url(target.get("url"), where + ".url", allow_http=True)
    kind = target.get("format", "json")
    if kind not in WEBHOOK_FORMATS:
        raise AlertConfigError(f"{where}.format must be " + ", ".join(WEBHOOK_FORMATS[:-1]) + " or " + WEBHOOK_FORMATS[-1])
    if kind == "gotify" and not parse_qs(urlsplit(url).query).get("token"):
        raise AlertConfigError(f"{where}.url for gotify must be https://<your Gotify>/message?token=<app token>")
    return {"type": "webhook", "url": url, **({"format": kind} if kind != "json" else {})}


def _host_name(value):
    if not isinstance(value, str):
        return False
    try:
        ipaddress.ip_address(value)
        return True
    except ValueError:
        return bool(HOST_NAME.fullmatch(value))


def _email_target(target, where):
    """An SMTP target. The password is read when a message is sent, so a password file or variable can change."""
    if set(target) - {*COMMON_TARGET_KEYS, "host", "port", "security", "username", "from", "to", *EMAIL_SECRETS}:
        raise AlertConfigError(f"{where}: email takes host, port, security, username, password, password_file, "
                               "password_env, from and to")
    host = target.get("host")
    if not _host_name(host):
        raise AlertConfigError(f"{where}.host must be the SMTP server's host name or address")
    security = target.get("security", "starttls")
    if security not in EMAIL_SECURITY:
        raise AlertConfigError(f"{where}.security must be starttls, ssl or none")
    port = target.get("port", EMAIL_SECURITY[security])
    if type(port) is not int or not 1 <= port <= 65535:
        raise AlertConfigError(f"{where}.port must be an integer from 1 to 65535")
    username, secrets = target.get("username"), [key for key in EMAIL_SECRETS if key in target]
    checked = {"type": "email", "host": host, "port": port, "security": security, "username": username}
    if username is None:
        if secrets:
            raise AlertConfigError(f"{where}: a password needs a username")
    else:
        if not isinstance(username, str) or not 1 <= len(username) <= 254 or re.search(r"[\x00-\x1f]", username):
            raise AlertConfigError(f"{where}.username must be the SMTP login")
        if len(secrets) != 1:
            raise AlertConfigError(f"{where}: with a username, give one of password, password_file or password_env")
        if security == "none":
            raise AlertConfigError(f"{where}: a login needs security starttls or ssl, so the password is not sent in the clear")
        key, secret = secrets[0], target[secrets[0]]
        if key == "password" and (not isinstance(secret, str) or not 1 <= len(secret) <= 1000 or re.search(r"[\r\n]", secret)):
            raise AlertConfigError(f"{where}.password must be a non-empty string")
        if key == "password_file" and (not isinstance(secret, str) or not secret.strip() or not Path(secret).expanduser().is_absolute()):
            raise AlertConfigError(f"{where}.password_file must be an absolute path (or start with ~)")
        if key == "password_env" and (not isinstance(secret, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,99}", secret)):
            raise AlertConfigError(f"{where}.password_env must be the name of an environment variable")
        checked[key] = secret
    sender = target.get("from", username if isinstance(username, str) and EMAIL_ADDRESS.fullmatch(username) else None)
    if not isinstance(sender, str) or not EMAIL_ADDRESS.fullmatch(sender):
        raise AlertConfigError(f"{where}.from must be an email address (without it, the username is used if it is one)")
    to = target.get("to")
    to = [to] if isinstance(to, str) else to
    if not isinstance(to, list) or not 1 <= len(to) <= MAX_RECIPIENTS or not all(
            isinstance(address, str) and EMAIL_ADDRESS.fullmatch(address) for address in to):
        raise AlertConfigError(f"{where}.to must be an email address or a list of 1 to {MAX_RECIPIENTS}")
    return {**checked, "from": sender, "to": tuple(to)}


def describe_targets(config):
    """Targets without their secrets, for the dashboard and the CLI."""
    shown = []
    for target in config.targets:
        if target["type"] == "telegram":
            shown.append({"type": "telegram", "to": "chat " + target["chat_id"]})
        elif target["type"] == "email":  # the server, not the addresses
            shown.append({"type": "email", "to": target["host"]})
        else:
            shown.append({"type": target["type"], "to": urlsplit(target["url"]).hostname,
                          **({"format": target["format"]} if target.get("format") else {})})
        shown[-1].update({k: list(target[k]) if k == "kinds" else target[k] for k in ("min_severity", "kinds", "agent_detail") if k in target})
        if target.get("quiet_hours"):
            shown[-1]["quiet_hours"] = "{:02d}:{:02d}-{:02d}:{:02d}".format(*divmod(target["quiet_hours"][0], 60), *divmod(target["quiet_hours"][1], 60))
    return shown


# ---- conditions --------------------------------------------------------------

def _service_failed(service):
    if service.get("stale") or service.get("subState") == "readiness":
        return False
    return service.get("state") in {"failed", "not-found"}


def _disks(node):
    """(alert key, label, percent) for each of the node's file systems; a node read by an older hub has only its main disk.

    The main disk keeps the key ``node:<id>:disk`` that it had before nodes listed their file systems, so an alert
    that is firing carries on through an upgrade, and through a poll without a list, instead of resolving and firing
    again. The others are ``node:<id>:disk:<mount>``. A read-only main disk (a sealed "/") cannot fill up.
    """
    main_key = f"node:{node['id']}:disk"
    metrics = node.get("metrics") or {}
    listed = [disk for disk in node.get("disks") or [] if isinstance(disk, dict) and disk.get("mount")]
    if not listed:
        return [(main_key, "Disk", metrics.get("diskPercent"))]
    main, named = metrics.get("diskMount"), len(listed) > 1
    return [(main_key if disk["mount"] == main else f"{main_key}:{disk['mount']}", f"Disk {disk['mount']}" if named else "Disk",
             disk.get("percent")) for disk in listed if not disk.get("readOnly")]


def _days_until(value, now):
    try:
        moment = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=dt.timezone.utc)
    return (moment.timestamp() - now) / 86400


def _agent_name(session, projects):
    project = (projects or {}).get(session.get("projectId"))
    tool = {"claude": "Claude Code", "codex": "Codex"}.get(session.get("tool"), "An agent")
    return f"{tool} on {session.get('host')}" + (f" ({project})" if project else "")


def conditions(rules, nodes, checks, devices, now, agents=(), projects=None, active=frozenset()):
    """{key: {"severity", "text", "hold"}} for everything that is wrong right now.

    Optional per condition: "resolved", the text sent when it clears, and "brief", the text without private detail.
    ``active``: the keys that have fired and not resolved; a threshold alert among them clears only CLEAR_MARGIN
    below its limit."""
    found = {}

    def add(key, severity, text, hold, resolved=None, brief=None):
        found[key] = {"severity": severity, "text": text, "hold": hold}
        if resolved:
            found[key]["resolved"] = resolved
        if brief:
            found[key]["brief"] = brief

    def over(key, value, limit, margin):
        return isinstance(value, (int, float)) and bool(limit) and value >= (limit - margin if key in active else limit)
    for node in nodes:
        name, metrics = node.get("name") or node["id"], node.get("metrics") or {}
        offline_wait = node.get("offlineAlert", True)  # the registry's offline_alert: true, false, or minutes
        if node.get("error") == "host_key_changed":
            # Never wait: a changed host key may be an attack, and the hub has stopped reading the node.
            add(f"node:{node['id']}:hostkey", "problem", f"SSH host key of {name} changed; LabMon stopped reading it", 0,
                resolved=f"LabMon reads {name} again")
        elif rules["node_offline_minutes"] and offline_wait is not False and node.get("status") in {"offline", "stale"}:
            minutes = rules["node_offline_minutes"] if offline_wait is True else offline_wait
            missing = node.get("error") == "reader_missing"
            add(f"node:{node['id']}:down", "problem", f"{name} is not reporting" + (
                ": its reader is missing (rebooted?) - run ssh-add again" if missing else ""), minutes * 60,
                resolved=f"{name} is reporting again")
        if node.get("status") != "online":
            continue
        memory = metrics.get("memoryPercent")
        for key, label, disk in _disks(node) if rules["disk_percent"] else ():
            if over(key, disk, rules["disk_percent"], CLEAR_MARGIN["disk"]):
                add(key, "problem", f"{label} on {name} is {round(disk)}% full", RESOURCE_HOLD_SECONDS,
                    resolved=f"{label} on {name} is back below {rules['disk_percent']}%")
        if over(f"node:{node['id']}:memory", memory, rules["memory_percent"], CLEAR_MARGIN["memory"]):
            add(f"node:{node['id']}:memory", "warn", f"Memory on {name} is {round(memory)}% used", RESOURCE_HOLD_SECONDS,
                resolved=f"Memory on {name} is back below {rules['memory_percent']}%")
        temperature, events, freq, cpu = (metrics.get("temperatureC"), metrics.get("throttleEvents"),
                                          metrics.get("cpuFreqPercent"), metrics.get("cpuPercent"))
        hot = over(f"node:{node['id']}:hot", temperature, rules["temperature_c"], CLEAR_MARGIN["temperature"])
        if hot:
            add(f"node:{node['id']}:hot", "warn", f"CPU of {name} is at {round(temperature)} °C", HOT_HOLD_SECONDS,
                resolved=f"CPU of {name} is back below {rules['temperature_c']} °C")
        if rules["throttling"]:
            limit = metrics.get("cpuSpeedLimitPercent")
            if isinstance(events, (int, float)) and events > 0:
                seconds = metrics.get("throttledSeconds")
                detail = f"{int(events)} time{'' if int(events) == 1 else 's'}" + (f", {seconds:.1f} s" if isinstance(seconds, (int, float)) and seconds else "")
                add(f"node:{node['id']}:throttle", "warn", f"{name} is thermal throttling ({detail} in the last poll)", THROTTLE_HOLD_SECONDS,
                    resolved=f"{name} is no longer throttled")
            elif isinstance(limit, (int, float)) and limit < 100:
                add(f"node:{node['id']}:throttle", "warn", f"{name} is limited to {int(limit)}% CPU speed by heat", THROTTLE_HOLD_SECONDS,
                    resolved=f"{name} is no longer throttled")
            elif metrics.get("throttledNow") is True:
                add(f"node:{node['id']}:throttle", "warn", f"{name} is throttled by its firmware (heat or power)", THROTTLE_HOLD_SECONDS,
                    resolved=f"{name} is no longer throttled")
            elif (hot and isinstance(freq, (int, float)) and freq < LIKELY_THROTTLE_FREQ_PERCENT
                  and isinstance(cpu, (int, float)) and cpu >= 50 and metrics.get("throttleCount") is None):
                add(f"node:{node['id']}:throttle", "warn",
                    f"{name} is likely thermal throttling ({round(temperature)} °C, CPU clock at {round(freq)}% under load)", THROTTLE_HOLD_SECONDS,
                    resolved=f"{name} is no longer throttled")
        gpu = metrics.get("gpuTemperatureC")
        if over(f"node:{node['id']}:gpu-hot", gpu, rules.get("gpu_temperature_c"), CLEAR_MARGIN["temperature"]):
            add(f"node:{node['id']}:gpu-hot", "warn", f"GPU of {name} is at {round(gpu)} °C", HOT_HOLD_SECONDS,
                resolved=f"GPU of {name} is back below {rules['gpu_temperature_c']} °C")
        storage = node.get("storage") or {}
        for pool in (storage.get("pools") or []) if rules.get("pool_degraded") else ():
            if pool.get("health") in {"degraded", "failed"}:
                kind = "RAID array" if pool.get("kind") == "md" else "ZFS pool"
                detail = f" ({pool['detail']})" if pool.get("detail") else ""
                add(f"node:{node['id']}:pool:{pool.get('name')}", "problem",
                    f"{kind} {pool.get('name')} on {name} is {pool['health']}{detail}", SERVICE_HOLD_SECONDS,
                    resolved=f"{kind} {pool.get('name')} on {name} is healthy again")
        for drive in (storage.get("drives") or []) if rules.get("smart_failed") else ():
            if drive.get("smart") == "failed":
                model = f" ({drive['model']})" if drive.get("model") else ""
                add(f"node:{node['id']}:smart:{drive.get('device')}", "problem",
                    f"Drive {drive.get('device')}{model} on {name} failed its SMART health check", 0,
                    resolved=f"Drive {drive.get('device')}{model} on {name} passes its SMART health check again")
        if rules.get("undervoltage") and metrics.get("undervoltageNow") is True:
            add(f"node:{node['id']}:undervoltage", "problem", f"{name} reports under-voltage: check its power supply and cable",
                SERVICE_HOLD_SECONDS, resolved=f"{name} no longer reports under-voltage")
        if rules["ssh_logins"]:
            for session in node.get("sessions") or []:
                who = f"{session.get('user')} from {session.get('from')}"
                add(f"node:{node['id']}:session:{session.get('user')}@{session.get('from')}@{session.get('since')}@{session.get('terminal')}",
                    "warn", f"{who} is logged in to {name} (since {session.get('since')})", 0)
        failed = node.get("failedLogins24h")
        if rules["failed_logins"] and isinstance(failed, int) and failed >= rules["failed_logins"]:
            add(f"node:{node['id']}:failed-logins", "warn", f"{failed} failed SSH logins on {name} in 24 hours", 0)
        if rules["service_failed"]:
            for service in node.get("services") or []:
                if _service_failed(service):
                    verb = "is missing" if service.get("state") == "not-found" else "failed"
                    add(f"node:{node['id']}:service:{service.get('name')}", "problem", f"{service.get('name')} on {name} {verb}", SERVICE_HOLD_SECONDS,
                        resolved=f"{service.get('name')} on {name} is no longer failing")
    for url, result in (checks or {}).items():
        if rules["check_down_minutes"] and result.get("status") == "down":
            add(f"check:{url}", "problem", f"Health check {url} is down ({result.get('error') or 'failed'})", rules["check_down_minutes"] * 60,
                resolved=f"Health check {url} is no longer down")
        days = result.get("certificateDaysLeft")
        if rules["tls_expiry_days"] and isinstance(days, (int, float)) and days <= rules["tls_expiry_days"]:
            add(f"tls:{url}", "warn", f"Certificate for {url} expires in {max(0, int(days))} days", 0)
    for session in agents or ():
        name, detail = _agent_name(session, projects), session.get("detail") or ""
        if rules.get("agent_waiting_minutes") and session.get("state") == "needs-you":
            add(f"{AGENT_PREFIX}{session['id']}:waiting", "warn", f"{name} is waiting for you" + (f": {detail}" if detail else ""),
                rules["agent_waiting_minutes"] * 60, brief=f"{name} is waiting for you")
        if rules.get("agent_finished") and session.get("state") == "finished":
            add(f"{AGENT_PREFIX}{session['id']}:finished:{session.get('since')}", "info", f"{name} finished" + (f": {detail}" if detail else ""), 0,
                brief=f"{name} finished")
    for device in devices or []:
        days = _days_until(device["keyExpiry"], now) if device.get("keyExpiry") else None
        if rules["key_expiry_days"] and days is not None and days <= rules["key_expiry_days"]:
            when = "has expired" if days < 0 else f"expires in {int(days)} days"
            add(f"tailnet:{device['name']}:key", "warn", f"Tailscale key of {device['name']} {when}", 0)
    return found


def unknown(nodes):
    """Alert keys that cannot be judged this poll, as (prefix, exact keys).

    A node that missed a poll, or whose service list is stale, has not shown that its disk, services or
    sessions are fine: its alerts are carried as they are instead of being resolved and fired again.
    "Not reporting" and "host key changed" are still judged, because they are about the missing reading.
    """
    prefixes, keep = [], set()
    for node in nodes:
        ident = node["id"]
        if node.get("status") != "online":
            prefixes.append(f"node:{ident}:")
            keep |= {f"node:{ident}:down", f"node:{ident}:hostkey"}
            continue
        storage = node.get("storage")
        if storage is None or storage.get("stale"):  # no fresh storage reading this poll (or no storage reader)
            prefixes += [f"node:{ident}:pool:", f"node:{ident}:smart:"]
        else:  # a pool or drive that could not be read this time
            prefixes += [f"node:{ident}:pool:{p.get('name')}" for p in storage.get("pools") or [] if p.get("health") == "unknown"]
            prefixes += [f"node:{ident}:smart:{d.get('device')}" for d in storage.get("drives") or [] if d.get("smart") == "unknown"]
        if node.get("factsStale"):
            prefixes.append(f"node:{ident}:gpu-hot")
        if node.get("servicesStale"):
            prefixes.append(f"node:{ident}:service:")
        else:
            prefixes += [f"node:{ident}:service:{s.get('name')}" for s in node.get("services") or [] if s.get("stale")]
    return tuple(prefixes), frozenset(keep)


def _held(key, held):
    prefixes, keep = held
    return key not in keep and any(key == p or (p.endswith(":") and key.startswith(p)) for p in prefixes)


def mark_asleep(nodes, firing):
    """Mark nodes that may sleep (offline_alert false, or minutes, in the registry) and are not reporting, with no
    alert firing about it, as ``"asleep": true``: the dashboard shows them grey instead of as a problem."""
    down = {item["key"] for item in firing}
    for node in nodes:
        if (node.get("offlineAlert", True) is not True and node.get("status") in {"offline", "stale"}
                and node.get("error") not in {"host_key_changed", "password_refused", "reader_missing"}
                and f"node:{node['id']}:down" not in down):
            node["asleep"] = True
    return nodes


# ---- mutes -------------------------------------------------------------------

def mute_matches(mute, key):
    """A mute covers a key when it is about the mute's node (node:<id>:...) and matches its pattern, if it has them."""
    if mute.get("node") and not key.startswith(f"node:{mute['node']}:"):
        return False
    return not mute.get("match") or fnmatch.fnmatchcase(key, mute["match"])


def check_mute(node=None, match=None, hours=None, note=None, known_nodes=None):
    """A mute request, checked; returns (node, match, hours, note)."""
    if node in ("", None):
        node = None
    elif not isinstance(node, str) or not MUTE_NODE.fullmatch(node) or (known_nodes is not None and node not in known_nodes):
        raise AlertConfigError(f"no node {node!r}" if isinstance(node, str) else "node must be a node id")
    if match in ("", None):
        match = None
    elif not isinstance(match, str) or len(match) > 300 or not match.isprintable() or any(c.isspace() for c in match):
        raise AlertConfigError("match must be an alert key or a pattern such as \"node:nas:service:*\" (up to 300 characters, no spaces)")
    if node is None and match is None:
        raise AlertConfigError("say which alerts to mute: a node, a match pattern, or both")
    if isinstance(hours, bool) or not isinstance(hours, (int, float)) or not 0 < hours <= MUTE_MAX_HOURS:
        raise AlertConfigError(f"hours must be a number above 0 and at most {MUTE_MAX_HOURS}")
    note = "" if note is None else note
    if not isinstance(note, str) or len(note) > 200 or not note.isprintable():
        raise AlertConfigError("note must be one line of at most 200 characters")
    return node, match, float(hours), note.strip()


def _mute_scope(mute):
    return " ".join(part for part in (f"on {mute['node']}" if mute.get("node") else "",
                                      f"matching {mute['match']}" if mute.get("match") else "") if part)


def _hours(hours):
    return f"{hours:g} hour{'' if hours == 1 else 's'}"


# ---- notifications -----------------------------------------------------------

class SendRejected(OSError):
    """The target answered with an HTTP error status."""

    def __init__(self, status):
        super().__init__(f"HTTP {status}")
        self.status = status

    @property
    def permanent(self):
        """A 4xx other than 408 and 429 (a wrong token, chat ID or URL) fails the same way on another try."""
        return 400 <= self.status < 500 and self.status not in (408, 429)


class SmtpRejected(SendRejected):
    """The mail server answered with an error code; 5xx (a wrong password or address) fails the same way again."""

    def __init__(self, code):
        OSError.__init__(self, f"SMTP {code}")
        self.status = code

    @property
    def permanent(self):
        return 500 <= self.status < 600


class SmtpPartlyRefused(SmtpRejected):
    """The message went to some recipients but the server refused others. Not tried again: the rest would get it twice."""

    def __init__(self, code, refused, total):
        OSError.__init__(self, f"SMTP {code} for {refused} of {total} recipients")
        self.status = code

    @property
    def permanent(self):
        return True


def _smtp_code(refused):
    """The lowest code in smtplib's {address: (code, text)}, so a 4xx among them is tried again. Drops the addresses."""
    return min((answer[0] for answer in refused.values() if isinstance(answer, tuple) and type(answer[0]) is int), default=550)


class PasswordNotFound(OSError):
    """The email target's password file or environment variable gave nothing. Says which, never the password."""


def _post(url, body, headers):
    """One POST with a timeout; redirects are not followed."""
    parsed = urlsplit(url)
    cls = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
    connection = cls(parsed.hostname, parsed.port, timeout=SEND_TIMEOUT_SECONDS)
    try:
        path = (parsed.path or "/") + (f"?{parsed.query}" if parsed.query else "")
        connection.request("POST", path, body, {"User-Agent": "LabMon", **headers})
        status = connection.getresponse().status
        if not 200 <= status < 300:
            raise SendRejected(status)
    finally:
        connection.close()


def digest(events):
    """One event that stands for many: a summary line, the first DIGEST_LINES alerts, and every event for webhooks."""
    firing = [e for e in events if e["status"] == "firing"]
    resolved = len(events) - len(firing)
    counts = ", ".join(part for part in (f"{len(firing)} firing" if firing else "", f"{resolved} resolved" if resolved else "") if part)
    lines = [e["text"] if e["status"] == "firing" else "Resolved: " + e["text"] for e in events]
    if len(lines) > DIGEST_LINES:
        lines = lines[:DIGEST_LINES] + [f"and {len(lines) - DIGEST_LINES} more on the dashboard"]
    severity = ("problem" if any(e["severity"] == "problem" for e in firing) else "warn") if firing else "info"
    return {"status": "firing" if firing else "resolved", "severity": severity, "key": "digest", "at": events[-1]["at"],
            "hub": events[-1].get("hub", ""), "text": f"{len(events)} alerts ({counts})\n" + "\n".join(lines), "events": events}


def _clip(text, limit):
    return text if len(text) <= limit else text[:limit - 1] + "\u2026"


def _webhook_body(kind, title, line, event, firing):
    """The JSON body for a webhook in the given format."""
    if kind == "discord":  # plain text, no pings: node names must not mention @everyone
        escape = lambda text: re.sub(r"([\\*_~`|>#\[\]])", r"\\\1", text)
        return {"content": _clip(f"**{escape(title)}**\n{escape(line)}", 2000), "allowed_mentions": {"parse": []}}
    if kind == "slack":
        escape = lambda text: text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        return {"text": _clip(f"*{escape(title)}*\n{escape(line)}", 3000)}
    if kind == "gotify":
        return {"title": title, "message": line, "priority": 8 if firing and event["severity"] == "problem" else 5}
    if kind == "apprise":
        level = ("failure" if event["severity"] == "problem" else "warning") if firing else "success"
        return {"title": title, "body": line, "type": level}
    return {"title": title, **event}


def _email_password(target):
    if target.get("password_env"):
        password = os.environ.get(target["password_env"], "")
        if not password:
            raise PasswordNotFound(f"environment variable {target['password_env']} is not set")
        return password
    if target.get("password_file"):
        try:
            password = Path(target["password_file"]).expanduser().read_text(encoding="utf-8").strip("\r\n")
        except (OSError, UnicodeError):
            raise PasswordNotFound("password_file cannot be read") from None
        if not password:
            raise PasswordNotFound("password_file is empty")
        return password
    return target.get("password")


def _send_email(target, subject, body):
    """One message over SMTP, with STARTTLS or TLS that checks the server's certificate."""
    password = _email_password(target) if target.get("username") else None
    message = EmailMessage()
    message["Subject"] = _clip(" ".join(subject.split()), 200)
    message["From"] = target["from"]
    message["To"] = ", ".join(target["to"])
    message["Date"] = formatdate(localtime=True)
    message["Message-ID"] = make_msgid(domain=target["from"].rsplit("@", 1)[1])
    message.set_content(body + "\n\nSent by LabMon.\n")
    context = ssl.create_default_context()
    try:
        if target["security"] == "ssl":
            client = smtplib.SMTP_SSL(target["host"], target["port"], timeout=SEND_TIMEOUT_SECONDS, context=context)
        else:
            client = smtplib.SMTP(target["host"], target["port"], timeout=SEND_TIMEOUT_SECONDS)
        try:
            if target["security"] == "starttls":
                client.starttls(context=context)  # a server without STARTTLS fails here; nothing is sent in the clear
            if password is not None:
                client.login(target["username"], password)
            refused = client.send_message(message)
            if refused:
                raise SmtpPartlyRefused(_smtp_code(refused), len(refused), len(target["to"]))
        finally:
            try:
                client.quit()
            except (OSError, smtplib.SMTPException):
                client.close()
    except smtplib.SMTPResponseException as error:  # its text may repeat the login or addresses: keep only the code
        raise SmtpRejected(error.smtp_code) from None
    except smtplib.SMTPRecipientsRefused as error:  # every address was refused; it lists them, so keep only a code
        raise SmtpRejected(_smtp_code(error.recipients)) from None


def send(target, event):
    """Deliver one event ({"status", "severity", "text", "key", "at", "hub"}, or a digest) to one target."""
    firing = event["status"] == "firing"
    count = len(event.get("events") or ())
    title = (f"LabMon: {count} alerts" if count else "LabMon alert" if firing else "LabMon resolved") + (
        f" on {event['hub']}" if event.get("hub") else "")
    line = event["text"] if firing or count else "Resolved: " + event["text"]
    if target["type"] == "ntfy":
        headers = {"Title": title, "Priority": "high" if firing and event["severity"] == "problem" else "default",
                   "Tags": "rotating_light" if firing else "white_check_mark", "Content-Type": "text/plain; charset=utf-8"}
        if target.get("token"):
            headers["Authorization"] = "Bearer " + target["token"]
        _post(target["url"], line.encode(), headers)
    elif target["type"] == "webhook":
        body = _webhook_body(target.get("format", "json"), title, line, event, firing)
        _post(target["url"], json.dumps(body).encode(), {"Content-Type": "application/json"})
    elif target["type"] == "telegram":
        _post(f"https://api.telegram.org/bot{target['bot_token']}/sendMessage",
              json.dumps({"chat_id": target["chat_id"], "text": f"{title}\n{line}", "disable_web_page_preview": True}).encode(),
              {"Content-Type": "application/json"})
    elif target["type"] == "email":
        _send_email(target, title if count else f"{title}: {(event['text'].splitlines() or [''])[0]}", line)


def _untold(old, event):
    """``event`` as it replaces ``old``, a firing message the target has not got yet: a "(still)" repeat stays the
    first news of the alert (no "(still)"), so a later resolve still knows the target was never told."""
    if (old and old["status"] == "firing" and not old["text"].endswith(STILL)
            and event["status"] == "firing" and event["text"].endswith(STILL)):
        event = {**event, "text": event["text"][:-len(STILL)]}
        if event.get("brief", "").endswith(STILL):
            event["brief"] = event["brief"][:-len(STILL)]
    return event


def _merge(waiting, event, what="alerts waiting to be sent"):
    """Keep the newest event per alert in ``waiting``; an alert that fired and resolved before anyone was told is
    dropped altogether."""
    old = waiting.pop(event["key"], None)
    if old and old["status"] == "firing" and event["status"] == "resolved" and not old["text"].endswith(STILL):
        return  # it fired and resolved before anyone was told: nothing to say
    event = _untold(old, event)
    if len(waiting) >= MAX_PENDING:
        waiting.popitem(last=False)
        print(f"labmon: too many {what}; dropped the oldest", file=sys.stderr, flush=True)
    waiting[event["key"]] = event


def _minute_of_day(now):
    moment = time.localtime(now)
    return moment.tm_hour * 60 + moment.tm_min, moment.tm_sec


def in_quiet_hours(window, now):
    """True while ``now`` (the hub's local time) is in the (start, end) minutes of the day; the window may span midnight."""
    minute, _ = _minute_of_day(now)
    start, end = window
    return start <= minute < end if start < end else (minute >= start or minute < end)


def quiet_hours_end(window, now):
    minute, second = _minute_of_day(now)
    return now - second + ((window[1] - minute) % 1440) * 60


def wanted(target, event):
    """Whether a target's min_severity and kinds let this alert through."""
    severity = event.get("severity") if event.get("severity") in SEVERITIES else "warn"
    if SEVERITIES.index(severity) < SEVERITIES.index(target.get("min_severity", "info")):
        return False
    return not target.get("kinds") or event["key"].split(":", 1)[0] in target["kinds"]


def shaped(target, event):
    """The event as this target gets it: without LabMon's own fields, and without agent detail if it asked."""
    out = {k: v for k, v in event.items() if k not in ("brief", "muted")}
    if target.get("agent_detail") is False and event.get("brief"):
        out["text"] = event["brief"]
    return out


class Notifier:
    """Sends events from a background thread, so a slow target never delays a poll.

    Waiting events are kept one per alert: a newer event for the same alert replaces the older one, and an alert that
    fired and resolved before its message went out is not sent at all. Many events at once become one digest. So a
    storm (a switch failing, the hub's uplink coming back) neither floods the phone nor leaves it believing nodes
    are down that are back.

    A target that fails (the network is often down just when an alert fires) gets the same events again after
    RETRY_SECONDS, merged with anything newer for it in the same way, unless it answered with an error that another
    try would not fix (a wrong token). If an alert resolves while its firing message is still waiting, or after it
    was given up on, that target gets only the resolve, which says the alert was not sent. Waiting messages are kept
    in memory only: a hub restart drops them.

    Each target gets only the alerts its min_severity and kinds let through. During its quiet hours, its messages
    are held, merged the same way, and sent together when the quiet hours end (also in memory only); retries that
    fall due then are held too.

    An alert that stops mattering before its message went out is withdrawn (withdraw()): an agent you answered, or
    an alert that resolved while muted. Its waiting, held and retried messages are dropped, and nothing is sent. A
    firing message that is held or retried is also dropped while its alert is muted (``mute_check``); if it was the
    first news of the alert, the alert counts as never told (``untold``), so it is sent when the mute ends if it
    still holds, and nothing is sent if it cleared meanwhile."""

    def __init__(self, targets, sender=send, batch_seconds=BATCH_SECONDS):
        self.targets, self.sender, self.batch_seconds = tuple(targets), sender, batch_seconds
        self.pending = OrderedDict()  # key -> the latest event not sent yet, oldest first
        self.ready = threading.Condition()
        self.thread = None
        self.last_delivery = None  # {"at", "ok", "error", "retrying"} for LabMon's own health page; never the URL or token
        # Per target, used only by the sending thread: key -> (event, failed tries, when to try again) ...
        self.retrying = [OrderedDict() for _ in self.targets]
        # ... and the alerts whose firing message it never got (given up), as an ordered set.
        self.unsent = [OrderedDict() for _ in self.targets]
        self.held = [OrderedDict() for _ in self.targets]  # quiet hours: key -> event, sent when they end
        self.withdrawn = set()  # keys to drop from every queue; filled by withdraw(), emptied by the sending thread
        self.mute_check = None  # () -> function(key) -> bool, whether an alert is muted now; set by AlertEngine
        self.untold = None  # function(key): a first firing message was dropped while muted; set by AlertEngine

    def notify(self, event):
        if not self.targets:
            return
        if self.thread is None:
            self.thread = threading.Thread(target=self._run, daemon=True, name="alert-notifier")
            self.thread.start()
        with self.ready:
            self._queue(event)
            self.ready.notify()

    def _queue(self, event):
        _merge(self.pending, event)

    def withdraw(self, key):
        """Drop every message still waiting for this alert (pending, held for quiet hours, or to be retried); send
        nothing. A newer event for the same alert, notified after this, is sent as usual."""
        if not self.targets:
            return
        with self.ready:
            self.pending.pop(key, None)
            self.withdrawn.add(key)

    def _purge(self):
        """Apply withdraw() on the sending thread, which alone owns the per-target queues."""
        with self.ready:
            keys, self.withdrawn = self.withdrawn, set()
        for key in keys:
            for queue in (*self.retrying, *self.held, *self.unsent):
                queue.pop(key, None)

    def _muted(self):
        """A function telling whether an alert is muted now; never muted when that cannot be read."""
        try:
            return self.mute_check() if self.mute_check else None
        except Exception as error:  # the database may be busy: send rather than lose the message
            print(f"labmon: could not read alert mutes ({type(error).__name__})", file=sys.stderr, flush=True)
            return None

    def _not_told(self, index, key):
        """A first firing message for this target was dropped because its alert is muted."""
        unsent = self.unsent[index]  # if the alert is not marked untold below, a later resolve says it was not sent
        unsent[key] = True
        while len(unsent) > MAX_PENDING:
            unsent.popitem(last=False)
        try:
            if self.untold:
                self.untold(key)
        except Exception as error:  # the database may be busy
            print(f"labmon: could not mark a muted alert as not sent ({type(error).__name__})", file=sys.stderr, flush=True)

    def next_retry(self, now=None):
        """When the earliest failed message is due again, or the earliest held message can go out; or None."""
        now = time.time() if now is None else now
        # Held messages go out when their quiet hours end, or now if the end has passed (the hub slept through it,
        # or a slow send made this thread late).
        ends = [quiet_hours_end(target["quiet_hours"], now) if target.get("quiet_hours") and in_quiet_hours(target["quiet_hours"], now)
                else now for target, held in zip(self.targets, self.held) if held]
        return min([due for queue in self.retrying for _, _, due in queue.values()] + ends, default=None)

    def _route(self, index, batch, now):
        """This target's part of the batch: the alerts it wants, shaped for it, held back during its quiet hours."""
        target, held = self.targets[index], self.held[index]
        events = [shaped(target, event) for event in batch if wanted(target, event)]
        quiet = target.get("quiet_hours")
        if not held and not (quiet and in_quiet_hours(quiet, now)):
            return events
        for event in events:
            _merge(held, event, f"alerts held for {target['type']} during its quiet hours")
        if quiet and in_quiet_hours(quiet, now):
            return []
        events = list(held.values())
        held.clear()
        return events

    def take(self, wait=True):
        """Every waiting event, as one batch (blocks until there is one, or a retry is due)."""
        with self.ready:
            while wait and not self.pending:
                due = self.next_retry()
                if due is not None and due <= time.time():
                    break
                # In slices: a monotonic wait does not count time the hub spent suspended, so a long wait would end late.
                self.ready.wait(None if due is None else max(0, min(MAX_WAIT_SECONDS, due - time.time())))
        if wait and self.batch_seconds and self.pending:
            time.sleep(self.batch_seconds)  # let the rest of this poll's events arrive
        with self.ready:
            batch = list(self.pending.values())
            self.pending.clear()
        return batch

    def _for_target(self, index, batch, now):
        """This target's events: its waiting retries, then the new ones. Retries that are not due yet go only along
        with new events, and a failure then does not count against them. Returns [(event, failed tries, due)], where
        due is None for an event whose try counts."""
        queue, unsent = self.retrying[index], self.unsent[index]
        merged = OrderedDict()
        for key, (event, tries, due) in list(queue.items()):
            if due <= now or batch:
                del queue[key]
                merged[key] = (event, tries, None if due <= now else due)
        for event in batch:
            old = merged.pop(event["key"], (None,))[0]
            event = _untold(old, event)
            if event["status"] == "resolved":
                # A resolve replaces a firing message this target never got: no "firing" after "resolved".
                missed = old is not None and old["status"] == "firing" and not old["text"].endswith("(still)")
                if unsent.pop(event["key"], None) is not None or missed:
                    event = {**event, "text": event["text"] + NOT_SENT}
            merged[event["key"]] = (event, 0, None)
        return list(merged.values())

    def _failed(self, index, event, tries, now, due=None, retry=True):
        """Keep an event the target did not take for another try, or give up on it."""
        target, queue = self.targets[index], self.retrying[index]
        if due is not None and retry:  # it only went along with newer events: its own next try stays as it was
            queue[event["key"]] = (event, tries, due)
            return
        tries += 1
        if not retry or tries > len(RETRY_SECONDS):
            print(f"labmon: gave up on an alert to {target['type']} after {tries} tr{'y' if tries == 1 else 'ies'}",
                  file=sys.stderr, flush=True)
            if event["status"] == "firing" and not event["text"].endswith("(still)"):
                unsent = self.unsent[index]
                unsent[event["key"]] = True
                while len(unsent) > MAX_PENDING:
                    unsent.popitem(last=False)
            return
        if len(queue) >= MAX_PENDING:
            queue.popitem(last=False)
            print(f"labmon: too many alerts waiting to be sent to {target['type']}; dropped the oldest", file=sys.stderr, flush=True)
        queue[event["key"]] = (event, tries, now + RETRY_SECONDS[tries - 1])

    def deliver(self, batch, now=None):
        """Send new events and the retries that are due to every target; failures wait for their next try."""
        now = time.time() if now is None else now
        failed, attempted = [], False
        self._purge()
        muted = self._muted()
        for index, target in enumerate(self.targets):
            quiet = target.get("quiet_hours")
            if quiet and in_quiet_hours(quiet, now):  # a retry does not ring the phone in quiet hours either
                held, what = self.held[index], f"alerts held for {target['type']} during its quiet hours"
                for key, (event, _, due) in list(self.retrying[index].items()):
                    if due <= now:
                        del self.retrying[index][key]
                        # The retry is older than anything held for its alert: it goes under it, so a held resolve
                        # still drops a firing message the target never got.
                        newer = held.pop(key, None)
                        _merge(held, event, what)
                        if newer is not None:
                            _merge(held, newer, what)
            items = self._for_target(index, self._route(index, batch, now), now)
            if muted:  # muted after it was held or queued for a retry: not sent while the mute lasts
                kept = []
                for item in items:
                    event = item[0]
                    if event["status"] != "firing" or not muted(event["key"]):
                        kept.append(item)
                    elif not event["text"].endswith(STILL):  # the target was never told: say it when the mute ends
                        self._not_told(index, event["key"])
                items = kept
            if not items:
                continue
            attempted = True
            tries = {event["key"]: (count, due) for event, count, due in items}
            events = [event for event, _, _ in items]
            for message in [digest(events)] if len(events) >= DIGEST_AT else events:
                parts = message["events"] if message.get("key") == "digest" else [message]
                try:
                    self.sender(target, message)
                except Exception as error:  # never log the URL or token
                    reason = str(error) if isinstance(error, SendRejected) else type(error).__name__
                    retry = not (isinstance(error, SendRejected) and error.permanent)
                    failed.append(f"{target['type']}: {reason}")
                    print(f"labmon: alert to {target['type']} failed: {reason}", file=sys.stderr, flush=True)
                    for event in parts:
                        count, due = tries[event["key"]]
                        self._failed(index, event, count, now, due, retry)
                else:
                    for event in parts:
                        self.unsent[index].pop(event["key"], None)  # a later "(still)" did get through
        if attempted:
            self.last_delivery = {"at": now, "ok": not failed, "error": "; ".join(failed),
                                  "retrying": sum(len(queue) for queue in self.retrying)}

    def _run(self):
        while True:
            self.deliver(self.take())

    def test(self, hub=""):
        """Send a test message to every target now; returns one result per target."""
        event = {"status": "firing", "severity": "warn", "text": "Test alert from LabMon. Notifications work.",
                 "key": "test", "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "hub": hub}
        results = []
        for target, shown in zip(self.targets, describe_targets(AlertConfig(targets=self.targets))):
            try:
                self.sender(target, event)
                results.append({**shown, "ok": True})
            except Exception as error:
                safe = isinstance(error, (SendRejected, PasswordNotFound))  # their text holds no URL, token or password
                results.append({**shown, "ok": False, "error": type(error).__name__ + (f": {error}" if safe else "")})
        return results


# ---- state -------------------------------------------------------------------

def _iso(value):
    return dt.datetime.fromtimestamp(value, dt.timezone.utc).isoformat(timespec="seconds") if value is not None else None


def _activity_digest(lines):
    """One activity line for a storm of alerts, instead of one line each."""
    resolved = sum(1 for line in lines if line.startswith("Resolved: "))
    counts = ", ".join(part for part in (f"{len(lines) - resolved} fired" if len(lines) > resolved else "",
                                         f"{resolved} resolved" if resolved else "") if part)
    shown = "; ".join(lines[:5]) + (f"; and {len(lines) - 5} more (see the alert list)" if len(lines) > 5 else "")
    return f"{len(lines)} alerts at once ({counts}): {shown}"


class AlertStore:
    """Alert state and mutes in the tracker's SQLite file.

    A mute keeps the messages of the alerts it covers back until it ends: they still fire, resolve and show on the
    dashboard (marked muted), but no target is told. An alert that fired while muted and still holds when the mute
    ends is sent then; one that resolved meanwhile is not sent at all."""

    def __init__(self, tracker):
        self.tracker = tracker
        with tracker.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS alerts (key TEXT PRIMARY KEY, severity TEXT NOT NULL, text TEXT NOT NULL,
                    first_seen REAL NOT NULL, fired_at REAL, resolved_at REAL, last_notified REAL);
                CREATE INDEX IF NOT EXISTS alerts_resolved_idx ON alerts(resolved_at);
                CREATE TABLE IF NOT EXISTS alert_mutes (id TEXT PRIMARY KEY, node TEXT, match TEXT, until REAL NOT NULL,
                    note TEXT NOT NULL DEFAULT '', author TEXT, created REAL NOT NULL);
                -- What to say when an open alert clears. A table of its own, so the alerts table keeps the columns
                -- that earlier releases write (a downgrade keeps working).
                CREATE TABLE IF NOT EXISTS alert_resolve_texts (key TEXT PRIMARY KEY, text TEXT NOT NULL);
            """)

    def evaluate(self, found, now, repeat_hours=0, keep_days=30, held=((), frozenset()), restart_holds=False, muted=None,
                 withdraw=None):
        """Advance every alert one step; returns the events to announce. Keys in ``held`` (see unknown())
        could not be judged this poll and keep their state. ``restart_holds``: the hub was not watching for a while
        (asleep, paused, restarted), so a pending alert's hold starts again now instead of counting that time.
        ``muted(key)``: the key is muted now; its events are returned with "muted": True and are not to be sent.
        ``withdraw(key)``: called for an alert whose earlier messages must not go out any more (an agent you
        answered, or an alert that resolved while muted or before anyone was told)."""
        muted = muted or (lambda key: False)
        withdraw = withdraw or (lambda key: None)
        events, logged = [], []
        with self.tracker.connection(True) as db:
            if restart_holds:
                db.execute("UPDATE alerts SET first_seen=? WHERE fired_at IS NULL AND resolved_at IS NULL", (now,))
            rows = {r[0]: r for r in db.execute("SELECT key, severity, text, first_seen, fired_at, resolved_at, last_notified FROM alerts")}
            resolve_texts = dict(db.execute("SELECT key, text FROM alert_resolve_texts"))
            for key, condition in found.items():
                row = rows.get(key)
                if row is None or row[5] is not None:  # new, or came back after resolving
                    db.execute("INSERT OR REPLACE INTO alerts VALUES (?,?,?,?,NULL,NULL,NULL)", (key, condition["severity"], condition["text"], now))
                    if not condition.get("resolved") and key in resolve_texts:  # from the last time it resolved
                        db.execute("DELETE FROM alert_resolve_texts WHERE key=?", (key,))
                        resolve_texts.pop(key)
                    row = (key, condition["severity"], condition["text"], now, None, None, None)
                else:
                    db.execute("UPDATE alerts SET text=?, severity=? WHERE key=?", (condition["text"], condition["severity"], key))
                if condition.get("resolved") and resolve_texts.get(key) != condition["resolved"]:
                    db.execute("INSERT OR REPLACE INTO alert_resolve_texts VALUES (?,?)", (key, condition["resolved"]))
                fired, notified, quiet = row[4], row[6], muted(key)
                event = {"status": "firing", "severity": condition["severity"], "text": condition["text"], "key": key, "at": _iso(now)}
                if condition.get("brief"):
                    event["brief"] = condition["brief"]
                if fired is None and now - row[3] >= condition["hold"]:
                    # Fired while muted: last_notified stays empty, so it is sent once the mute ends if it still holds.
                    db.execute("UPDATE alerts SET fired_at=?, last_notified=? WHERE key=?", (now, None if quiet else now, key))
                    events.append({**event, "muted": True} if quiet else event)
                    if not key.startswith(AGENT_PREFIX):
                        logged.append("Alert: " + condition["text"] + (" (muted)" if quiet else ""))
                elif fired is not None and notified is None and not quiet:  # its mute ended and it still holds
                    db.execute("UPDATE alerts SET last_notified=? WHERE key=?", (now, key))
                    events.append(event)
                elif fired is not None and notified is not None and not quiet and repeat_hours and now - notified >= repeat_hours * 3600:
                    db.execute("UPDATE alerts SET last_notified=? WHERE key=?", (now, key))
                    still = {**event, "text": condition["text"] + STILL}
                    if condition.get("brief"):
                        still["brief"] = condition["brief"] + STILL
                    events.append(still)
            for key, row in rows.items():
                if key in found or row[5] is not None or _held(key, held):
                    continue
                if row[4] is None:
                    db.execute("DELETE FROM alerts WHERE key=?", (key,))  # cleared before it fired
                elif key.startswith(AGENT_PREFIX):  # you answered or moved on: nothing to announce
                    db.execute("DELETE FROM alerts WHERE key=?", (key,))
                    withdraw(key)  # and a "waiting for you" message held for quiet hours is no longer news
                else:
                    text = resolve_texts.get(key) or row[2]
                    # The row keeps what was wrong (for the alert list and agents looking back); the resolve text
                    # stays beside it in alert_resolve_texts.
                    db.execute("UPDATE alerts SET resolved_at=? WHERE key=?", (now, key))
                    event = {"status": "resolved", "severity": row[1], "text": text, "key": key, "at": _iso(now)}
                    # Nobody is told about the end of an alert they were never told about, or while it is muted; a
                    # firing message still held or retried for it is dropped.
                    if row[6] is None or muted(key):
                        events.append({**event, "muted": True})
                        withdraw(key)
                    else:
                        events.append(event)
                    logged.append("Resolved: " + text)
            if len(logged) >= DIGEST_AT:  # a storm: one line in the activity feed, not one per alert
                self.tracker._activity(db, None, "alert", _activity_digest(logged))
            else:
                for line in logged:
                    self.tracker._activity(db, None, "alert", line)
            db.execute("DELETE FROM alerts WHERE resolved_at IS NOT NULL AND resolved_at < ?", (now - keep_days * 86400,))
            db.execute("DELETE FROM alert_resolve_texts WHERE key NOT IN (SELECT key FROM alerts)")
            db.execute("DELETE FROM alert_mutes WHERE until <= ?", (now,))
        return events

    def untold(self, key):
        """A firing message about this alert was dropped while it was muted: it counts as never told, so it is sent
        when its mute ends if it still holds (as for an alert that fired while muted)."""
        with self.tracker.connection(True) as db:
            db.execute("UPDATE alerts SET last_notified=NULL WHERE key=? AND fired_at IS NOT NULL AND resolved_at IS NULL", (key,))

    def active_keys(self):
        """Alerts that have fired and not resolved (not the ones still waiting to fire)."""
        with self.tracker.connection() as db:
            return frozenset(row[0] for row in db.execute("SELECT key FROM alerts WHERE fired_at IS NOT NULL AND resolved_at IS NULL"))

    # ---- mutes ----

    def mutes(self, now=None):
        """The mutes in effect, the soonest to end first."""
        now = self.tracker.clock() if now is None else now
        with self.tracker.connection() as db:
            rows = db.execute("SELECT id, node, match, until, note, author, created FROM alert_mutes WHERE until > ? ORDER BY until, id", (now,)).fetchall()
        return [{"id": r[0], "node": r[1], "match": r[2], "until": _iso(r[3]), "note": r[4], "author": r[5], "createdAt": _iso(r[6])} for r in rows]

    def muted(self, now=None):
        """A function telling whether an alert key is muted now."""
        mutes = self.mutes(now)
        return lambda key: any(mute_matches(mute, key) for mute in mutes)

    def add_mute(self, node=None, match=None, hours=None, note=None, author=None, known_nodes=None, now=None):
        """Mute the alerts of a node and/or a key pattern (shell-style: * and ?) for some hours."""
        node, match, hours, note = check_mute(node, match, hours, note, known_nodes)
        now = self.tracker.clock() if now is None else now
        if len(self.mutes(now)) >= MAX_MUTES:
            raise AlertConfigError(f"at most {MAX_MUTES} mutes at once; remove one first")
        mute = {"id": uuid.uuid4().hex[:12], "node": node, "match": match}
        with self.tracker.connection(True) as db:
            db.execute("INSERT INTO alert_mutes VALUES (?,?,?,?,?,?,?)", (mute["id"], node, match, now + hours * 3600, note, author, now))
            self.tracker._activity(db, None, "alert", f"Muted alerts {_mute_scope(mute)} for {_hours(hours)}"
                                   + (f": {note}" if note else "") + (f" (by {author})" if author else ""))
        return next(m for m in self.mutes(now) if m["id"] == mute["id"])

    def remove_mute(self, ident, author=None):
        """End a mute now; False if there is no such mute."""
        with self.tracker.connection(True) as db:
            row = db.execute("SELECT node, match FROM alert_mutes WHERE id=?", (str(ident),)).fetchone()
            if row is None:
                return False
            db.execute("DELETE FROM alert_mutes WHERE id=?", (str(ident),))
            self.tracker._activity(db, None, "alert", f"Unmuted alerts {_mute_scope({'node': row[0], 'match': row[1]})}"
                                   + (f" (by {author})" if author else ""))
        return True

    def listing(self, limit=RECENT_LIMIT):
        mutes = self.mutes()
        with self.tracker.connection() as db:
            rows = db.execute("SELECT key, severity, text, first_seen, fired_at, resolved_at FROM alerts "
                              "ORDER BY COALESCE(resolved_at, fired_at, first_seen) DESC").fetchall()
            resolve_texts = dict(db.execute("SELECT key, text FROM alert_resolve_texts"))
        firing, pending, resolved = [], [], []
        for key, severity, text, first, fired, done in rows:
            item = {"key": key, "severity": severity, "text": text, "since": _iso(first), "firedAt": _iso(fired), "resolvedAt": _iso(done)}
            if done is not None and resolve_texts.get(key):
                item["resolvedText"] = resolve_texts[key]
            if done is None and any(mute_matches(mute, key) for mute in mutes):
                item["muted"] = True
            (resolved if done is not None else firing if fired is not None else pending).append(item)
        return {"firing": firing, "pending": pending, "resolved": resolved[:limit], "mutes": mutes}


class AlertEngine:
    """Ties the rules, the state and the notifier together for the hub."""

    def __init__(self, config, tracker, notifier=None, hub=""):
        self.config, self.hub = config, hub
        self.store = AlertStore(tracker)
        self.notifier = notifier or Notifier(config.targets)
        if getattr(self.notifier, "mute_check", False) is None:
            self.notifier.mute_check = self.store.muted
        if getattr(self.notifier, "untold", False) is None:
            self.notifier.untold = self.store.untold
        self.last_step, self.usual_interval = None, None

    def _watching_gap(self, now):
        """True on the first step, and after a gap much longer than the usual interval between steps."""
        last, self.last_step = self.last_step, now
        if last is None:
            return True
        interval = now - last
        if self.usual_interval is not None and interval > max(GAP_MIN_SECONDS, GAP_FACTOR * self.usual_interval):
            return True
        self.usual_interval = interval if self.usual_interval is None else 0.8 * self.usual_interval + 0.2 * interval
        return False

    def step(self, nodes, checks, devices, now=None, agents=(), projects=None):
        now = time.time() if now is None else now
        if not self.config.enabled:
            self.last_step = None  # holds start afresh when alerts are turned back on
            return []
        found = conditions(self.config.rules, nodes, checks, devices, now, agents=agents, projects=projects,
                           active=self.store.active_keys())
        events = self.store.evaluate(found, now, self.config.repeat_hours, held=unknown(nodes),
                                     restart_holds=self._watching_gap(now), muted=self.store.muted(now),
                                     withdraw=getattr(self.notifier, "withdraw", None))
        for event in events:
            if not event.get("muted"):
                self.notifier.notify({**event, "hub": self.hub})
        return events
