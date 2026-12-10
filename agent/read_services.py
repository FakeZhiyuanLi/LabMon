#!/usr/bin/env python3
"""Report the state of an explicit list of services for the LabMon hub.

Glances runs this as its ``[amp_services]`` command. It reads a small JSON
list of services and prints one line per entry in the format the hub expects.
Sources: systemd units, launchd jobs and Homebrew services (macOS), OpenRC,
runit and SysV init scripts (Linux without systemd, e.g. Alpine, Void,
BusyBox-based NAS systems), Docker containers and pm2 apps::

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
EXTRA_PATH = ("~/.local/bin", "/usr/local/bin", "/opt/homebrew/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin")
UNIT_RE = re.compile(r"^[A-Za-z0-9@_.:\\-]{1,200}$")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
TYPES = {"systemd": "unit", "launchd": "job", "brew": "formula", "openrc": "service", "runit": "service", "sysv": "service",
         "docker": "container", "pm2": "app", "command": "command"}
SCOPED = {"systemd", "launchd"}  # "scope": "user" means the user's systemd manager or the user's launchd (GUI) domain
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
    Docker containers and pm2 apps."""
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


def _entry(entry, index):
    if not isinstance(entry, dict) or entry.get("type") not in TYPES:
        raise ServicesConfigError(f"services[{index}] needs a type: " + ", ".join(TYPES))
    key = TYPES[entry["type"]]
    name = entry.get(key)
    pattern = UNIT_RE if key == "unit" else FORMULA_RE if key == "formula" else NAME_RE
    absolute = key == "command" and isinstance(name, str) and ABSOLUTE_RE.fullmatch(name) and ".." not in name
    if not isinstance(name, str) or not (pattern.fullmatch(name) or absolute) or name.startswith("-"):
        raise ServicesConfigError(f"services[{index}].{key} is not a valid name")
    scope = entry.get("scope", "system")
    if scope not in {"system", "user"} or (scope == "user" and entry["type"] not in SCOPED):
        raise ServicesConfigError(f"services[{index}].scope must be system or user (systemd and launchd only)")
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


def run(argv, runner=subprocess.run, keep_stderr=False):
    try:
        return runner(argv, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE if keep_stderr else subprocess.DEVNULL,
                      stdin=subprocess.DEVNULL, timeout=COMMAND_TIMEOUT, check=False)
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
    for scope in ("system", "user"):
        states.update({("launchd", scope, k): v for k, v in launchd_states(of("launchd", scope), runner).items()})
    for kind, reader in (("brew", brew_states), ("openrc", openrc_states), ("runit", runit_states), ("sysv", sysv_states)):
        states.update({(kind, "system", k): v for k, v in reader(of(kind), runner).items()})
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
