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
      "notify": [{"type": "ntfy", "url": "https://ntfy.sh/your-topic"},
                 {"type": "webhook", "url": "https://example.com/hook"},
                 {"type": "webhook", "format": "discord", "url": "https://discord.com/api/webhooks/..."},
                 {"type": "telegram", "bot_token": "123:ABC...", "chat_id": "42"},
                 {"type": "email", "host": "smtp.example.com", "username": "me@example.com",
                  "password_file": "~/.config/labmon/smtp-password", "to": "me@example.com"}]
    }

A rule set to null (or false) is off. Notification targets hold secrets
(topic URLs, bot tokens, an SMTP password): keep the config file private (mode
0600), or keep the SMTP password in its own file or an environment variable.
They are never logged or shown in the dashboard.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import datetime as dt
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
import http.client
import ipaddress
from collections import OrderedDict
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
# Keys that every type of target takes; each type adds its own.
COMMON_TARGET_KEYS = ("type",)
RECENT_LIMIT = 50
# Notifications: this many events or more at once (a switch or the hub's uplink failing) go out as one digest.
DIGEST_AT = 4
DIGEST_LINES = 12
BATCH_SECONDS = 1.0  # wait this long after the first event, so one poll's events travel together
MAX_PENDING = 1000
# A message a target did not take is tried again after these waits (10 minutes in all), then given up. Each target
# keeps its own queue, so one that is down neither delays the others nor gets their messages twice.
RETRY_SECONDS = (30, 90, 180, 300)
NOT_SENT = " (its alert could not be sent when it fired)"
# A gap between evaluations this much longer than usual (the hub slept or was paused) restarts the pending holds.
GAP_FACTOR, GAP_MIN_SECONDS = 3, 120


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


def parse_alerts(value):
    """Validate the config's "alerts" object; None means the defaults."""
    if value is None:
        return AlertConfig()
    if not isinstance(value, dict) or set(value) - {"enabled", "rules", "repeat_hours", "notify"}:
        raise AlertConfigError("alerts may contain enabled, rules, repeat_hours and notify")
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
    checked = []
    for index, target in enumerate(targets):
        where = f"alerts.notify[{index}]"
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


def conditions(rules, nodes, checks, devices, now, agents=(), projects=None):
    """{key: {"severity", "text", "hold"}} for everything that is wrong right now."""
    found = {}

    def add(key, severity, text, hold):
        found[key] = {"severity": severity, "text": text, "hold": hold}
    for node in nodes:
        name, metrics = node.get("name") or node["id"], node.get("metrics") or {}
        if node.get("error") == "host_key_changed":
            # Never wait: a changed host key may be an attack, and the hub has stopped reading the node.
            add(f"node:{node['id']}:hostkey", "problem", f"SSH host key of {name} changed; LabMon stopped reading it", 0)
        elif rules["node_offline_minutes"] and node.get("status") in {"offline", "stale"}:
            missing = node.get("error") == "reader_missing"
            add(f"node:{node['id']}:down", "problem", f"{name} is not reporting" + (
                ": its reader is missing (rebooted?) - run ssh-add again" if missing else ""), rules["node_offline_minutes"] * 60)
        if node.get("status") != "online":
            continue
        memory = metrics.get("memoryPercent")
        for key, label, disk in _disks(node) if rules["disk_percent"] else ():
            if isinstance(disk, (int, float)) and disk >= rules["disk_percent"]:
                add(key, "problem", f"{label} on {name} is {round(disk)}% full", RESOURCE_HOLD_SECONDS)
        if rules["memory_percent"] and isinstance(memory, (int, float)) and memory >= rules["memory_percent"]:
            add(f"node:{node['id']}:memory", "warn", f"Memory on {name} is {round(memory)}% used", RESOURCE_HOLD_SECONDS)
        temperature, events, freq, cpu = (metrics.get("temperatureC"), metrics.get("throttleEvents"),
                                          metrics.get("cpuFreqPercent"), metrics.get("cpuPercent"))
        hot = isinstance(temperature, (int, float)) and rules["temperature_c"] and temperature >= rules["temperature_c"]
        if hot:
            add(f"node:{node['id']}:hot", "warn", f"CPU of {name} is at {round(temperature)} °C", HOT_HOLD_SECONDS)
        if rules["throttling"]:
            limit = metrics.get("cpuSpeedLimitPercent")
            if isinstance(events, (int, float)) and events > 0:
                seconds = metrics.get("throttledSeconds")
                detail = f"{int(events)} time{'' if int(events) == 1 else 's'}" + (f", {seconds:.1f} s" if isinstance(seconds, (int, float)) and seconds else "")
                add(f"node:{node['id']}:throttle", "warn", f"{name} is thermal throttling ({detail} in the last poll)", THROTTLE_HOLD_SECONDS)
            elif isinstance(limit, (int, float)) and limit < 100:
                add(f"node:{node['id']}:throttle", "warn", f"{name} is limited to {int(limit)}% CPU speed by heat", THROTTLE_HOLD_SECONDS)
            elif metrics.get("throttledNow") is True:
                add(f"node:{node['id']}:throttle", "warn", f"{name} is throttled by its firmware (heat or power)", THROTTLE_HOLD_SECONDS)
            elif (hot and isinstance(freq, (int, float)) and freq < LIKELY_THROTTLE_FREQ_PERCENT
                  and isinstance(cpu, (int, float)) and cpu >= 50 and metrics.get("throttleCount") is None):
                add(f"node:{node['id']}:throttle", "warn",
                    f"{name} is likely thermal throttling ({round(temperature)} °C, CPU clock at {round(freq)}% under load)", THROTTLE_HOLD_SECONDS)
        gpu = metrics.get("gpuTemperatureC")
        if rules.get("gpu_temperature_c") and isinstance(gpu, (int, float)) and gpu >= rules["gpu_temperature_c"]:
            add(f"node:{node['id']}:gpu-hot", "warn", f"GPU of {name} is at {round(gpu)} °C", HOT_HOLD_SECONDS)
        storage = node.get("storage") or {}
        for pool in (storage.get("pools") or []) if rules.get("pool_degraded") else ():
            if pool.get("health") in {"degraded", "failed"}:
                kind = "RAID array" if pool.get("kind") == "md" else "ZFS pool"
                detail = f" ({pool['detail']})" if pool.get("detail") else ""
                add(f"node:{node['id']}:pool:{pool.get('name')}", "problem",
                    f"{kind} {pool.get('name')} on {name} is {pool['health']}{detail}", SERVICE_HOLD_SECONDS)
        for drive in (storage.get("drives") or []) if rules.get("smart_failed") else ():
            if drive.get("smart") == "failed":
                model = f" ({drive['model']})" if drive.get("model") else ""
                add(f"node:{node['id']}:smart:{drive.get('device')}", "problem",
                    f"Drive {drive.get('device')}{model} on {name} failed its SMART health check", 0)
        if rules.get("undervoltage") and metrics.get("undervoltageNow") is True:
            add(f"node:{node['id']}:undervoltage", "problem", f"{name} reports under-voltage: check its power supply and cable",
                SERVICE_HOLD_SECONDS)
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
                    add(f"node:{node['id']}:service:{service.get('name')}", "problem", f"{service.get('name')} on {name} {verb}", SERVICE_HOLD_SECONDS)
    for url, result in (checks or {}).items():
        if rules["check_down_minutes"] and result.get("status") == "down":
            add(f"check:{url}", "problem", f"Health check {url} is down ({result.get('error') or 'failed'})", rules["check_down_minutes"] * 60)
        days = result.get("certificateDaysLeft")
        if rules["tls_expiry_days"] and isinstance(days, (int, float)) and days <= rules["tls_expiry_days"]:
            add(f"tls:{url}", "warn", f"Certificate for {url} expires in {max(0, int(days))} days", 0)
    for session in agents or ():
        name, detail = _agent_name(session, projects), session.get("detail") or ""
        if rules.get("agent_waiting_minutes") and session.get("state") == "needs-you":
            add(f"{AGENT_PREFIX}{session['id']}:waiting", "warn", f"{name} is waiting for you" + (f": {detail}" if detail else ""),
                rules["agent_waiting_minutes"] * 60)
        if rules.get("agent_finished") and session.get("state") == "finished":
            add(f"{AGENT_PREFIX}{session['id']}:finished:{session.get('since')}", "info", f"{name} finished" + (f": {detail}" if detail else ""), 0)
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
    in memory only: a hub restart drops them."""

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
        waiting = self.pending.pop(event["key"], None)
        if waiting and waiting["status"] == "firing" and event["status"] == "resolved" and not waiting["text"].endswith("(still)"):
            return  # it fired and resolved before anyone was told: nothing to say
        if len(self.pending) >= MAX_PENDING:
            self.pending.popitem(last=False)
            print("labmon: too many alerts waiting to be sent; dropped the oldest", file=sys.stderr, flush=True)
        self.pending[event["key"]] = event

    def next_retry(self):
        """When the earliest failed message is due again, or None."""
        return min((due for queue in self.retrying for _, _, due in queue.values()), default=None)

    def take(self, wait=True):
        """Every waiting event, as one batch (blocks until there is one, or a retry is due)."""
        with self.ready:
            while wait and not self.pending:
                due = self.next_retry()
                if due is not None and due <= time.time():
                    break
                self.ready.wait(None if due is None else due - time.time())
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
        for index, target in enumerate(self.targets):
            items = self._for_target(index, batch, now)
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


class AlertStore:
    """Alert state in the tracker's SQLite file."""

    def __init__(self, tracker):
        self.tracker = tracker
        with tracker.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS alerts (key TEXT PRIMARY KEY, severity TEXT NOT NULL, text TEXT NOT NULL,
                    first_seen REAL NOT NULL, fired_at REAL, resolved_at REAL, last_notified REAL);
                CREATE INDEX IF NOT EXISTS alerts_resolved_idx ON alerts(resolved_at);
            """)

    def evaluate(self, found, now, repeat_hours=0, keep_days=30, held=((), frozenset()), restart_holds=False):
        """Advance every alert one step; returns the events to announce. Keys in ``held`` (see unknown())
        could not be judged this poll and keep their state. ``restart_holds``: the hub was not watching for a while
        (asleep, paused, restarted), so a pending alert's hold starts again now instead of counting that time."""
        events = []
        with self.tracker.connection(True) as db:
            if restart_holds:
                db.execute("UPDATE alerts SET first_seen=? WHERE fired_at IS NULL AND resolved_at IS NULL", (now,))
            rows = {r[0]: r for r in db.execute("SELECT key, severity, text, first_seen, fired_at, resolved_at, last_notified FROM alerts")}
            for key, condition in found.items():
                row = rows.get(key)
                if row is None or row[5] is not None:  # new, or came back after resolving
                    db.execute("INSERT OR REPLACE INTO alerts VALUES (?,?,?,?,NULL,NULL,NULL)", (key, condition["severity"], condition["text"], now))
                    row = (key, condition["severity"], condition["text"], now, None, None, None)
                else:
                    db.execute("UPDATE alerts SET text=?, severity=? WHERE key=?", (condition["text"], condition["severity"], key))
                fired, notified = row[4], row[6]
                if fired is None and now - row[3] >= condition["hold"]:
                    db.execute("UPDATE alerts SET fired_at=?, last_notified=? WHERE key=?", (now, now, key))
                    events.append({"status": "firing", "severity": condition["severity"], "text": condition["text"], "key": key, "at": _iso(now)})
                    if not key.startswith(AGENT_PREFIX):
                        self.tracker._activity(db, None, "alert", "Alert: " + condition["text"])
                elif fired is not None and repeat_hours and now - (notified or fired) >= repeat_hours * 3600:
                    db.execute("UPDATE alerts SET last_notified=? WHERE key=?", (now, key))
                    events.append({"status": "firing", "severity": condition["severity"], "text": condition["text"] + " (still)", "key": key, "at": _iso(now)})
            for key, row in rows.items():
                if key in found or row[5] is not None or _held(key, held):
                    continue
                if row[4] is None:
                    db.execute("DELETE FROM alerts WHERE key=?", (key,))  # cleared before it fired
                elif key.startswith(AGENT_PREFIX):  # you answered or moved on: nothing to announce
                    db.execute("DELETE FROM alerts WHERE key=?", (key,))
                else:
                    db.execute("UPDATE alerts SET resolved_at=? WHERE key=?", (now, key))
                    events.append({"status": "resolved", "severity": row[1], "text": row[2], "key": key, "at": _iso(now)})
                    self.tracker._activity(db, None, "alert", "Resolved: " + row[2])
            db.execute("DELETE FROM alerts WHERE resolved_at IS NOT NULL AND resolved_at < ?", (now - keep_days * 86400,))
        return events

    def listing(self, limit=RECENT_LIMIT):
        with self.tracker.connection() as db:
            rows = db.execute("SELECT key, severity, text, first_seen, fired_at, resolved_at FROM alerts "
                              "ORDER BY COALESCE(resolved_at, fired_at, first_seen) DESC").fetchall()
        firing, pending, resolved = [], [], []
        for key, severity, text, first, fired, done in rows:
            item = {"key": key, "severity": severity, "text": text, "since": _iso(first), "firedAt": _iso(fired), "resolvedAt": _iso(done)}
            (resolved if done is not None else firing if fired is not None else pending).append(item)
        return {"firing": firing, "pending": pending, "resolved": resolved[:limit]}


class AlertEngine:
    """Ties the rules, the state and the notifier together for the hub."""

    def __init__(self, config, tracker, notifier=None, hub=""):
        self.config, self.hub = config, hub
        self.store = AlertStore(tracker)
        self.notifier = notifier or Notifier(config.targets)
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
        found = conditions(self.config.rules, nodes, checks, devices, now, agents=agents, projects=projects)
        events = self.store.evaluate(found, now, self.config.repeat_hours, held=unknown(nodes),
                                     restart_holds=self._watching_gap(now))
        for event in events:
            self.notifier.notify({**event, "hub": self.hub})
        return events
