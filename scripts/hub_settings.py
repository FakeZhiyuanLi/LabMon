"""LabMon's own settings page: safe config changes, LabMon's health and its setup details.

Only settings that cannot widen access or leak a secret are editable over
HTTP: the poll interval, history retention, health-check hosts and the alert
rules. They are checked by the same parser the hub uses at start, written to
the config file atomically (mode 0600) after a timestamped backup, and applied
to the running hub at once. Everything else (the access policy, notification
targets, which hold secrets, the bind address, the public endpoint, the SSH
key and the paths) is shown read-only with the way to change it on the hub.
A save names the file revision it was based on, so two editors, or an edit
made by hand in the meantime, are never silently overwritten.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import platform
import shutil
import tempfile
import threading
import time

try:
    from access_tokens import TokenError, read_tokens, unsafe_file
    from alerts import BOOLEAN_RULES, DEFAULT_RULES, RULE_LIMITS, describe_targets
    from labmon_config import BIND_TAILSCALE, MAX_CHECK_HOSTS, ConfigError, identifies_callers, parse_config
    from labmon_version import version
except ImportError:  # pragma: no cover - imported as scripts.hub_settings
    from scripts.access_tokens import TokenError, read_tokens, unsafe_file
    from scripts.alerts import BOOLEAN_RULES, DEFAULT_RULES, RULE_LIMITS, describe_targets
    from scripts.labmon_config import BIND_TAILSCALE, MAX_CHECK_HOSTS, ConfigError, identifies_callers, parse_config
    from scripts.labmon_version import version

ROOT = Path(__file__).resolve().parent.parent
KEEP_BACKUPS = 10
TEST_INTERVAL_SECONDS = 30
BACKUP_MAX_AGE_DAYS = 30
RULE_TEXT = {
    "node_offline_minutes": ("A node stops reporting", "minutes"),
    "disk_percent": ("A disk is this full", "%"),
    "memory_percent": ("Memory is this full", "%"),
    "service_failed": ("A listed service fails", None),
    "check_down_minutes": ("A health check is down", "minutes"),
    "tls_expiry_days": ("A certificate expires within", "days"),
    "key_expiry_days": ("A Tailscale key expires within", "days"),
    "temperature_c": ("The CPU is this hot (for 5 minutes)", "°C"),
    "throttling": ("The CPU is thermal throttling", None),
    "ssh_logins": ("Someone logs in over SSH", None),
    "failed_logins": ("Failed SSH logins in 24 hours reach", "logins"),
    "undervoltage": ("A Raspberry Pi reports under-voltage", None),
    "agent_waiting_minutes": ("A coding agent has waited for you for", "minutes"),
    "agent_finished": ("A coding agent finishes its turn", None),
    "gpu_temperature_c": ("A GPU is this hot (for 5 minutes)", "°C"),
    "pool_degraded": ("A ZFS pool or RAID array is degraded", None),
    "smart_failed": ("A drive fails its SMART health check", None),
}
# The fields a restart would be needed to apply (they are never written from the browser).
# Where a rule that is off by default starts when it is turned on in the browser.
SUGGESTED = {"memory_percent": 90, "failed_logins": 10}
LOCKED_FIELDS = ("tailnet_domain", "hub_node", "bind", "port", "state_dir", "node_user", "registry", "collector_port",
                 "access", "public_mcp", "ssh_key", "collector_passwords", "public_origins")


class SettingsError(Exception):
    def __init__(self, status, code, message, current=None):
        super().__init__(message)
        self.status, self.code, self.message, self.current = status, code, message, current


def revision_of(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()[:16]


def editable_values(config):
    return {"poll_seconds": config.poll_seconds, "history_days": config.history_days, "check_hosts": list(config.check_hosts),
            "lifecycle": config.lifecycle_rules,
            "alerts": {"enabled": config.alerts.enabled, "repeat_hours": config.alerts.repeat_hours, "rules": dict(config.alerts.rules)}}


def schema():
    rules = []
    for name, default in DEFAULT_RULES.items():
        text, unit = RULE_TEXT.get(name, (name, None))
        rule = {"name": name, "text": text, "unit": unit, "default": default}
        if name in BOOLEAN_RULES:
            rule["type"] = "bool"
        else:
            low, high = RULE_LIMITS[name]
            rule.update(type="int", min=low, max=high, suggested=default if default is not None else SUGGESTED.get(name, low))
        rules.append(rule)
    return {"poll_seconds": {"min": 5, "max": 3600}, "history_days": {"min": 1, "max": 400}, "lifecycle_days": {"min": 1, "max": 3650},
            "repeat_hours": {"min": 0, "max": 168}, "check_hosts": {"max": MAX_CHECK_HOSTS}, "rules": rules}


def merge_changes(document, changes):
    """The config document with the editable changes applied; anything else is refused."""
    if not isinstance(changes, dict):
        raise SettingsError(400, "invalid_field", "Send the settings to change as an object")
    unknown = set(changes) - {"poll_seconds", "history_days", "check_hosts", "alerts", "lifecycle"}
    if unknown:
        raise SettingsError(403, "locked_field", "These settings can only be changed on the hub: " + ", ".join(sorted(unknown)))
    merged = json.loads(json.dumps(document))
    for key in ("poll_seconds", "history_days", "check_hosts", "lifecycle"):
        if key in changes:
            merged[key] = changes[key]
    if "alerts" in changes:
        alerts = changes["alerts"]
        if not isinstance(alerts, dict) or set(alerts) - {"enabled", "repeat_hours", "rules"}:
            raise SettingsError(403, "locked_field", "Only alerts.enabled, alerts.repeat_hours and alerts.rules can be changed here; "
                                "notification targets are changed in the config file on the hub")
        current = dict(merged.get("alerts") or {})
        for key in ("enabled", "repeat_hours"):
            if key in alerts:
                current[key] = alerts[key]
        if "rules" in alerts:
            if not isinstance(alerts["rules"], dict):
                raise SettingsError(400, "invalid_field", "alerts.rules must be an object")
            rules = {**(current.get("rules") or {}), **alerts["rules"]}
            # Only rules that differ from LabMon's defaults are written, so better defaults in a later release still apply.
            rules = {name: value for name, value in rules.items() if name not in DEFAULT_RULES or value != DEFAULT_RULES[name]}
            if rules:
                current["rules"] = rules
            else:
                current.pop("rules", None)
        merged["alerts"] = current
    return merged


def describe_changes(before, after):
    """Readable lines for the activity feed: "poll_seconds 15 → 30"."""
    lines = []
    flat_before, flat_after = _flatten(before), _flatten(after)
    for key in sorted(set(flat_before) | set(flat_after)):
        if flat_before.get(key) != flat_after.get(key):
            lines.append(f"{key} {_show(flat_before.get(key))} → {_show(flat_after.get(key))}")
    return lines


def _flatten(values, prefix=""):
    out = {}
    for key, value in values.items():
        if isinstance(value, dict):
            out.update(_flatten(value, f"{prefix}{key}."))
        else:
            out[f"{prefix}{key}"] = value
    return out


def _show(value):
    if value is None or value is False:
        return "off"
    if value is True:
        return "on"
    if isinstance(value, list):
        return ", ".join(value) if value else "none"
    return str(value)


def ssh_fingerprint(public_key_path: Path):
    """SHA256 fingerprint of an OpenSSH public key, as ssh-keygen -l prints it."""
    try:
        parts = public_key_path.read_text(encoding="utf-8").split()
        blob = base64.b64decode(parts[1])
    except (OSError, IndexError, ValueError):
        return None
    return "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")


class SettingsService:
    """Bound to one running hub (``TrackerApp``) and its config file."""

    def __init__(self, app, config_path, clock=time.time):
        self.app, self.path, self.clock = app, Path(config_path).expanduser(), clock
        self.lock = threading.Lock()
        self.started_at = clock()
        self.last_test = 0.0
        raw, document, config = self._read()
        self.running = config  # what the hub process is using now
        self.running_revision = revision_of(raw)

    # ---- the file -------------------------------------------------------------

    def _read(self):
        try:
            raw = self.path.read_bytes()
            document = json.loads(raw)
        except (OSError, ValueError) as error:
            raise SettingsError(503, "config_unreadable", f"The config file cannot be read: {type(error).__name__}")
        try:
            config = parse_config(document, self.path.resolve().parent)
        except ConfigError as error:
            raise SettingsError(409, "config_invalid", f"The config file on the hub is invalid: {error}")
        return raw, document, config

    def _backups(self):
        return sorted(self.path.parent.glob(self.path.name + ".bak-*"))

    def _write(self, raw_before: bytes, document) -> Path:
        stamp = dt.datetime.fromtimestamp(self.clock(), dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup = self.path.with_name(f"{self.path.name}.bak-{stamp}")
        n = 2
        while backup.exists():
            backup = self.path.with_name(f"{self.path.name}.bak-{stamp}-{n}")
            n += 1
        descriptor = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(raw_before)
        fd, temporary = tempfile.mkstemp(dir=self.path.parent, prefix=".config.")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(document, indent=2) + "\n")
            os.chmod(temporary, 0o600)
            os.replace(temporary, self.path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise
        for old in self._backups()[:-KEEP_BACKUPS]:
            old.unlink(missing_ok=True)
        return backup

    # ---- reading ----------------------------------------------------------------

    def view(self, role="write", edit_note=None):
        """``edit_note`` says why this caller cannot change settings even with the write role (serve.py passes it on a
        hub without an access policy, for callers that are not on the hub machine)."""
        raw, document, config = self._read()
        revision = revision_of(raw)
        restart = [field for field in LOCKED_FIELDS if getattr(config, field) != getattr(self.running, field)]
        if config.alerts.targets != self.running.alerts.targets:
            restart.append("alerts.notify")
        return {"revision": revision, "values": editable_values(config), "schema": schema(),
                "canEdit": role == "write" and not edit_note, "editNote": edit_note,
                "restartNeeded": restart, "locked": self._locked(config, role), "health": self.health(config),
                "setup": self._setup(config), "configPath": str(self.path), "backups": [p.name for p in self._backups()][-5:]}

    def _locked(self, config, role):
        users = [{"login": login, "role": r} for login, r in config.access.users]
        counts = {}
        for _, r in config.access.users:
            counts[r] = counts.get(r, 0) + 1
        key_pub = Path(str(config.ssh_key) + ".pub")
        return {
            "access": {"enabled": config.access.enabled, "users": users if role == "write" else [], "counts": counts},
            "notify": describe_targets(config.alerts),
            "bind": config.bind, "port": config.port, "hubHostname": config.hub_hostname, "tailnetDomain": config.tailnet_domain,
            "publicOrigins": list(config.public_origins), "tailscaleServe": config.access.tailscale_serve,
            "publicMcp": {"enabled": bool(config.public_mcp), "url": f"{config.public_mcp.base_url}/mcp" if config.public_mcp else None},
            "sshKey": {"path": str(config.ssh_key), "exists": Path(config.ssh_key).exists(), "fingerprint": ssh_fingerprint(key_pub)},
            "registry": str(config.registry), "stateDir": str(config.state_dir), "collectorPort": config.collector_port,
            "edit": f"Edit {self.path} on the hub, then run: systemctl --user restart labmon-hub",
        }

    def _setup(self, config):
        base = config.public_origins[0] if config.public_origins else f"http://{config.hub_hostname}:{config.port}"
        over_http = f"claude mcp add --scope user --transport http labmon {base}/mcp"
        if identifies_callers(config.bind, config.access.tailscale_serve):
            http_note = "Over your tailnet, as your Tailscale login:"
        elif ipaddress.ip_address(config.bind).is_loopback:
            http_note = (f"Over HTTP through an SSH tunnel to the hub (ssh -N -L {config.port}:127.0.0.1:{config.port} "
                         f"{config.hub_ssh_target}); the \"local\" entry of the access policy gives its role:")
        else:
            http_note = "Over HTTP, with an access token (this hub is not on Tailscale, so it cannot tell who else is calling):"
        nodes = [{"id": n["id"], "name": n["name"], "transport": n.get("transport", "tailscale"),
                  "address": n.get("ssh_target") if n.get("transport") == "ssh" else (n.get("collector_url") or n["url"])}
                 for n in self.app.node_config]
        return {
            "dashboard": base + "/", "hub": config.hub_hostname,
            "mcp": {"overSsh": f"claude mcp add --scope user labmon -- ssh {config.hub_ssh_target} labmon mcp",
                    "overHttp": over_http if config.access.enabled else None, "overHttpNote": http_note,
                    # For agents Tailscale cannot identify (tagged servers, machines off the tailnet): labmon token add.
                    "overHttpToken": (over_http + ' --header "Authorization: Bearer $LABMON_TOKEN"') if config.access.enabled else None,
                    "publicUrl": f"{config.public_mcp.base_url}/mcp" if config.public_mcp else None},
            "nodes": nodes,
            "commands": [["Status of every node", "labmon status"], ["Back up LabMon", "labmon backup"],
                         ["Send a test notification", "labmon alerts test"], ["Apply a layout proposal", "labmon dashboard apply ID"],
                         ["Approve a catalog card", "labmon catalog approve ID"], ["Settings for agents", "labmon mcp-config"]],
            "docs": [["Operations", "https://github.com/FakeZhiyuanLi/LabMon/blob/main/docs/operations.md"],
                     ["Agent guide", "https://github.com/FakeZhiyuanLi/LabMon/blob/main/docs/agent-guide.md"],
                     ["Security model", "https://github.com/FakeZhiyuanLi/LabMon#security-model"]],
        }

    # ---- LabMon's own health ---------------------------------------------------------

    def health(self, config=None):
        config = config or self.running
        app, now = self.app, self.clock()
        checks = []

        def add(level, title, detail=""):
            checks.append({"level": level, "title": title, "detail": detail})

        cycle = getattr(app.collector, "last_cycle", None)
        poll = app.collector.poll_seconds
        late = app.collector.late_nodes() if hasattr(app.collector, "late_nodes") else []
        if not cycle:
            add("unknown", "Waiting for the first poll")
        elif cycle.get("error"):
            add("problem", "The last poll failed", cycle["error"])
        elif now - cycle["finishedAt"] > max(3 * poll, 60):
            add("problem", "Polling has stopped", f"last poll finished {round(now - cycle['finishedAt'])} s ago")
        elif late:  # a hung reader, or more slow nodes than readers
            add("warn", "Nodes read late", f"more than one interval ({poll} s) overdue: {', '.join(late)}")
        elif cycle["seconds"] > poll:  # the slowest node read; each node has its own schedule, so only that node is late
            add("warn", "A node takes longer than the interval",
                f"{cycle.get('slowest') or 'a node'} took {cycle['seconds']:.1f} s; nodes are read every {poll} s")
        else:
            add("ok", "Polling on schedule", f"slowest node {cycle['seconds']:.1f} s, every {poll} s")
        nodes = app.collector.snapshot()
        down = [n["id"] for n in nodes if n["status"] not in ("online", "loading")]
        add("problem" if down else "ok", f"{len(nodes) - len(down)} of {len(nodes)} nodes reporting", ", ".join(down))
        database = Path(app.store.path)
        size = sum(p.stat().st_size for p in database.parent.glob(database.name + "*") if p.is_file())
        try:
            free = shutil.disk_usage(database.parent).free
        except OSError:
            free = None
        if free is not None and free < 1024 ** 3:
            add("problem", "Less than 1 GB free for LabMon's data", str(database.parent))
        else:
            add("ok", "Database", f"{round(size / 1024 ** 2, 1)} MB" + (f" · {round(free / 1024 ** 3)} GB free" if free is not None else ""))
        backups = sorted([*config.state_dir.glob("*backup*.tar.gz"), *Path.home().glob("labmon-backup-*.tar.gz")],
                         key=lambda p: p.stat().st_mtime)
        if not backups:
            add("warn", "No backup found", "Run labmon backup on the hub")
        else:
            age = (now - backups[-1].stat().st_mtime) / 86400
            add("warn" if age > BACKUP_MAX_AGE_DAYS else "ok", "Latest backup", f"{backups[-1].name}, {age:.0f} days old" if age >= 1 else f"{backups[-1].name}, today")
        alerts = config.alerts
        sent = getattr(app.alerts.notifier, "last_delivery", None)
        if not alerts.enabled:
            add("warn", "Alerts are off")
        elif not alerts.targets:
            add("warn", "Alerts have nowhere to go", "Add a notification target to the config")
        elif sent and not sent["ok"]:
            waiting = sent.get("retrying") or 0
            add("problem", "The last notification failed", sent.get("error", "")
                + (f" · {waiting} alert{'s' if waiting != 1 else ''} waiting to be sent again" if waiting else ""))
        else:
            # The last send worked, but another target's messages may still wait for their next try.
            waiting = (sent or {}).get("retrying") or 0
            add("warn" if waiting else "ok", "Alerts on", f"{len(alerts.targets)} notification target{'s' if len(alerts.targets) != 1 else ''}"
                + (f" · last sent {_ago(now - sent['at'])}" if sent else "")
                + (f" · {waiting} alert{'s' if waiting != 1 else ''} waiting to be sent again" if waiting else ""))
        where = "on the tailnet" if config.bind == BIND_TAILSCALE else "who can reach the hub"
        add("ok" if config.access.enabled else "warn", "Access policy" if config.access.enabled else "No access policy",
            f"{len(config.access.users)} entr{'ies' if len(config.access.users) != 1 else 'y'}" if config.access.enabled
            else f"Anyone {where} can change projects and tasks")
        if config.access.enabled and config.access.tokens_file:
            tokens_path = Path(config.access.tokens_file)
            try:
                read_tokens(tokens_path)
            except (OSError, TokenError) as error:
                add("problem", "The access token file has an error; no token works until it is fixed", str(error))
            unsafe = unsafe_file(tokens_path)
            token_mode = tokens_path.stat().st_mode & 0o777 if tokens_path.exists() else None
            if unsafe:
                add("problem", "The access token file can be changed by other users; no token works until it is fixed", unsafe)
            elif token_mode is not None and token_mode & 0o077:
                add("warn", "The access token file is readable by others", f"mode {oct(token_mode)[2:]} (it holds only hashes): chmod 600 {tokens_path}")
        mode = self.path.stat().st_mode & 0o777 if self.path.exists() else None
        if mode is not None and mode & 0o077:
            add("warn", "The config file is readable by others", f"mode {oct(mode)[2:]}; it may hold notification secrets: chmod 600 {self.path}")
        watcher_error = getattr(getattr(app, "watcher", None), "last_error", None)
        if watcher_error:
            add("problem", "The node registry has an error", watcher_error)
        if any(n.get("transport") == "ssh" for n in app.node_config) and not Path(config.ssh_key).exists():
            add("problem", "The SSH key for SSH nodes is missing", str(config.ssh_key))
        passwords = getattr(app, "collector_passwords", None)
        if passwords is not None:
            if passwords.error:
                add("problem", "The collector password file has an error", passwords.error)
            pw_mode = passwords.path.stat().st_mode & 0o777 if passwords.path.exists() else None
            if pw_mode is not None and pw_mode & 0o077:
                add("warn", "The collector password file is readable by others", f"mode {oct(pw_mode)[2:]}: chmod 600 {passwords.path}")
            open_collectors = [n["name"] for n in app.node_config if n.get("transport") != "ssh" and not passwords.has(n["id"])]
            if open_collectors:
                add("info", "Collectors without a password", ", ".join(open_collectors[:6]) + (" and more" if len(open_collectors) > 6 else "")
                    + ": any tailnet device your ACLs allow can read them. Run labmon setup acl for grants that limit them to the hub")
        if not app.tailnet:
            add("info", "Tailnet list unavailable", "the tailscale command was not found on the hub")
        level = "problem" if any(c["level"] == "problem" for c in checks) else "warn" if any(c["level"] == "warn" for c in checks) else "ok"
        revision_file = ROOT / "REVISION"
        return {
            "level": level, "checks": checks,
            "release": revision_file.read_text().strip() if revision_file.exists() else "development",
            "version": version(),
            "startedAt": _iso(self.started_at), "uptimeSeconds": round(now - self.started_at),
            "python": platform.python_version(), "platform": f"{platform.system()} {platform.machine()}",
            "pollSeconds": poll, "lastPoll": {"at": _iso(cycle["finishedAt"]), "seconds": cycle["seconds"]} if cycle else None,
            "databaseBytes": size, "freeBytes": free, "nodes": {"total": len(nodes), "reporting": len(nodes) - len(down)},
        }

    def summary(self):
        """For the overview: the level and how many checks need a look (for the nav badge)."""
        try:
            health = self.health()
        except Exception:  # never let the overview fail because of a health detail
            return {"level": "unknown", "issues": 0}
        return {"level": health["level"], "issues": sum(c["level"] in ("warn", "problem") for c in health["checks"]),
                "release": health["release"]}

    # ---- changing ------------------------------------------------------------------------

    def update(self, body, author=None):
        if not isinstance(body, dict) or set(body) - {"changes", "revision", "confirm"} or not isinstance(body.get("revision"), str):
            raise SettingsError(400, "invalid_field", "Send changes and the revision you started from")
        with self.lock:
            raw, document, before = self._read()
            if body["revision"] != revision_of(raw):
                raise SettingsError(409, "revision_conflict", "The settings changed on the hub since you opened them. Reload and try again.",
                                    current=editable_values(before))
            merged = merge_changes(document, body.get("changes"))
            try:
                after = parse_config(merged, self.path.resolve().parent)
            except ConfigError as error:
                raise SettingsError(400, "invalid_setting", str(error))
            lines = describe_changes(editable_values(before), editable_values(after))
            if not lines:
                return {"changed": [], "revision": revision_of(raw), "backup": None}
            if after.history_days < before.history_days and body.get("confirm") is not True:
                # The next poll deletes the hourly averages past the new limit; the config backup cannot bring them back.
                raise SettingsError(400, "confirm_needed",
                                    f"Keeping {after.history_days} instead of {before.history_days} days of history deletes the "
                                    f"hourly averages older than {after.history_days} days at the next poll. They cannot be "
                                    "brought back, even by setting the old value again.")
            backup = self._write(raw, merged)
            self.app.apply_settings(after)
            self.running = _replace_editable(self.running, after)
            new_raw = self.path.read_bytes()
            self.app.record_activity("Settings changed" + (f" (by {author})" if author else "") + ": " + "; ".join(lines))
        return {"changed": lines, "revision": revision_of(new_raw), "backup": backup.name}

    def test_notification(self):
        now = self.clock()
        if now - self.last_test < TEST_INTERVAL_SECONDS:
            raise SettingsError(429, "too_soon", f"Wait {TEST_INTERVAL_SECONDS} seconds between test notifications")
        if not self.running.alerts.targets:
            raise SettingsError(409, "no_targets", "There are no notification targets in the config")
        self.last_test = now
        results = self.app.alerts.notifier.test(self.running.hub_node)
        return {"sent": results, "allOk": all(r["ok"] for r in results)}


def _replace_editable(running, after):
    """The running config with the editable parts from ``after`` (locked parts still need a restart)."""
    import dataclasses
    alerts = dataclasses.replace(running.alerts, enabled=after.alerts.enabled, rules=after.alerts.rules, repeat_hours=after.alerts.repeat_hours)
    return dataclasses.replace(running, poll_seconds=after.poll_seconds, history_days=after.history_days,
                               check_hosts=after.check_hosts, alerts=alerts, lifecycle=after.lifecycle)


def _iso(timestamp):
    return dt.datetime.fromtimestamp(timestamp, dt.timezone.utc).isoformat(timespec="seconds")


def _ago(seconds):
    seconds = max(0, round(seconds))
    if seconds < 90:
        return f"{seconds} s ago"
    if seconds < 5400:
        return f"{round(seconds / 60)} min ago"
    if seconds < 129600:
        return f"{round(seconds / 3600)} h ago"
    return f"{round(seconds / 86400)} days ago"

