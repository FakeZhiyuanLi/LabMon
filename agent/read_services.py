#!/usr/bin/env python3
"""Report the state of an explicit list of services for the LabMon hub.

Glances runs this as its ``[amp_services]`` command. It reads a small JSON
list of services and prints one line per entry in the format the hub expects.
Sources: systemd units, launchd jobs and Homebrew services (macOS), OpenRC,
runit and SysV init scripts (Linux without systemd, e.g. Alpine, Void,
BusyBox-based NAS systems), Docker containers (one by name, all of them, or
one Compose project's), pm2 apps, and backup freshness (a systemd timer's
last run, or a file's age)::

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
MAX_ROWS = 200  # the hub reads up to 200 lines after checked_at; "all containers" entries can add many
MAX_HOURS = 24 * 366
# Glances may run with a minimal PATH; also look in the usual user locations.
EXTRA_PATH = ("~/.local/bin", "/usr/local/bin", "/opt/homebrew/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin")
UNIT_RE = re.compile(r"^[A-Za-z0-9@_.:\\-]{1,200}$")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
TYPES = {"systemd": "unit", "launchd": "job", "brew": "formula", "openrc": "service", "runit": "service", "sysv": "service",
         "docker": "container", "pm2": "app", "command": "command", "timer": "unit", "file": "path"}
SCOPED = {"systemd", "launchd", "timer"}  # "scope": "user" means the user's systemd manager or the user's launchd (GUI) domain
FORMULA_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9@_.+-]{0,127}$")
# Jobs and services every Mac or init system runs: not what a homelab owner wants on a dashboard.
BASE_JOBS = re.compile(r"^(com\.apple\.|application\.|com\.openssh\.|org\.cups\.|com\.microsoft\.update|com\.google\.keystone|"
                       r".*\.glances$)")  # LabMon's own collector, whatever its label
BASE_INIT = re.compile(r"^(agetty|bootmisc|cgroups|devfs|dmesg|fsck|hostname|hwclock|hwdrivers|killprocs|localmount|loopback|"
                       r"machine-id|modules|mount-ro|mtab|networking|procfs|root|savecache|seedrng|swap|sysctl|sysfs|syslog|termencoding|"
                       r"urandom|udev|udev-trigger|mdev|klogd|acpid|crond|ntpd|chronyd|sshd|dbus|elogind|getty|.*-getty)$")
ABSOLUTE_RE = re.compile(r"^/[A-Za-z0-9_./-]{1,255}$")


# Units every machine runs: not what a homelab owner wants on a dashboard.
BASE_UNITS = re.compile(
    r"^(systemd-|dbus|getty@|serial-getty@|console-getty|container-getty@|user@|user-runtime-dir@|polkit|rtkit|udisks|upower|accounts-daemon|avahi|"
    r"bluetooth|colord|cron|crond|irqbalance|ModemManager|NetworkManager|networkd-dispatcher|rsyslog|snapd|switcheroo|"
    r"thermald|unattended-upgrades|wpa_supplicant|packagekit|power-profiles|fwupd|multipathd|chronyd|auditd|gdm|lightdm|"
    r"cups|firewalld|kerneloops|atd|lvm2|mdmonitor|smartd|abrt|sssd|gssproxy|qemu-guest|fprintd|geoclue|gnome-|xdg-|"
    r"pipewire|wireplumber|at-spi|dconf|evolution|tracker-|gvfs|obex|pulseaudio|dirmngr|gpg-agent|ssh-agent|keyboxd|"
    r"p11-kit|plymouth|kmod|ldconfig|blk-availability|iscsid|open-iscsi|packagekit|rpc-|nfs-|udev|haveged|uuidd|"
    r"labmon-agent|glances|xdg-|dbus-|app-|session-|org\.|tuned|low-memory-monitor|alsa-|switcheroo-|bolt|"
    r"inputplumber|ubuntu-|apport|whoopsie|motd|landscape|cloud-|google-|walinuxagent|hv-|vmtoolsd|open-vm)",
)


def suggest(runner=subprocess.run):
    """A draft service list from what is running now: systemd, launchd, Homebrew, OpenRC and runit services,
    pm2 apps, and one entry for all Docker containers."""
    entries = []
    entries += suggest_launchd(runner) + suggest_brew(runner) + suggest_openrc(runner) + suggest_runit()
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
    # One entry for all containers, stopped ones included, so containers added later are watched too.
    docker = find_command("docker")
    version = run([docker, "--version"], runner) if docker else None
    if version and "podman" in (version.stdout or "").lower():
        # podman-docker: "docker" is Podman, whose containers the environments list shows (source "podman").
        print("read_services: docker is Podman here; its containers are not added (add a docker entry to watch them)", file=sys.stderr)
        docker = None
    result = run([docker, "ps", "--all", "--format", "{{.Names}}|{{.State}}|{{.Status}}"], runner) if docker else None
    found = [line.split("|") for line in (result.stdout if result and result.returncode == 0 else "").splitlines()]
    found = [row for row in found if NAME_RE.fullmatch(row[0].strip())]
    if found:
        entries.append({"type": "docker", "container": "*", "label": "Docker"})
        exited = [row[0].strip() for row in found if len(row) > 2 and row[1] == "exited" and not row[2].startswith("Exited (0)")]
        if exited:
            shown = ", ".join(exited[:5]) + (", ..." if len(exited) > 5 else "")
            print(f"read_services: {len(exited)} stopped container(s) exited with an error and may show as failed: {shown}. "
                  "Remove the ones you no longer need (docker rm NAME), or list containers by name instead of \"*\".", file=sys.stderr)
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


def suggest_launchd(runner=subprocess.run):
    """The user's own launchd jobs that are loaded now (not Apple's)."""
    launchctl = find_command("launchctl")
    result = run([launchctl, "list"], runner) if launchctl else None
    found = []
    for line in (result.stdout if result and result.returncode == 0 else "").splitlines()[1:]:
        parts = line.split("\t") if "\t" in line else line.split()
        label = parts[-1].strip() if parts else ""
        if NAME_RE.fullmatch(label) and not BASE_JOBS.match(label):
            found.append({"type": "launchd", "job": label, "label": label, "scope": "user"})
    return found


def suggest_brew(runner=subprocess.run):
    brew = find_command("brew")
    result = run([brew, "services", "list", "--json"], runner) if brew else None
    try:
        services = json.loads(result.stdout) if result and result.returncode == 0 and result.stdout.strip() else []
    except ValueError:
        services = []
    return [{"type": "brew", "formula": s["name"], "label": s["name"]} for s in services if isinstance(s, dict)
            and isinstance(s.get("name"), str) and FORMULA_RE.fullmatch(s["name"]) and s.get("status") in {"started", "scheduled", "error"}
            and not BASE_JOBS.match("homebrew.mxcl." + s["name"])]


def suggest_openrc(runner=subprocess.run):
    rc_status = find_command("rc-status")
    result = run([rc_status, "--servicelist"], runner) if rc_status else None
    found = []
    for line in (result.stdout if result and result.returncode == 0 else "").splitlines():
        parts = line.split()
        if len(parts) >= 2 and "started" in line and NAME_RE.fullmatch(parts[0]) and not BASE_INIT.match(parts[0]):
            found.append({"type": "openrc", "service": parts[0], "label": parts[0]})
    return found


def suggest_runit():
    for folder in (Path("/var/service"), Path("/etc/service"), Path("/run/runit/service")):
        if folder.is_dir():
            return [{"type": "runit", "service": p.name, "label": p.name} for p in sorted(folder.iterdir())
                    if NAME_RE.fullmatch(p.name) and not BASE_INIT.match(p.name)][:MAX_ENTRIES]
    return []


class ServicesConfigError(ValueError):
    pass


def _label(entry, key):
    label = entry.get("label", entry[key])
    if not isinstance(label, str) or not label.strip() or len(label) > 120 or any(c in label for c in "|\r\n"):
        raise ServicesConfigError(f"label for {entry[key]!r} must be 1-120 characters without '|' or newlines")
    return label.strip()


def _docker_group(entry, index):
    """``"container": "*"`` (every container) or ``"compose_project": NAME`` (that project's containers)."""
    project = entry.get("compose_project")
    if project is not None and (not isinstance(project, str) or not NAME_RE.fullmatch(project) or "container" in entry):
        raise ServicesConfigError(f"services[{index}].compose_project must be a Compose project name, without a container")
    if entry.get("scope", "system") != "system":
        raise ServicesConfigError(f"services[{index}].scope must be system or user (systemd, timer and launchd only)")
    label = _label({**entry, "group": project or "Docker"}, "group")
    return {"type": "docker", "name": "*", "project": project, "label": label, "scope": "system"}


def _max_hours(entry, index, required):
    hours = entry.get("max_hours")
    if hours is None and not required:
        return None
    if type(hours) not in (int, float) or not 0 < hours <= MAX_HOURS:
        raise ServicesConfigError(f"services[{index}].max_hours must be a number of hours from 0 to {MAX_HOURS}")
    return hours


def _entry(entry, index):
    if not isinstance(entry, dict) or entry.get("type") not in TYPES:
        raise ServicesConfigError(f"services[{index}] needs a type: " + ", ".join(TYPES))
    if entry["type"] == "docker" and (entry.get("container") == "*" or "compose_project" in entry):
        return _docker_group(entry, index)
    key = TYPES[entry["type"]]
    name = entry.get(key)
    pattern = UNIT_RE if key == "unit" else FORMULA_RE if key == "formula" else NAME_RE
    absolute = key in {"command", "path"} and isinstance(name, str) and ABSOLUTE_RE.fullmatch(name) and ".." not in name
    if key == "path" and not absolute:
        raise ServicesConfigError(f"services[{index}].path must be an absolute path")
    if not isinstance(name, str) or not (pattern.fullmatch(name) or absolute) or name.startswith("-"):
        raise ServicesConfigError(f"services[{index}].{key} is not a valid name")
    scope = entry.get("scope", "system")
    if scope not in {"system", "user"} or (scope == "user" and entry["type"] not in SCOPED):
        raise ServicesConfigError(f"services[{index}].scope must be system or user (systemd, timer and launchd only)")
    if key == "path" and "label" not in entry and len(name) > 120:  # labels are at most 120 characters
        entry = {**entry, "label": os.path.basename(name.rstrip("/"))[:120]}
    parsed = {"type": entry["type"], "name": name, "label": _label(entry, key), "scope": scope}
    if entry["type"] in {"timer", "file"}:
        parsed["max_hours"] = _max_hours(entry, index, required=entry["type"] == "file")
    return parsed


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


def run(argv, runner=subprocess.run, keep_stderr=False, env=None):
    extra = {"env": env} if env is not None else {}
    try:
        return runner(argv, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE if keep_stderr else subprocess.DEVNULL,
                      stdin=subprocess.DEVNULL, timeout=COMMAND_TIMEOUT, check=False, **extra)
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
    argv = [systemctl] + (["--user"] if scope == "user" else []) + ["show", "--no-pager", "--property=Id,LoadState,ActiveState,SubState,NRestarts", "--"]
    result = run(argv + [e["name"] for e in entries], runner)
    records = {}
    for block in (result.stdout if result else "").strip().split("\n\n"):
        record = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        if record.get("Id"):
            records[record["Id"]] = record
    return {entry["name"]: systemd_state(records.get(entry["name"], {})) for entry in entries}


def systemd_state(record):
    """(state, detail) from one unit's ``systemctl show`` properties."""
    if record.get("LoadState") == "not-found":
        return "not-found", record.get("SubState", "unknown")
    state, sub = record.get("ActiveState", "unavailable"), record.get("SubState", "unknown")
    if state == "activating" and sub in {"auto-restart", "auto-restart-queued"}:
        # A unit with Restart= that keeps crashing waits here between attempts (RestartSec), so a crash loop spends
        # most of its time "activating". The alert's hold time keeps a single restart from paging anyone.
        # NRestarts needs systemd 235 or later; older versions leave it out.
        count = int(record["NRestarts"]) if record.get("NRestarts", "").isdigit() else 0
        return "failed", f"{sub} (crash loop, {count} restart{'' if count == 1 else 's'})" if count else f"{sub} (crash loop)"
    return state, sub


def launchd_state(text):
    """(state, detail) from ``launchctl print``; the job's own "state =" line is the first one indented by one tab."""
    if not text or "Could not find service" in text:
        return "not-found", "no job"
    state = re.search(r"^\tstate = (.+)$", text, re.M)
    exit_code = re.search(r"^\tlast exit code = (.+)$", text, re.M)
    state, code = (state[1].strip() if state else "unknown"), (exit_code[1].strip() if exit_code else "")
    if state == "running":
        return "active", "running"
    if code and code not in {"0", "(never exited)"}:
        return "failed", f"exited {code}"
    return "inactive", "waiting" if state in {"waiting", "spawn scheduled"} else "not running"


def launchd_states(entries, runner=subprocess.run):
    if not entries:
        return {}
    launchctl = find_command("launchctl")
    if not launchctl:
        return {e["name"]: ("unavailable", "no launchctl") for e in entries}
    states = {}
    for entry in entries:
        domain = f"gui/{os.getuid()}" if entry["scope"] == "user" else "system"
        result = run([launchctl, "print", f"{domain}/{entry['name']}"], runner)
        states[entry["name"]] = launchd_state((result.stdout if result else "") + ("" if result is None or result.returncode == 0 else "\nCould not find service"))
    return states


def brew_states(entries, runner=subprocess.run):
    if not entries:
        return {}
    brew = find_command("brew")
    result = run([brew, "services", "list", "--json"], runner) if brew else None
    try:
        found = {s.get("name"): s for s in json.loads(result.stdout or "[]") if isinstance(s, dict)} if result and result.returncode == 0 else None
    except ValueError:
        found = None
    if found is None:
        return {e["name"]: ("unavailable", "brew unreachable") for e in entries}
    mapping = {"started": ("active", "started"), "scheduled": ("active", "scheduled"), "error": ("failed", "error"),
               "stopped": ("inactive", "stopped"), "none": ("inactive", "not loaded")}
    states = {}
    for e in entries:
        service = found.get(e["name"])
        if service is None:
            states[e["name"]] = ("not-found", "no such service")
            continue
        state, detail = mapping.get(service.get("status"), ("unknown", str(service.get("status"))))
        if state == "failed" and service.get("exit_code") not in (None, 0):
            detail = f"exited {service.get('exit_code')}"
        states[e["name"]] = (state, detail)
    return states


def openrc_states(entries, runner=subprocess.run):
    """``rc-service NAME status`` prints "status: started", "stopped", "crashed" and so on."""
    if not entries:
        return {}
    rc_service = find_command("rc-service")
    if not rc_service:
        return {e["name"]: ("unavailable", "no rc-service") for e in entries}
    states = {}
    for e in entries:
        result = run([rc_service, e["name"], "status"], runner)
        found = re.search(r"status:\s*(\w+)", (result.stdout if result else "") or "")
        word = found[1].lower() if found else ("not-found" if result and "does not exist" in (result.stdout or "") else "unknown")
        states[e["name"]] = {"started": ("active", "started"), "crashed": ("failed", "crashed"), "stopped": ("inactive", "stopped"),
                             "starting": ("activating", "starting"), "stopping": ("deactivating", "stopping"),
                             "not-found": ("not-found", "no such service")}.get(word, ("unknown", word))
    return states


def runit_states(entries, runner=subprocess.run):
    """``sv status NAME``: "run: NAME: (pid 1) 30s", "down: ...", "fail: ..."; non-root users often cannot read it."""
    if not entries:
        return {}
    sv = find_command("sv")
    if not sv:
        return {e["name"]: ("unavailable", "no sv") for e in entries}
    states = {}
    for e in entries:
        result = run([sv, "status", e["name"]], runner)
        text = (result.stdout if result else "") or ""
        if text.startswith("run:"):
            states[e["name"]] = ("active", "running")
        elif text.startswith("down:"):
            states[e["name"]] = ("failed" if "normally up" in text else "inactive", "down")
        elif text.startswith("fail:") or "unable to change to service directory" in text:
            states[e["name"]] = ("not-found", "no such service") if "unable to change" in text else ("failed", "fail")
        else:
            states[e["name"]] = ("unavailable", "permission denied" if "access denied" in text or not text else "unknown")
    return states


def sysv_states(entries, runner=subprocess.run):
    """``service NAME status`` (or /etc/init.d/NAME status): exit code 0 running, 3 stopped, 4 unknown (LSB)."""
    if not entries:
        return {}
    service = find_command("service")
    states = {}
    for e in entries:
        script = Path("/etc/init.d") / e["name"]
        argv = [service, e["name"], "status"] if service else [str(script), "status"] if script.exists() else None
        result = run(argv, runner) if argv else None
        code = result.returncode if result else None
        states[e["name"]] = {0: ("active", "running"), 1: ("failed", "dead, pid file left"), 2: ("failed", "dead, lock file left"),
                             3: ("inactive", "stopped")}.get(code, ("unknown", "no status") if code is not None else ("unavailable", "no init script"))
    return states


def docker_state(info):
    state = info.get("State") if isinstance(info.get("State"), dict) else {}
    status = str(state.get("Status", "unknown"))
    health = state.get("Health", {}).get("Status") if isinstance(state.get("Health"), dict) else None
    if status == "running":
        return ("failed", "unhealthy") if health == "unhealthy" else ("active", health or "running")
    if status == "restarting":
        # Docker restarts a crashing container by its restart policy and waits longer each time, so a crash loop
        # spends most of its time here. The alert's hold time keeps a single restart from paging anyone.
        count = info.get("RestartCount")
        return "failed", f"restarting (crash loop, {count} restart{'' if count == 1 else 's'})" if isinstance(count, int) and count else "restarting"
    if status == "exited":
        return exited_state(info, state)
    if status == "dead":
        return "failed", "dead"
    return "inactive", status


def exited_state(info, state):
    """An exited container: done, stopped on purpose, out of memory, or given up on by its restart policy."""
    code = state.get("ExitCode")
    if code == 0:
        return "inactive", "exited 0"
    if state.get("OOMKilled") is True:
        return "failed", f"out of memory (exited {code})"
    host = info.get("HostConfig") if isinstance(info.get("HostConfig"), dict) else {}
    policy = host.get("RestartPolicy") if isinstance(host.get("RestartPolicy"), dict) else {}
    name = policy.get("Name") or "no"
    restarts = info.get("RestartCount") if isinstance(info.get("RestartCount"), int) else 0
    limit = policy.get("MaximumRetryCount") if isinstance(policy.get("MaximumRetryCount"), int) else 0
    if name == "on-failure" and limit and restarts >= limit:
        return "failed", f"gave up after {restarts} restart{'' if restarts == 1 else 's'} (exited {code})"
    # Docker restarts these whenever they exit, unless someone stopped them: "docker stop" ends with SIGTERM
    # (143) or, after its timeout, SIGKILL (137).
    if name in {"always", "unless-stopped", "on-failure"} and code in (137, 143):
        return "inactive", "stopped"
    return "failed", f"exited {code}"


def docker_states(entries, command="docker", runner=subprocess.run):
    if not entries:
        return {}
    docker = find_command(command)
    if not docker:
        return {e["name"]: ("unavailable", "no docker") for e in entries}
    result = run([docker, "inspect", "--type", "container", "--"] + [e["name"] for e in entries], runner, keep_stderr=True)
    # A missing container still prints "[]" (and exits 1). So does a daemon that refuses this user (not in the docker
    # group: common on TrueNAS and Synology), and one that is down prints nothing. Those are "unreachable": reading
    # them as "no containers" would report every container missing.
    if result is not None and result.returncode != 0:
        error = (getattr(result, "stderr", "") or "").lower()
        if "permission denied" in error:
            return {e["name"]: ("unavailable", "docker refused this user (add it to the docker group)") for e in entries}
        if not (result.stdout or "").strip() or "cannot connect" in error or "daemon running" in error:
            return {e["name"]: ("unavailable", "docker unreachable") for e in entries}
    try:
        found = {str(c.get("Name", "")).lstrip("/"): c for c in json.loads(result.stdout or "[]") if isinstance(c, dict)} if result else None
    except ValueError:
        found = None
    if found is None:
        return {e["name"]: ("unavailable", "docker unreachable") for e in entries}
    return {e["name"]: docker_state(found[e["name"]]) if e["name"] in found else ("not-found", "no container") for e in entries}


def docker_group_rows(groups, listed, command="docker", runner=subprocess.run):
    """{index: rows} for "all containers" and Compose project entries: one row per container, named as Docker names it.
    Containers listed by name elsewhere in the file, or by an earlier group, are left out here."""
    if not groups:
        return {}
    docker = find_command(command)
    if not docker:
        return {i: [(e["label"], "unavailable", "no docker")] for i, e in groups}
    names, rows = {}, {}
    for i, entry in groups:
        argv = [docker, "ps", "--all", "--no-trunc", "--format", "{{.Names}}"]
        if entry["project"]:
            argv += ["--filter", f"label=com.docker.compose.project={entry['project']}"]
        result = run(argv, runner, keep_stderr=True)
        if result is None or result.returncode != 0:
            refused = "permission denied" in (getattr(result, "stderr", "") or "").lower()
            rows[i] = [(entry["label"], "unavailable", "docker refused this user (add it to the docker group)" if refused else "docker unreachable")]
            continue
        found = sorted({line.split(",")[0].strip() for line in (result.stdout or "").splitlines()} - {""})
        names[i] = [name for name in found if NAME_RE.fullmatch(name) and name not in listed]
        listed = listed | set(names[i])
        if not found and entry["project"]:
            rows[i] = [(entry["label"], "not-found", "no containers in this project")]
    states = docker_states([{"name": name} for found in names.values() for name in found], command, runner)
    for i, found in names.items():
        rows.setdefault(i, [(name, *states.get(name, ("unknown", "unknown"))) for name in found])
    return rows


SYSTEMD_TIME_RE = re.compile(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")


def systemd_time(value):
    """Seconds since the epoch from a ``systemctl show`` timestamp (printed in UTC, see timer_states); None if unset."""
    value = (value or "").strip()
    if value.startswith("@") and value[1:].isdigit():
        return float(value[1:])
    found = SYSTEMD_TIME_RE.search(value)
    if not found:
        return None
    return dt.datetime.strptime(found[1], "%Y-%m-%d %H:%M:%S").replace(tzinfo=dt.timezone.utc).timestamp()


def age_text(seconds):
    seconds = max(0, seconds)
    if seconds < 3600:
        return f"{int(seconds // 60)}m"
    if seconds < 2 * 86400:
        return f"{int(seconds // 3600)}h"
    return f"{int(seconds // 86400)}d"


def timer_state(timer, service, max_hours, now):
    """(state, detail) for a backup (or any job) run by a systemd timer: its last run, how it ended, and whether
    that is older than max_hours."""
    if not timer:
        return "unavailable", "systemctl unreachable"
    if timer.get("LoadState") == "not-found":
        return "not-found", "no such timer"
    last = systemd_time(timer.get("LastTriggerUSec"))
    if service.get("ActiveState") in {"active", "activating", "deactivating", "reloading"}:
        # A job that hangs (a backup waiting on a lock or a stalled network) stays active: it goes stale too.
        # A oneshot with RemainAfterExit stays active after it ran (sub-state "exited").
        started = systemd_time(service.get("ExecMainStartTimestamp")) or last
        done = service.get("SubState") == "exited"
        if max_hours and started is not None and now - started > max_hours * 3600:
            return "failed", f"stale: last run {age_text(now - started)} ago" if done else f"stale: running for {age_text(now - started)}"
        return "active", f"last run {age_text(now - started)} ago" if done and started is not None else "running now"
    result = service.get("Result", "success") or "success"
    if last is not None and result != "success":
        code = service.get("ExecMainStatus", "")
        return "failed", f"last run failed ({result}{', status ' + code if code and code != '0' else ''})"
    since = last if last is not None else systemd_time(timer.get("ActiveEnterTimestamp"))
    ago = age_text(now - last) + " ago" if last is not None else ""
    if max_hours and (since is None or now - since > max_hours * 3600):
        return "failed", f"stale: last run {ago}" if last is not None else "never ran"
    if timer.get("ActiveState") != "active":
        return "inactive", f"timer stopped, last run {ago}" if last is not None else "timer stopped"
    return ("active", f"last run {ago}") if last is not None else ("inactive", "waiting for its first run")


def timer_states(entries, runner=subprocess.run, now=None):
    """``systemctl show`` for each timer and the unit it starts, in one scope; returns {timer: (state, detail)}."""
    if not entries:
        return {}
    systemctl = find_command("systemctl")
    if not systemctl:
        return {e["name"]: ("unavailable", "no systemctl") for e in entries}
    now = time_now() if now is None else now
    # Timestamps in UTC and English, whatever the node's time zone and language.
    env = {**os.environ, "TZ": "UTC", "LC_ALL": "C"}
    base = [systemctl] + (["--user"] if entries[0]["scope"] == "user" else []) + ["show", "--no-pager"]

    def show(unit, properties):
        result = run(base + ["--property=" + properties, "--", unit], runner, env=env)
        return dict(line.split("=", 1) for line in (result.stdout if result else "").splitlines() if "=" in line)
    states = {}
    for entry in entries:
        name = entry["name"] if entry["name"].endswith(".timer") else entry["name"] + ".timer"
        timer = show(name, "Id,LoadState,ActiveState,Unit,LastTriggerUSec,ActiveEnterTimestamp")
        unit = timer.get("Unit", "")
        service = show(unit, "Id,ActiveState,SubState,Result,ExecMainStatus,ExecMainStartTimestamp") if UNIT_RE.fullmatch(unit) and not unit.startswith("-") else {}
        states[entry["name"]] = timer_state(timer, service, entry["max_hours"], now)
    return states


# Run in a child process with run()'s timeout: a stale NFS or SMB mount can block stat() for ever.
STAT_CODE = """import os, sys
try:
    print(os.stat(sys.argv[1]).st_mtime)
except FileNotFoundError:
    print("missing")
except PermissionError:
    print("denied")
except OSError:
    print("error")
"""


def file_state(path, max_hours, now, runner=subprocess.run):
    """(state, detail) for a file a backup job touches (or a folder it writes into): failed once it is older than max_hours."""
    result = run([sys.executable or "python3", "-I", "-c", STAT_CODE, path], runner)
    answer = (result.stdout or "").strip() if result and result.returncode == 0 else ""
    if not answer:
        return "unavailable", "timed out" if result is None else "cannot read"
    if answer in {"missing", "denied", "error"}:
        return {"missing": ("not-found", "no such file"), "denied": ("unavailable", "permission denied")}.get(answer, ("unavailable", "cannot read"))
    try:
        modified = float(answer)
    except ValueError:
        return "unavailable", "cannot read"
    ago = age_text(now - modified) + " ago"
    return ("failed", f"stale: updated {ago}") if now - modified > max_hours * 3600 else ("active", f"updated {ago}")


def time_now():
    return dt.datetime.now(dt.timezone.utc).timestamp()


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


def collect(config, runner=subprocess.run, now=None):
    services = config["services"]
    now = time_now() if now is None else now

    def of(kind, scope=None):
        return [e for e in services if e["type"] == kind and (scope is None or e["scope"] == scope) and e["name"] != "*"]
    states = {}
    for scope in ("system", "user"):
        states.update({("systemd", scope, k): v for k, v in systemd_states(of("systemd", scope), runner).items()})
    for scope in ("system", "user"):
        states.update({("launchd", scope, k): v for k, v in launchd_states(of("launchd", scope), runner).items()})
        states.update({("timer", scope, k): v for k, v in timer_states(of("timer", scope), runner, now).items()})
    states.update({("file", "system", e["name"]): file_state(e["name"], e["max_hours"], now, runner) for e in of("file")})
    for kind, reader in (("brew", brew_states), ("openrc", openrc_states), ("runit", runit_states), ("sysv", sysv_states)):
        states.update({(kind, "system", k): v for k, v in reader(of(kind), runner).items()})
    states.update({("docker", "system", k): v for k, v in docker_states(of("docker"), config["commands"]["docker"], runner).items()})
    states.update({("pm2", "system", k): v for k, v in pm2_states(of("pm2"), config["commands"]["pm2"], runner).items()})
    # "command" entries report whether a tool is installed (shown as Installed / Not installed).
    states.update({("command", "system", e["name"]): ("installed" if find_command(e["name"]) else "unavailable", "readiness") for e in of("command")})
    groups = [(i, e) for i, e in enumerate(services) if e["type"] == "docker" and e["name"] == "*"]
    expanded = docker_group_rows(groups, {e["name"] for e in of("docker")}, config["commands"]["docker"], runner)
    rows = []
    for i, e in enumerate(services):
        rows += expanded.get(i, []) if i in expanded else [(e["label"], *states.get((e["type"], e["scope"], e["name"]), ("unknown", "unknown")))]
    return rows[:MAX_ROWS]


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
