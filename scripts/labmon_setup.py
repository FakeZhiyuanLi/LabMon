#!/usr/bin/env python3
"""Can LabMon run here, and what can it monitor? The first thing an agent runs when setting up LabMon.

    labmon setup check [--json]            this machine as the hub, and every device on its tailnet
    labmon setup ssh-check USER@HOST [--port N] [--json]
                                           a machine without Tailscale, over your own SSH access
    labmon setup acl [--json]              Tailscale grants that let only the hub read the nodes

``check`` changes nothing. It reports a verdict (compatible, compatible with
warnings, or incompatible), every check with a fix, each tailnet device with
whether and how LabMon can monitor it, and the questions to ask the owner
before installing. ``ssh-check`` connects once with your SSH settings
(BatchMode, strict host-key checking: the host must already be in
known_hosts) and runs a small read-only probe with Python. SETUP.md explains
how an agent uses both. Standard library only, Python 3.9+.
"""
from __future__ import annotations

import argparse
import errno
import json
import os
from pathlib import Path
import platform
import re
import shutil
import socket
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from labmon_config import BIND_TAILSCALE, ConfigError, access_problems, load_config, tailscale_binary  # noqa: E402

MIN_PYTHON = (3, 9)
PORT = 8187
MIN_FREE_BYTES = 1024 ** 3
SUPPORTED_SYSTEMS = {"linux": "Linux", "macos": "macOS"}
DEVICE_NOTES = {
    "windows": "Windows is not supported as a node yet. You can still watch its services with a health check (http or tcp) on the dashboard.",
    "ios": "A phone or tablet, not a server. It appears on the Tailnet page, with its key expiry.",
    "android": "A phone or tablet, not a server. It appears on the Tailnet page, with its key expiry.",
    "tvos": "A TV box, not a server. It appears on the Tailnet page.",
    "freebsd": "BSD is not supported yet. It appears on the Tailnet page.",
    "openbsd": "BSD is not supported yet. It appears on the Tailnet page.",
}
TAILSCALE_DOWNLOAD = "https://tailscale.com/download"
# Names that usually mean an appliance (a KVM, router, camera...): Linux inside, but no Python or Glances to install.
APPLIANCE = re.compile(r"(kvm|router|gateway|unifi|udm|opnsense|pfsense|openwrt|nvr|camera|cam-|printer|switch|ap-)", re.I)


def run(argv, timeout=10):
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None


class Report:
    def __init__(self):
        self.checks, self.questions = [], []

    def add(self, ident, level, message, fix=""):
        """level: ok, info, warn (works, but read this) or blocker (LabMon cannot be set up until it is fixed)."""
        self.checks.append({"id": ident, "level": level, "message": message, **({"fix": fix} if fix else {})})

    def ask(self, ident, question, why, options=None):
        self.questions.append({"id": ident, "question": question, "why": why, **({"options": options} if options else {})})

    def verdict(self):
        levels = {c["level"] for c in self.checks}
        return "incompatible" if "blocker" in levels else "compatible_with_warnings" if "warn" in levels else "compatible"


# ---- the hub --------------------------------------------------------------------------------

def check_system(report):
    system = platform.system()
    if system == "Linux":
        release = platform.release()
        if "microsoft" in release.lower():
            report.add("system", "warn", "Linux under WSL on Windows.",
                       "It works while Windows is on and WSL runs, with Tailscale installed inside WSL. A small always-on Linux "
                       "machine or a Mac is a better hub.")
        else:
            report.add("system", "ok", f"Linux {release} ({platform.machine()}).")
    elif system == "Darwin":
        report.add("system", "ok", f"macOS {platform.mac_ver()[0]} ({platform.machine()}).")
        report.add("macos-login", "info", "On macOS the hub runs while you are logged in (it is a LaunchAgent).",
                   "Keep this Mac logged in, or choose an always-on Linux machine as the hub.")
    else:
        report.add("system", "blocker", f"{system} cannot run the LabMon hub; it needs Linux or macOS.",
                   "Run the hub on a Linux machine (a Raspberry Pi is enough) or a Mac on the same tailnet.")
    if sys.version_info[:2] < MIN_PYTHON:
        report.add("python", "blocker", f"Python {platform.python_version()} is too old; LabMon needs 3.9 or newer.",
                   "Install a newer python3 (the system package, Homebrew, or python.org) and run this again with it.")
    else:
        report.add("python", "ok", f"Python {platform.python_version()} at {sys.executable}.")
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        report.add("user", "warn", "Running as root.", "Install LabMon as your normal user; it needs no root.")


def magicdns_enabled(status):
    """Whether MagicDNS is on, from ``tailscale status --json``.

    CurrentTailnet.MagicDNSEnabled is the answer. Tailscale fills in MagicDNSSuffix and DNSName even when MagicDNS is
    off, so they are only a fallback for versions without that field (an empty name still means no MagicDNS)."""
    enabled = (status.get("CurrentTailnet") or {}).get("MagicDNSEnabled")
    if isinstance(enabled, bool):
        return enabled
    return bool(status.get("MagicDNSSuffix")) and bool(str((status.get("Self") or {}).get("DNSName") or "").rstrip("."))


def check_tailscale(report):
    """Returns the parsed ``tailscale status --json`` or None."""
    binary = tailscale_binary()
    if not binary:
        report.add("tailscale", "warn", "Tailscale is not installed on this machine.",
                   f"Recommended: install Tailscale ({TAILSCALE_DOWNLOAD}), log in, and run this again. LabMon then serves the "
                   "dashboard on your tailnet and uses Tailscale to know who is asking. Without Tailscale, LabMon can still "
                   "run: `deploy/install-hub.sh --no-tailscale` serves it on 127.0.0.1 only, you open it through an SSH "
                   "tunnel, and machines are added over SSH (`node_enroll.py ssh-add`). Ask the owner which they want.")
        return None
    result = run([binary, "status", "--json"])
    try:
        status = json.loads(result.stdout) if result and result.stdout.strip() else None
    except ValueError:
        status = None
    if not isinstance(status, dict):
        report.add("tailscale", "blocker", "Tailscale is installed but did not answer.", "Start Tailscale (open the app or run "
                   "`sudo systemctl start tailscaled`), log in, and run this again.")
        return None
    if status.get("BackendState") != "Running":
        report.add("tailscale", "blocker", f"Tailscale is not connected (state: {status.get('BackendState')}).",
                   "Run `tailscale up` (or open the Tailscale app) and log in, then run this again.")
        return status
    me = status.get("Self") or {}
    report.add("tailscale", "ok", f"Tailscale is connected as {str(me.get('DNSName', '')).rstrip('.') or me.get('HostName')}.")
    if not magicdns_enabled(status):
        report.add("magicdns", "warn", "MagicDNS is off, so tailnet names such as the dashboard URL and the agent hook URL "
                   "will not resolve.",
                   "Turn on MagicDNS in the Tailscale admin console (DNS page, \"Enable MagicDNS\"), then run this again. "
                   "Otherwise the config must be written by hand and the dashboard opened by IP address.")
    if me.get("Tags"):
        report.add("tagged", "warn", "This machine is a tagged device, so the installer cannot tell whose it is.",
                   "Name the owner's Tailscale login for the access policy (the question below), then run "
                   "`deploy/install-hub.sh --owner LOGIN`.")
        report.ask("owner-login", "Which Tailscale login (user@example.com) should be allowed to change LabMon?",
                   "This hub is a tagged device, so the installer cannot fill in its owner.")
    return status


def check_service_manager(report):
    system = platform.system()
    if system == "Darwin":
        report.add("service-manager", "ok", "launchd is available; the hub becomes a LaunchAgent.")
        return
    if system != "Linux":
        return
    systemctl = shutil.which("systemctl")
    user_ok = systemctl and (run([systemctl, "--user", "show-environment"]) or subprocess.CompletedProcess([], 1)).returncode == 0
    if user_ok:
        report.add("service-manager", "ok", "systemd user services are available; the hub becomes a user service.")
        loginctl = shutil.which("loginctl")
        linger = run([loginctl, "show-user", os.environ.get("USER", ""), "--property=Linger"]) if loginctl else None
        if linger and "Linger=no" in (linger.stdout or ""):
            report.add("linger", "info", "Lingering is off, so the hub would stop when you log out.",
                       'Run `loginctl enable-linger "$(id -un)"`. If it says "Access denied" (common on minimal and cloud '
                       'images), the owner runs `sudo loginctl enable-linger USER` once.')
    else:
        report.add("service-manager", "warn", "No systemd user session (common in containers and on Alpine or Void).",
                   "The installer cannot create a service here. Run `python3 scripts/serve.py` under your own supervisor "
                   "(OpenRC, runit, s6, tmux), or choose another machine as the hub.")


def check_port_and_install(report, status):
    config = Path("~/.config/labmon/config.json").expanduser()
    port = PORT
    address = ((status or {}).get("Self") or {}).get("TailscaleIPs", ["127.0.0.1"])[0] if status else "127.0.0.1"
    if config.exists():
        report.add("existing", "info", f"LabMon is already set up here ({config}).",
                   "Treat this as an update: pull the new code and re-run deploy/install-hub.sh; it keeps the config. "
                   "`labmon status` shows whether the running hub is healthy.")
        try:
            installed = load_config(config)
            port = installed.port
            address = address if installed.bind == BIND_TAILSCALE else installed.bind
            for problem, fix in access_problems(installed):
                report.add("access", "warn", problem, fix)
        except ConfigError as error:
            report.add("config", "warn", f"The existing config is not valid: {error}", "Fix it before restarting the hub.")
    if ":" in address:
        address = "127.0.0.1"
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind((address, port))
        report.add("port", "ok", f"Port {port} is free.")
    except OSError as error:
        level = "info" if config.exists() else "warn"
        why = "already in use" if getattr(error, "errno", None) in (errno.EADDRINUSE,) else f"not usable ({error.strerror})"
        report.add("port", level, f"Port {port} on {address} is {why}.",
                   "If it is LabMon, this is an update. Otherwise set another \"port\" in the config before starting the hub.")
    state = Path("~/.local/state").expanduser()
    target = state if state.exists() else Path.home()
    free = shutil.disk_usage(target).free
    if free < MIN_FREE_BYTES:
        report.add("disk", "warn", f"Only {free // 1024 ** 2} MB free in {target}.", "LabMon keeps up to a few hundred MB of history; free some space.")
    else:
        report.add("disk", "ok", f"{free // 1024 ** 3} GB free for LabMon's data.")
    for tool, why in (("ssh", "adding nodes"), ("ssh-keygen", "the hub's monitoring key for SSH nodes"), ("git", "updates")):
        if not shutil.which(tool):
            report.add(tool, "warn" if tool != "git" else "info", f"{tool} is not installed; it is needed for {why}.", f"Install {tool}.")
    check_ssh_key(report)


def check_ssh_key(report, runner=None):
    """Enrolling a node puts the owner's public key on it, so the hub needs a key pair."""
    if not shutil.which("ssh"):
        return
    result = (runner or run)(["ssh", "-G", "localhost"])
    files = [Path(line.partition(" ")[2]).expanduser() for line in (result.stdout if result else "").splitlines() if line.startswith("identityfile ")]
    if any(f.with_name(f.name + ".pub").exists() for f in files):
        report.add("ssh-key", "ok", "An SSH key pair is ready for enrolling nodes.")
    else:
        report.add("ssh-key", "warn", "This user has no SSH key pair, which enrolling a node needs.",
                   "Create one with `ssh-keygen -t ed25519` (ask the owner whether to protect it with a passphrase).")


# ---- what can be monitored ---------------------------------------------------------------------

def registered_nodes():
    """Names LabMon already monitors here (from an existing registry), if any."""
    try:
        document = json.loads(Path("~/.config/labmon/nodes.json").expanduser().read_text())
    except (OSError, ValueError):
        return set()
    return {str(n.get(k)).lower() for n in document.get("nodes", []) if isinstance(n, dict) for k in ("id", "hostname") if n.get(k)}


def classify(peer, is_self=False, monitored=frozenset()):
    os_name = str(peer.get("OS") or "").strip()
    key = os_name.lower()
    name = str(peer.get("DNSName") or "").rstrip(".").split(".")[0] or str(peer.get("HostName") or "?")
    device = {"name": name, "hostname": peer.get("HostName"), "os": os_name or "unknown", "online": bool(peer.get("Online")) or is_self,
              "address": (peer.get("TailscaleIPs") or [None])[0], "tags": peer.get("Tags") or [], "self": is_self}
    if key in ("linux", "macos"):
        device.update(supported=True, how="tailscale",
                      note=("This machine: also the hub. Enroll it as a node to see its own vitals." if is_self else
                            f"{SUPPORTED_SYSTEMS[key]}: enroll it as a Tailscale node (Glances bound to its tailnet address)."))
        if not device["online"]:
            device["note"] += " It is offline now, so enrollment must wait until it is on."
        if APPLIANCE.search(f"{name} {peer.get('HostName') or ''}"):
            device.update(appliance=True)
            device["note"] += " Its name suggests an appliance (KVM, router, camera...), which usually cannot run Python: ask before trying."
    else:
        device.update(supported=False, how=None, note=DEVICE_NOTES.get(key, f"{os_name or 'This system'} is not supported as a node."))
    device["monitored"] = name.lower() in monitored or str(peer.get("HostName") or "").lower() in monitored
    if device["monitored"]:
        device["note"] = "Already monitored by LabMon here."
    return device


def devices(status):
    if not status or status.get("BackendState") != "Running":
        return []
    monitored = registered_nodes()
    found = [classify(status.get("Self") or {}, is_self=True, monitored=monitored)]
    found += [classify(peer, monitored=monitored) for peer in (status.get("Peer") or {}).values()]
    return sorted(found, key=lambda d: (not d["self"], not d["supported"], d["name"]))


def check(status=None, run_checks=True):
    report = Report()
    if run_checks:
        check_system(report)
        status = check_tailscale(report)
        check_service_manager(report)
        check_port_and_install(report, status)
    found = devices(status)
    supported = [d for d in found if d["supported"] and not d["monitored"]]
    if supported:
        report.ask("nodes", "Which of these machines should LabMon monitor?", "Each one is enrolled with your approval; "
                   "nothing is installed on a machine you do not pick.", [d["name"] for d in supported])
    report.ask("ssh-nodes", "Are there machines without Tailscale (a VPS, a NAS, a Raspberry Pi on your LAN) to add over SSH?",
               "They need Linux or macOS with Python 3.9+, and your SSH access once. `labmon setup ssh-check USER@HOST` checks one.")
    report.ask("alerts", "Do you want alerts on your phone? LabMon can send them with ntfy, Discord, Slack, Gotify, "
               "Telegram, email or a webhook.",
               "Alerts appear on the dashboard either way. A target holds a secret (a topic URL or token); it goes only into the "
               "config file on the hub.", ["ntfy", "Discord or Slack", "Telegram", "Email", "Other webhook", "Not now"])
    report.ask("viewers", "Should anyone besides you see or change the dashboard?", "By default only your Tailscale login can "
               "change things. Others can be given read, propose or write access.")
    return {"verdict": report.verdict(), "role": "hub", "checks": report.checks, "devices": found, "questions": report.questions,
            "next": {"compatible": "Ask the questions, then run deploy/install-hub.sh (SETUP.md, step 3).",
                     "compatible_with_warnings": "Tell the owner about each warning, ask the questions, then install (SETUP.md, step 3).",
                     "incompatible": "Stop. Tell the owner what is blocking and the fix for each; install nothing."}[report.verdict()]}


# ---- a machine over SSH ----------------------------------------------------------------------------

# Runs with the machine's python3, which may be as old as 3.6 (Rocky and RHEL 8), so it uses nothing newer. When
# that python3 is older than 3.9 it looks for a python3.9 to python3.14 the same way ssh-add's BOOTSTRAP does
# (scripts/node_ssh.py), and reports the one ssh-add would use.
PROBE = r'''
import json, os, platform, shutil, subprocess, sys
MINIMUM = (3, 9)
info = {"system": platform.system(), "release": platform.release(), "machine": platform.machine(),
        "python": platform.python_version(), "proc": os.path.exists("/proc/stat"), "user": os.environ.get("USER") or "",
        "busybox": os.path.realpath(shutil.which("sh") or "/bin/sh").endswith("busybox"),
        "init": "systemd" if os.path.isdir("/run/systemd/system") else "openrc" if shutil.which("rc-service") else
                "runit" if shutil.which("sv") else "launchd" if platform.system() == "Darwin" else "unknown",
        "containers": [t for t in ("docker", "podman", "incus") if shutil.which(t)],
        "free": shutil.disk_usage(os.path.expanduser("~")).free, "newerPython": None,
        "appliance": "Unraid" if os.path.exists("/etc/unraid-version") else "TrueNAS" if os.path.exists("/usr/bin/midclt") else None}
if sys.version_info[:2] < MINIMUM:
    search = os.pathsep.join([os.environ.get("PATH", ""), os.path.expanduser("~/.local/bin"), "/usr/local/bin", "/opt/homebrew/bin"])
    for name in ("python3.14", "python3.13", "python3.12", "python3.11", "python3.10", "python3.9"):
        found = shutil.which(name, path=search)
        if not found:
            continue
        try:
            version = subprocess.check_output([found, "-c", "import platform; print(platform.python_version())"],
                                              stderr=subprocess.DEVNULL, universal_newlines=True, timeout=10).strip()
            if tuple(int(x) for x in version.split(".")[:2]) >= MINIMUM:
                info["newerPython"] = {"name": name, "path": found, "version": version}
                break
        except (OSError, ValueError, subprocess.SubprocessError):
            continue
print(json.dumps(info))
'''


def python_version(text):
    """(major, minor) from a version string such as "3.6.8"; (0,) when there is none."""
    return tuple(int(x) for x in re.findall(r"\d+", text or "0")[:2]) or (0,)


def evaluate_remote(info):
    report = Report()
    system = info.get("system")
    if system not in ("Linux", "Darwin"):
        report.add("system", "blocker", f"{system} is not supported as a node; LabMon reads Linux and macOS.")
    elif system == "Linux" and not info.get("proc"):
        report.add("system", "blocker", "This Linux has no /proc, which the reader needs.")
    else:
        report.add("system", "ok", f"{'macOS' if system == 'Darwin' else 'Linux'} {info.get('release')} ({info.get('machine')}).")
    newer = info.get("newerPython") or {}
    if python_version(info.get("python")) < MIN_PYTHON and python_version(newer.get("version")) >= MIN_PYTHON:
        report.add("python", "info", f"python3 there is {info.get('python')}, too old for the reader, but {newer.get('name')} "
                                     f"({newer.get('version')}) is installed: ssh-add will use it.")
    elif python_version(info.get("python")) < MIN_PYTHON:
        report.add("python", "blocker", f"Python {info.get('python')} is too old; the reader needs 3.9+.",
                   "Install a python3.9 to python3.14 there (for example: sudo dnf install python3.12, or sudo apt install "
                   "python3.11). It can sit next to the old python3: ssh-add finds it by name. Then run ssh-check again.")
    else:
        report.add("python", "ok", f"Python {info.get('python')}.")
    if info.get("busybox"):
        report.add("busybox", "info", "A BusyBox system: readings work; `who` and `last` may be missing, so logins may not show.")
    report.add("services", "info", f"Services can come from {info.get('init')}" + (f"; containers from {', '.join(info['containers'])}" if info.get("containers") else "") + ".")
    if system == "Darwin":
        report.add("remote-login", "info", "macOS: Remote Login must stay on for the hub to read it.")
    if info.get("appliance") in APPLIANCE_AGENT_DIR:
        report.add("appliance", "info", f"{info['appliance']}: the home folder does not survive a reboot or an update, so "
                                        f"ssh-add needs --agent-dir {APPLIANCE_AGENT_DIR[info['appliance']]} (see the guide's "
                                        "NAS appliances page).")
    return report


# Where an appliance keeps files across a reboot (Unraid) or a system update (TrueNAS: a dataset on a pool).
APPLIANCE_AGENT_DIR = {"Unraid": "/boot/config/labmon", "TrueNAS": "/mnt/<pool>/labmon"}


def ssh_check(target, port=22, runner=subprocess.run):
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}@[A-Za-z0-9.-]{1,253}", target or ""):
        return {"verdict": "incompatible", "role": "ssh-node", "target": target, "checks": [
            {"id": "target", "level": "blocker", "message": "Give the target as user@host (no SSH aliases)."}]}
    # UpdateHostKeys=no: a check leaves your known_hosts as it is (OpenSSH 8.5+ may otherwise add the machine's other keys).
    argv = ["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "UpdateHostKeys=no", "-o", "ConnectTimeout=8",
            "-p", str(port), target, "python3 -"]
    try:
        result = runner(argv, input=PROBE, capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        result = subprocess.CompletedProcess(argv, 255, "", str(error))
    report = Report()
    if result.returncode != 0:
        error = (result.stderr or "").strip().splitlines()[-1:] or [""]
        if "Host key verification failed" in result.stderr or "No ED25519 host key" in result.stderr or "host key" in result.stderr.lower():
            report.add("host-key", "blocker", f"{target}'s host key is not known yet.",
                       f"Connect once yourself (`ssh -p {port} {target}`), compare the fingerprint with the machine, accept it, then run this again.")
        elif "Permission denied" in result.stderr:
            report.add("ssh", "blocker", f"Your SSH key is not accepted by {target}.", "Set up key-based SSH access for that user first.")
        elif result.returncode == 127 or "python3: command not found" in result.stderr or "not found" in error[0]:
            report.add("python", "blocker", f"{target} has no python3.", "Install python3 (3.9+) there; the reader needs it.")
        else:
            report.add("ssh", "blocker", f"Could not connect to {target}: {error[0][:200]}", "Check the address, the port and that SSH runs there.")
        return {"verdict": "incompatible", "role": "ssh-node", "target": target, "checks": report.checks}
    try:
        info = json.loads(result.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"verdict": "incompatible", "role": "ssh-node", "target": target, "checks": [
            {"id": "probe", "level": "blocker", "message": "The machine answered, but not with the probe's result.",
             "fix": "Your key there may run a fixed command (for example after enrolling that machine as a Tailscale node, "
                    "your key only prints LabMon's manifest). Use an account or key with a normal shell."}]}
    report = evaluate_remote(info)
    add = f"python3 scripts/node_enroll.py ssh-add <id> --target {target} --role \"...\"" + (f" --port {port}" if port != 22 else "")
    add += f" --agent-dir {APPLIANCE_AGENT_DIR[info['appliance']]}" if info.get("appliance") in APPLIANCE_AGENT_DIR else ""
    return {"verdict": report.verdict(), "role": "ssh-node", "target": target, "machine": info, "checks": report.checks,
            "next": f"{add} --check. Show the owner its summary and host-key fingerprint; only if they approve, run it again "
                    "with --yes instead of --check." if report.verdict() != "incompatible" else
                    "Stop. Tell the owner what is blocking."}


# ---- output ------------------------------------------------------------------------------------------

SYMBOL = {"ok": "ok", "info": "note", "warn": "WARN", "blocker": "BLOCKER"}


def text(result):
    lines = [f"Verdict: {result['verdict'].replace('_', ' ')}"]
    for c in result.get("checks", []):
        lines.append(f"  [{SYMBOL[c['level']]:>7}] {c['message']}" + (f"\n            fix: {c['fix']}" if c.get("fix") else ""))
    if result.get("devices"):
        lines.append("Devices on the tailnet:")
        for d in result["devices"]:
            lines.append(f"  {'yes' if d['supported'] else 'no ':>3}  {d['name']:<20} {d['os']:<8} {'online ' if d['online'] else 'offline'}  {d['note']}")
    if result.get("questions"):
        lines.append("Ask the owner:")
        lines += [f"  - {q['question']}" for q in result["questions"]]
    if result.get("next"):
        lines.append(f"Next: {result['next']}")
    return "\n".join(lines)


def acl_rule(*, hub_node, hub_ip, nodes, collector_port, dashboard_port, logins=()):
    """Tailscale grants for this hub: the hub reads each Tailscale node's collector, and
    the people in the access policy (or every member) reach the dashboard. A pure
    function of the config, the registry and the hub's address; it changes nothing."""
    hosts = {f"labmon-{hub_node}": f"{hub_ip}/32"}
    collectors = []
    for node in nodes:
        if node.get("transport") == "ssh" or not node.get("tailscale_ipv4"):
            continue  # SSH nodes are read over SSH, through your own rules for port 22
        name = f"labmon-{node['id']}"
        if name in hosts:
            continue
        hosts[name] = f"{node['tailscale_ipv4']}/32"
        collectors.append(name)
    people = sorted(login for login in logins if "@" in login or login.startswith("tag:")) or ["autogroup:member"]
    grants = [{"src": people, "dst": [f"labmon-{hub_node}"], "ip": [f"tcp:{dashboard_port}"]}]
    if collectors:
        grants.append({"src": [f"labmon-{hub_node}"], "dst": collectors, "ip": [f"tcp:{collector_port}"]})
    return {
        "policy": {"hosts": hosts, "grants": grants},
        "collectors": collectors,
        "notes": [
            "Add these hosts and grants to your tailnet policy file (Tailscale admin console, Access controls). "
            "LabMon never edits it.",
            "Grants only add access. They restrict the collectors only if no broader rule remains: the default "
            "policy has a rule that lets every device reach every port, so replace that rule with the access "
            "you actually use before relying on this.",
            "Each collector added from a bundle also has its own password, so it refuses other callers even "
            "while the policy is open. Nodes added before LabMon 0.4.1 have none: give one with `node_enroll.py update-bundle <id> --rekey`, then run `prepare_node.py update` on the node.",
            "Run this again after you add or remove a node.",
        ],
    }


def acl(config_file=None, runner=subprocess.run):
    from labmon_config import resolve_bind
    from node_registry import is_monitored, load_registry
    config = load_config(config_file)
    if config.bind != BIND_TAILSCALE:
        raise ConfigError(f"this hub binds to {config.bind}, not to Tailscale, so there are no tailnet grants to write")
    document = load_registry(config.registry) if Path(config.registry).exists() else {"nodes": []}
    logins = [login for login, _role in config.access.users]
    return acl_rule(hub_node=config.hub_node, hub_ip=resolve_bind(config, runner), collector_port=config.collector_port,
                    dashboard_port=config.port, logins=logins, nodes=[n for n in document["nodes"] if is_monitored(n)])


def acl_text(result):
    lines = ["Tailscale grants for LabMon (paste into your tailnet policy file):", "",
             json.dumps(result["policy"], indent=2), ""]
    return "\n".join(lines + [f"- {note}" for note in result["notes"]])


def main(argv=None):
    parser = argparse.ArgumentParser(prog="labmon setup", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    c = sub.add_parser("check", help="this machine as the hub, and every tailnet device")
    c.add_argument("--json", action="store_true")
    s = sub.add_parser("ssh-check", help="a machine without Tailscale, over your SSH access")
    s.add_argument("target", help="user@host")
    s.add_argument("--port", type=int, default=22)
    s.add_argument("--json", action="store_true")
    a = sub.add_parser("acl", help="Tailscale grants that let only the hub read the nodes' collectors")
    a.add_argument("--config", help="LabMon config file (default: $LABMON_CONFIG or ~/.config/labmon/config.json)")
    a.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "acl":
        try:
            result = acl(args.config)
        except ConfigError as error:
            print(f"labmon: {error}", file=sys.stderr)
            return 1
        print(json.dumps(result, indent=2) if args.json else acl_text(result))
        return 0
    result = check() if args.command == "check" else ssh_check(args.target, args.port)
    print(json.dumps(result, indent=2) if args.json else text(result))
    return 2 if result["verdict"] == "incompatible" else 0


if __name__ == "__main__":
    sys.exit(main())
