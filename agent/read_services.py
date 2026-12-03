#!/usr/bin/env python3
"""Report the state of an explicit list of services for the LabMon hub.

Glances runs this as its ``[amp_services]`` command. It reads a small JSON
list of systemd units, Docker containers and pm2 apps and prints one line per
entry in the format the hub expects::

    checked_at|2026-01-01T00:00:00+00:00
    <label>|<state>|<detail>

States use systemd's words (active, inactive, failed, not-found, unavailable)
whatever the source. The script is read-only: it runs fixed status commands
with names from the list as plain arguments, never through a shell, and never
starts, stops or restarts anything. Python 3.9+ standard library only.
"""
import argparse
import datetime as dt
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

DEFAULT_CONFIG = Path("~/.config/labmon-agent/services.json")
CONFIG_ENV = "LABMON_SERVICES"
COMMAND_TIMEOUT = 5
MAX_ENTRIES = 100
# Glances may run with a minimal PATH; also look in the usual user locations.
EXTRA_PATH = ("~/.local/bin", "/usr/local/bin", "/opt/homebrew/bin", "/usr/bin", "/bin")
UNIT_RE = re.compile(r"^[A-Za-z0-9@_.:\\-]{1,200}$")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
TYPES = {"systemd": "unit", "docker": "container", "pm2": "app", "command": "command"}
ABSOLUTE_RE = re.compile(r"^/[A-Za-z0-9_./-]{1,255}$")


# Units every machine runs: not what a homelab owner wants on a dashboard.
BASE_UNITS = re.compile(
    r"^(systemd-|dbus|getty@|serial-getty@|user@|user-runtime-dir@|polkit|rtkit|udisks|upower|accounts-daemon|avahi|"
    r"bluetooth|colord|cron|crond|irqbalance|ModemManager|NetworkManager|networkd-dispatcher|rsyslog|snapd|switcheroo|"
    r"thermald|unattended-upgrades|wpa_supplicant|packagekit|power-profiles|fwupd|multipathd|chronyd|auditd|gdm|lightdm|"
    r"cups|firewalld|kerneloops|atd|lvm2|mdmonitor|smartd|abrt|sssd|gssproxy|qemu-guest|fprintd|geoclue|gnome-|xdg-|"
    r"pipewire|wireplumber|at-spi|dconf|evolution|tracker-|gvfs|obex|pulseaudio|dirmngr|gpg-agent|ssh-agent|keyboxd|"
    r"p11-kit|plymouth|kmod|ldconfig|blk-availability|iscsid|open-iscsi|packagekit|rpc-|nfs-|udev|haveged|uuidd|"
    r"labmon-agent|glances|xdg-|dbus-|app-|session-|org\.|tuned|low-memory-monitor|alsa-|switcheroo-|bolt|"
    r"inputplumber|ubuntu-|apport|whoopsie|motd|landscape|cloud-|google-|walinuxagent|hv-|vmtoolsd|open-vm)",
)


def suggest(runner=subprocess.run):
    """A draft service list from what is running now: systemd services (system and user), Docker containers, pm2 apps."""
    entries = []
    systemctl = find_command("systemctl")
    for scope, extra in (("system", []), ("user", ["--user"])):
        result = run([systemctl, *extra, "list-units", "--type=service", "--state=running", "--no-legend", "--plain", "--no-pager"], runner) if systemctl else None
        for line in (result.stdout if result else "").splitlines():
            unit = line.split()[0] if line.split() else ""
            if UNIT_RE.fullmatch(unit) and unit.endswith(".service") and not BASE_UNITS.match(unit):
                entry = {"type": "systemd", "unit": unit, "label": unit[: -len(".service")]}
                if scope == "user":
                    entry["scope"] = "user"
                entries.append(entry)
    docker = find_command("docker")
    result = run([docker, "ps", "--format", "{{.Names}}"], runner) if docker else None
    for name in (result.stdout if result and result.returncode == 0 else "").split():
        if NAME_RE.fullmatch(name):
            entries.append({"type": "docker", "container": name, "label": name})
    pm2 = find_command("pm2")
    result = run([pm2, "jlist"], runner) if pm2 else None
    try:
        apps = json.loads(result.stdout or "[]") if result and result.returncode == 0 else []
    except ValueError:
        apps = []
    for app in apps if isinstance(apps, list) else []:
        name = app.get("name") if isinstance(app, dict) else None
        if isinstance(name, str) and NAME_RE.fullmatch(name):
            entries.append({"type": "pm2", "app": name, "label": name})
    return {"services": entries[:MAX_ENTRIES]}


class ServicesConfigError(ValueError):
    pass


def _label(entry, key):
    label = entry.get("label", entry[key])
    if not isinstance(label, str) or not label.strip() or len(label) > 120 or any(c in label for c in "|\r\n"):
        raise ServicesConfigError(f"label for {entry[key]!r} must be 1-120 characters without '|' or newlines")
    return label.strip()


def _entry(entry, index):
    if not isinstance(entry, dict) or entry.get("type") not in TYPES:
        raise ServicesConfigError(f"services[{index}] needs a type: systemd, docker, pm2 or command")
    key = TYPES[entry["type"]]
    name = entry.get(key)
    pattern = UNIT_RE if key == "unit" else NAME_RE
    absolute = key == "command" and isinstance(name, str) and ABSOLUTE_RE.fullmatch(name) and ".." not in name
    if not isinstance(name, str) or not (pattern.fullmatch(name) or absolute) or name.startswith("-"):
        raise ServicesConfigError(f"services[{index}].{key} is not a valid name")
    scope = entry.get("scope", "system")
    if scope not in {"system", "user"} or (scope == "user" and key != "unit"):
        raise ServicesConfigError(f"services[{index}].scope must be system or user (systemd only)")
    return {"type": entry["type"], "name": name, "label": _label(entry, key), "scope": scope}


def parse_config(document):
    if not isinstance(document, dict) or not isinstance(document.get("services"), list):
        raise ServicesConfigError('config must be an object with a "services" list')
    if len(document["services"]) > MAX_ENTRIES:
        raise ServicesConfigError(f"at most {MAX_ENTRIES} services")
    commands = {}
    for tool in ("docker", "pm2"):
        value = document.get(f"{tool}_command", tool)
        if not isinstance(value, str) or not value or "\n" in value:
            raise ServicesConfigError(f"{tool}_command must be a command name or absolute path")
        commands[tool] = value
    return {"services": [_entry(entry, index) for index, entry in enumerate(document["services"])], "commands": commands}


def load_config(path):
    try:
        return parse_config(json.loads(Path(path).expanduser().read_text(encoding="utf-8")))
    except (OSError, ValueError) as error:
        raise ServicesConfigError(f"cannot use {path}: {error}") from error


def find_command(name):
    if os.path.isabs(name):
        return name if os.access(name, os.X_OK) else None
    search = os.pathsep.join([os.environ.get("PATH", ""), *(os.path.expanduser(p) for p in EXTRA_PATH)])
    return shutil.which(name, path=search)


def run(argv, runner=subprocess.run):
    try:
        return runner(argv, text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, timeout=COMMAND_TIMEOUT, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None


def systemd_states(entries, runner=subprocess.run):
    """``systemctl show`` for one scope; returns {unit: (state, detail)}."""
    if not entries:
        return {}
    systemctl = find_command("systemctl")
    scope = entries[0]["scope"]
    if not systemctl:
        return {e["name"]: ("unavailable", "no systemctl") for e in entries}
    argv = [systemctl] + (["--user"] if scope == "user" else []) + ["show", "--no-pager", "--property=Id,LoadState,ActiveState,SubState", "--"]
    result = run(argv + [e["name"] for e in entries], runner)
    records = {}
    for block in (result.stdout if result else "").strip().split("\n\n"):
        record = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        if record.get("Id"):
            records[record["Id"]] = record
    states = {}
    for entry in entries:
        record = records.get(entry["name"], {})
        state = "not-found" if record.get("LoadState") == "not-found" else record.get("ActiveState", "unavailable")
        states[entry["name"]] = (state, record.get("SubState", "unknown"))
    return states


def docker_state(info):
    state = info.get("State") if isinstance(info.get("State"), dict) else {}
    status = str(state.get("Status", "unknown"))
    health = state.get("Health", {}).get("Status") if isinstance(state.get("Health"), dict) else None
    if status == "running":
        return ("failed", "unhealthy") if health == "unhealthy" else ("active", health or "running")
    if status == "restarting":
        return "activating", "restarting"
    if status == "exited":
        return ("inactive" if state.get("ExitCode") == 0 else "failed"), f"exited {state.get('ExitCode')}"
    if status == "dead":
        return "failed", "dead"
    return "inactive", status


def docker_states(entries, command="docker", runner=subprocess.run):
    if not entries:
        return {}
    docker = find_command(command)
    if not docker:
        return {e["name"]: ("unavailable", "no docker") for e in entries}
    result = run([docker, "inspect", "--type", "container", "--"] + [e["name"] for e in entries], runner)
    try:
        found = {str(c.get("Name", "")).lstrip("/"): c for c in json.loads(result.stdout or "[]") if isinstance(c, dict)} if result else None
    except ValueError:
        found = None
    if found is None:
        return {e["name"]: ("unavailable", "docker unreachable") for e in entries}
    return {e["name"]: docker_state(found[e["name"]]) if e["name"] in found else ("not-found", "no container") for e in entries}


def pm2_states(entries, command="pm2", runner=subprocess.run):
    if not entries:
        return {}
    pm2 = find_command(command)
    result = run([pm2, "jlist"], runner) if pm2 else None
    try:
        apps = {p["name"]: p.get("pm2_env", {}).get("status", "unknown") for p in json.loads(result.stdout or "[]")} if result else None
    except (ValueError, KeyError, TypeError, AttributeError):
        apps = None
    if apps is None:
        return {e["name"]: ("unavailable", "pm2 unreachable") for e in entries}
    mapping = {"online": "active", "launching": "activating", "stopped": "inactive", "stopping": "deactivating", "errored": "failed"}
    return {e["name"]: (mapping.get(apps[e["name"]], "unknown"), apps[e["name"]]) if e["name"] in apps else ("not-found", "no app") for e in entries}


def collect(config, runner=subprocess.run):
    services = config["services"]

    def of(kind, scope=None):
        return [e for e in services if e["type"] == kind and (scope is None or e["scope"] == scope)]
    states = {}
    for scope in ("system", "user"):
        states.update({("systemd", scope, k): v for k, v in systemd_states(of("systemd", scope), runner).items()})
    states.update({("docker", "system", k): v for k, v in docker_states(of("docker"), config["commands"]["docker"], runner).items()})
    states.update({("pm2", "system", k): v for k, v in pm2_states(of("pm2"), config["commands"]["pm2"], runner).items()})
    # "command" entries report whether a tool is installed (shown as Installed / Not installed).
    states.update({("command", "system", e["name"]): ("installed" if find_command(e["name"]) else "unavailable", "readiness") for e in of("command")})
    return [(e["label"], *states.get((e["type"], e["scope"], e["name"]), ("unknown", "unknown"))) for e in services]


def render(rows, now=None):
    stamp = (now or dt.datetime.now(dt.timezone.utc)).isoformat(timespec="seconds")

    def clean(text):
        return str(text).replace("|", "/").replace("\r", " ").replace("\n", " ")[:120]
    lines = [f"checked_at|{stamp}", *(f"{clean(label)}|{clean(state)}|{clean(detail)}" for label, state, detail in rows)]
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", default=os.environ.get(CONFIG_ENV, str(DEFAULT_CONFIG)))
    parser.add_argument("--suggest", action="store_true",
                        help="print a draft services.json from what is running now, then exit (review it before use)")
    args = parser.parse_args(argv)
    if args.suggest:
        print(json.dumps(suggest(), indent=2))
        return 0
    try:
        config = load_config(args.config)
    except ServicesConfigError as error:
        # Keep the Glances AMP output well formed; the hub then shows no services.
        print(f"read_services: {error}", file=sys.stderr)
        sys.stdout.write(render([]))
        return 1
    sys.stdout.write(render(collect(config)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
