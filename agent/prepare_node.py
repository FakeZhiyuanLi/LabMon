#!/usr/bin/env python3
"""Prepare this device to be enrolled into a LabMon hub.

Runs ON THE NEW DEVICE, as the user who will own the collector. It never
changes the hub: it installs node-side pieces and writes an evidence manifest.
The hub operator later pulls that manifest over SSH, checks it against their
own observations, and approves enrollment there.

Commands (all print JSON):
  check     read-only preflight
  install   idempotent install of SSH access, Glances collector, service list
  manifest  write the evidence manifest for the hub to pull
  all       check, install, manifest
  update    with an update bundle (node_enroll.py update-bundle on the hub): reinstall the readers, Glances
            and its settings on a node that is already enrolled; SSH keys are left alone
  restrict-key  limit the bundle's key to reading the manifest (older bundles carried the owner's own key)
  remove-key    delete the enrollment key line this script added (after the hub approved the node)

Enrollment and update bundles expire after a day; restrict-key and remove-key work with any bundle, however old.

Python 3.9+ standard library only, so it runs on a stock macOS or Linux install.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

BUNDLE = Path(__file__).resolve().parent
HOME = Path.home()
AGENT_DIR = HOME / ".local/share/labmon-agent"
SERVICES_CONFIG = HOME / ".config/labmon-agent/services.json"
STATE_DIR = HOME / ".local/state/labmon-agent"
MANIFEST = STATE_DIR / "manifest.json"
LAUNCHD_LABEL = "local.labmon.agent"
SYSTEMD_UNIT = "labmon-agent.service"
# Beyond PATH: the macOS CLI and Homebrew places, and NAS packages (Synology's package, the Unraid plugin).
TAILSCALE_CANDIDATES = ("tailscale", "/usr/local/bin/tailscale", "/opt/homebrew/bin/tailscale",
                        "/usr/local/sbin/tailscale", "/var/packages/Tailscale/target/bin/tailscale",
                        "/Applications/Tailscale.app/Contents/MacOS/Tailscale")
NODEKEY = re.compile(r"^nodekey:[a-f0-9]{64}$")
# Only what the hub reads (system answers the enrollment probe); every other plugin stays off.
GLANCES_PLUGINS = "cpu,mem,load,network,fs,sensors,uptime,system,amps"
GLANCES_FS_ALLOW = "zfs,fuse.mergerfs,fuse.shfs"
# The hub marks service states stale after 90 seconds, so 30 is fresh enough at half the cost.
SERVICES_REFRESH_SECONDS = 30
COMMAND_TIMEOUT = 30
PIP_TIMEOUT = 600
# Glances releases without known vulnerabilities need Python 3.10. An older Python can only run
# Glances 4.4.1 (see payload/glances-requirements.txt), so the collector prefers a newer interpreter.
SAFE_PYTHON = (3, 10)
NEWER_PYTHONS = ("python3.14", "python3.13", "python3.12", "python3.11", "python3.10")
MIN_PYTHON = (3, 9)
COLLECTOR_START_SECONDS = 20  # Glances takes a few seconds to listen after a (re)start
PYTHON_DIRS = ("~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin")  # often missing from PATH over SSH
MANIFEST_MARK = "labmon-agent/manifest.json"
UFW_CONFIG = Path("/etc/ufw/ufw.conf")  # readable without root, unlike `ufw status`
NIXOS_MARK = Path("/etc/NIXOS")


class PrepareError(Exception):
    pass


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def run(argv, timeout=COMMAND_TIMEOUT):
    try:
        # stdout/stderr pipes and universal_newlines, not capture_output/text: this must run on Python 3.6 long
        # enough to say it is too old (and to find a newer python3.x).
        return subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                              timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        return subprocess.CompletedProcess(argv, 127, "", str(error))


def write_private(path, text, mode=0o600):
    """Atomic write; the file never exists with looser permissions."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(text)
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_enrollment(bundle=BUNDLE, fresh=True):
    """The bundle's enrollment.json. ``fresh`` refuses an expired bundle: needed for anything that installs, not
    for taking the hub's key off the node, which may happen months later."""
    path = bundle / "enrollment.json"
    try:
        document = json.loads(path.read_text())
    except (OSError, ValueError) as error:
        raise PrepareError(f"enrollment.json missing or invalid: {error}")
    for field in ("node_id", "nonce", "expires_at", "coordinator_pubkey", "tailnet", "payload"):
        if field not in document:
            raise PrepareError(f"enrollment.json lacks {field}")
    if fresh and dt.datetime.fromisoformat(document["expires_at"]) < dt.datetime.now(dt.timezone.utc):
        raise PrepareError(f"This bundle expired at {document['expires_at']}. For a node that is already enrolled, ask the hub "
                           f"operator for an update bundle (node_enroll.py update-bundle {document['node_id']}) and run "
                           "`python3 prepare_node.py update` from it; for a new node, ask for a new bundle.")
    collector_auth(document)  # fail before changing anything if it is malformed
    return document


def verify_payload(enrollment, bundle=BUNDLE):
    """Every shipped file must match the checksum the hub recorded."""
    for relative, expected in enrollment["payload"].items():
        path = bundle / "payload" / relative
        if not path.is_file() or sha256(path) != expected:
            raise PrepareError(f"Bundle file failed its checksum: payload/{relative}")


def tailscale_binary():
    for candidate in TAILSCALE_CANDIDATES:
        found = shutil.which(candidate) or (candidate if os.path.isfile(candidate) else None)
        if found:
            if ".app/Contents/MacOS/" in found:
                os.environ.setdefault("TERM", "dumb")  # without it the app binary opens its GUI instead
            return found
    return None


def tailscale_self():
    binary = tailscale_binary()
    if not binary:
        return {"ok": False, "status": "tailscale-missing"}
    result = run([binary, "status", "--json"])
    if result.returncode != 0:
        return {"ok": False, "status": "tailscale-unavailable"}
    try:
        me = json.loads(result.stdout)["Self"]
    except (ValueError, KeyError):
        return {"ok": False, "status": "tailscale-invalid-json"}
    ipv4 = next((ip for ip in me.get("TailscaleIPs", []) if "." in ip), None)
    key = me.get("PublicKey", "")
    if not me.get("Online") or not ipv4 or not NODEKEY.fullmatch(key):
        return {"ok": False, "status": "tailscale-not-joined"}
    return {"ok": True, "dns_name": me.get("DNSName", "").rstrip("."), "ipv4": ipv4, "public_key": key}


def ssh_host_keys():
    keys = []
    for path in sorted(Path("/etc/ssh").glob("ssh_host_*_key.pub")):
        result = run(["ssh-keygen", "-l", "-E", "sha256", "-f", str(path)])
        if result.returncode == 0:
            bits = result.stdout.split()
            # "<bits> SHA256:<fp> <comment> (<TYPE>)"
            keys.append({"type": bits[-1].strip("()"), "fingerprint": bits[1]})
    return keys


def _has_key(line, wanted):
    """True when a key line holds this key type and blob, with or without leading options."""
    tokens = line.split()
    return any(tokens[i:i + 2] == wanted for i in range(len(tokens) - 1))


def authorized_keys_has(pubkey):
    path = HOME / ".ssh/authorized_keys"
    if not path.exists():
        return False
    wanted = pubkey.split()[:2]
    return any(_has_key(line, wanted) for line in path.read_text().splitlines() if not line.lstrip().startswith("#"))


def restricted_key_line(pubkey):
    """The hub's key, allowed only to print the manifest: no shell, forwarding or terminal.

    The hub uses SSH once, during enrollment, to read the manifest. With
    ``restrict`` and a forced command, a stolen hub key can do nothing else here.
    """
    manifest = HOME / ".local/state/labmon-agent/manifest.json"
    command = f"cat {shlex.quote(str(manifest))}".replace('"', '\\"')
    return f'restrict,command="{command}" {pubkey}'


def is_macos():
    return platform.system() == "Darwin"


def check(enrollment):
    ts = tailscale_self()
    expected_dns = f"{enrollment['node_id']}.{enrollment['tailnet']['dns_suffix']}"
    checks = {
        "os": {"system": platform.system(), "release": platform.mac_ver()[0] or platform.release(), "arch": platform.machine()},
        "python": platform.python_version(),
        "user": os.environ.get("USER", ""),
        "tailscale": ts,
        "tailscale_name_matches": ts.get("dns_name") == expected_dns,
        "expected_dns": expected_dns,
        "ssh_host_keys": ssh_host_keys(),
        "hub_key_authorized": authorized_keys_has(enrollment["coordinator_pubkey"]),
    }
    problems = []
    if not ts["ok"]:
        problems.append(f"Tailscale: {ts['status']} - install Tailscale and log in to the hub's tailnet. Without "
                        f"Tailscale, add this machine from the hub over SSH instead: {SSH_PATH}")
    elif not checks["tailscale_name_matches"]:
        problems.append(f"Tailscale name is {ts['dns_name']!r}; the hub expects {expected_dns!r} (rename the machine in Tailscale)")
    if not checks["ssh_host_keys"]:
        problems.append("No SSH host keys found; enable Remote Login (macOS) or install/enable sshd (Linux)")
    problems += host_problems()
    firewall = firewall_warning(enrollment["tailnet"].get("collector_port", 61208))
    if firewall:
        checks["firewall"] = firewall
    checks["problems"] = problems
    checks["ok"] = not problems
    return checks


SSH_PATH = "python3 scripts/node_enroll.py ssh-add <id> --target <user>@<this machine>"


def host_problems():
    """What would stop the collector here, found before anything is installed (each with its fix)."""
    if is_macos():
        return []
    problems = []
    if run(["systemctl", "--user", "show-environment"]).returncode != 0:
        problems.append("There is no systemd user session here (Alpine, Void, Gentoo with OpenRC, many containers), and "
                        f"the collector runs as a systemd user service. Add this machine from the hub over SSH instead: {SSH_PATH}")
    python, version = collector_python()
    if working_venv(AGENT_DIR / "venv") is None and run([python, "-c", "import ensurepip, venv"]).returncode != 0:
        problems.append(f"Python {version[0]}.{version[1]} cannot create virtual environments. Install its venv package "
                        f"(Debian and Ubuntu: sudo apt install python3-venv) and run this again.")
    if run([python, "-c", "import curses"]).returncode != 0:
        problems.append(f"Python {version[0]}.{version[1]} has no curses module, which Glances needs to start. Install it "
                        f"(openSUSE: sudo zypper install python3{version[1]}-curses) and run this again.")
    machine = platform.machine()
    if machine.startswith("armv6"):
        problems.append("This is a 32-bit ARMv6 board (Pi Zero W or Pi 1): some of Glances's packages would have to be "
                        f"compiled here, which is not practical. Add it from the hub over SSH instead: {SSH_PATH}")
    elif machine.startswith("armv7") and not (shutil.which("gcc") or shutil.which("cc")):
        problems.append("On 32-bit ARM (armv7) one of Glances's packages (psutil) is compiled during the install. Install "
                        "a compiler first (Raspberry Pi OS: sudo apt install gcc python3-dev), or add this machine over SSH "
                        f"instead: {SSH_PATH}")
    return problems


def firewalld_zone():
    """The firewalld zone that holds tailscale0 (an interface in no zone gets the default zone); "" when unreadable."""
    zone = run(["firewall-cmd", "--get-zone-of-interface=tailscale0"])
    name = zone.stdout.strip() if zone.returncode == 0 else ""
    if not name:
        default = run(["firewall-cmd", "--get-default-zone"])
        name = default.stdout.strip() if default.returncode == 0 else ""
    return name


def firewalld_admits(port, name):
    """True when firewalld zone ``name`` lets ``port``/tcp in (target ACCEPT, or a listed port or range covers it, as
    Fedora Workstation's 1025-65535 does); False when it does not; None when it cannot be read."""
    if not name:
        return None
    info = run(["firewall-cmd", "--info-zone=" + name])
    if info.returncode != 0:
        return None
    fields = {}
    for line in info.stdout.splitlines():
        key, colon, value = line.strip().partition(":")
        if colon:
            fields[key.strip()] = value.strip()
    if "target" not in fields:
        return None
    if fields["target"] == "ACCEPT":
        return True
    for entry in fields.get("ports", "").split():
        numbers, _, protocol = entry.partition("/")
        low, _, high = numbers.partition("-")
        try:
            if protocol == "tcp" and int(low) <= port <= int(high or low):
                return True
        except ValueError:
            continue
    return False


def firewall_warning(port):
    """A host firewall that is on would block the hub from the collector port: say which one and the command that opens
    only that port on the Tailscale interface. None when there is none (or it already lets the port in). It only reads."""
    if is_macos():
        return None
    blocked = f"blocks the hub from the collector (port {port}/tcp) unless you open that port on the Tailscale interface"
    if run(["systemctl", "is-active", "--quiet", "firewalld"]).returncode == 0:
        zone = firewalld_zone()
        admits = firewalld_admits(port, zone)
        if admits:
            return None
        fix = (f"sudo firewall-cmd --permanent {'--zone=' + zone + ' ' if zone else ''}--add-port={port}/tcp && "
               "sudo firewall-cmd --reload")
        if admits is None:
            return (f"firewalld is running and this check could not tell whether it lets the hub reach the collector "
                    f"(port {port}/tcp). If the hub cannot reach it, run: {fix}")
        return f"firewalld is running and {blocked}: {fix}"
    try:
        ufw_on = re.search(r"^\s*ENABLED\s*=\s*yes\b", UFW_CONFIG.read_text(), re.MULTILINE | re.IGNORECASE)
    except OSError:
        ufw_on = None
    if ufw_on:
        return f"ufw is active and {blocked}: sudo ufw allow in on tailscale0 to any port {port} proto tcp"
    if NIXOS_MARK.exists() and run(["systemctl", "is-active", "--quiet", "firewall"]).returncode == 0:
        return (f"The NixOS firewall is on and {blocked}: add networking.firewall.interfaces.tailscale0.allowedTCPPorts = "
                f"[ {port} ]; to your configuration, then run sudo nixos-rebuild switch")
    return None


def install_authorized_key(enrollment):
    pubkey = enrollment["coordinator_pubkey"].strip()
    if authorized_keys_has(pubkey):
        return "present"
    ssh_dir = HOME / ".ssh"
    ssh_dir.mkdir(mode=0o700, exist_ok=True)
    path = ssh_dir / "authorized_keys"
    existing = path.read_text() if path.exists() else ""
    separator = "" if not existing or existing.endswith("\n") else "\n"
    write_private(path, existing + separator + restricted_key_line(pubkey) + "\n")
    return "added"


def _key_lines(pubkey):
    path = HOME / ".ssh/authorized_keys"
    lines = path.read_text().splitlines() if path.exists() else []
    wanted = pubkey.split()[:2]
    return path, lines, [i for i, line in enumerate(lines) if not line.lstrip().startswith("#") and _has_key(line, wanted)]


def _labmon_wrote(line):
    """True for the line this script adds: the key limited to printing the manifest.

    The bundle carries the hub owner's own public key. When that key was already in
    authorized_keys (it is how the owner logs in here), its line is not LabMon's, and
    removing or restricting it would take the owner's SSH access away.
    """
    return line.lstrip().startswith("restrict,command=") and MANIFEST_MARK in line


def restrict_existing_key(enrollment, login_key=False):
    """Limit the hub owner's key to reading the manifest. It can then no longer open a shell here."""
    pubkey = enrollment["coordinator_pubkey"].strip()
    path, lines, found = _key_lines(pubkey)
    if not found:
        return {"ok": True, "key": "absent"}
    login = [index for index in found if not _labmon_wrote(lines[index])]
    if not login:
        return {"ok": True, "key": "already restricted", "lines": 0}
    if not login_key:
        return {"ok": False, "key": "unchanged", "error":
                "This key is the hub owner's own login key for this machine. Restricting it means that key can no longer "
                "open a shell or copy files here. If you can still log in another way and want that, run: "
                "python3 prepare_node.py restrict-key --login-key"}
    for index in login:
        lines[index] = restricted_key_line(pubkey)
    write_private(path, "\n".join(lines) + "\n")
    return {"ok": True, "key": "restricted", "lines": len(login)}


def remove_key(enrollment, login_key=False):
    """Remove the line LabMon added for enrollment; the hub never needs SSH again.

    A line with the same key that LabMon did not write is the owner's own login and stays,
    unless ``login_key`` is set.
    """
    pubkey = enrollment["coordinator_pubkey"].strip()
    path, lines, found = _key_lines(pubkey)
    login = [index for index in found if not _labmon_wrote(lines[index])]
    drop = set(found) if login_key else set(found) - set(login)
    if drop:
        write_private(path, "".join(line + "\n" for i, line in enumerate(lines) if i not in drop))
    result = {"ok": True, "removed": len(drop)}
    if login and not login_key:
        result["kept"] = len(login)
        result["note"] = ("Kept the hub owner's own login key: LabMon did not add that line, and removing it would end the "
                          "owner's SSH access to this machine. To remove it as well, make sure you can still log in another "
                          "way, then run: python3 prepare_node.py remove-key --login-key")
    return result


def default_services(reader=None):
    """A first service list: the collector itself plus what is running here now (see read_services --suggest),
    and an environments block for the container and VM runtimes found here (read_environments --suggest).

    Review it on the node afterwards; nothing is listed that the reader did not find running.
    """
    services = [] if is_macos() else [{"type": "systemd", "unit": SYSTEMD_UNIT, "scope": "user", "label": "LabMon agent"}]
    document = {"services": services}
    if reader is not None:
        found = run([sys.executable, str(reader), "--suggest"])
        if found.returncode == 0 and found.stderr.strip():  # notes about what it found, e.g. old exited containers
            print(found.stderr.strip(), file=sys.stderr)
        try:
            suggested = json.loads(found.stdout).get("services", []) if found.returncode == 0 else []
        except ValueError:
            suggested = []
        known = {(s["type"], s.get("unit") or s.get("container") or s.get("app")) for s in services}
        services += [s for s in suggested if (s["type"], s.get("unit") or s.get("container") or s.get("app")) not in known]
        # The same runtime detection as ssh-add. The current collector unit is not sandboxed (see
        # systemd_unit), so rootless Podman can run and is kept; --sandboxed is only for older units.
        environments = Path(reader).parent / "read_environments.py"
        found = run([sys.executable, str(environments), "--suggest"]) if environments.exists() else None
        try:
            block = json.loads(found.stdout).get("environments") if found and found.returncode == 0 else None
        except (ValueError, AttributeError):
            block = None
        if isinstance(block, dict) and block.get("sources"):
            document["environments"] = block
    return document


def install_service_reader(bundle=BUNDLE):
    """Install the generic reader; keep an existing service list untouched."""
    reader = AGENT_DIR / "read_services.py"
    write_private(reader, (bundle / "payload/read_services.py").read_text(), mode=0o700)
    write_private(AGENT_DIR / "read_environments.py", (bundle / "payload/read_environments.py").read_text(), mode=0o700)
    write_private(AGENT_DIR / "read_facts.py", (bundle / "payload/read_facts.py").read_text(), mode=0o700)
    processes = bundle / "payload/read_processes.py"
    if processes.exists():
        write_private(AGENT_DIR / "read_processes.py", processes.read_text(), mode=0o700)
    storage = bundle / "payload/read_storage.py"
    if storage.exists():
        write_private(AGENT_DIR / "read_storage.py", storage.read_text(), mode=0o700)
    sensors = bundle / "payload/macos_sensors.py"
    if sensors.exists():  # bundles made before macOS temperatures existed do not have it
        write_private(AGENT_DIR / "macos_sensors.py", sensors.read_text(), mode=0o600)
    created = not SERVICES_CONFIG.exists()
    if created:
        write_private(SERVICES_CONFIG, json.dumps(default_services(reader), indent=2) + "\n")
    probe = run([sys.executable, str(reader), "--config", str(SERVICES_CONFIG)])
    if probe.returncode != 0 or not probe.stdout.startswith("checked_at|"):
        raise PrepareError("Service reader failed: " + probe.stderr.strip()[:300])
    return {"reader": str(reader), "services": str(SERVICES_CONFIG), "created": created}


def collector_auth(enrollment):
    """The user name and Glances password hash from the bundle, or None for an older bundle."""
    auth = enrollment.get("collector_auth")
    if not auth:
        return None
    username, hashed = auth.get("username", ""), auth.get("hash", "")
    if not re.match(r"^[a-z][a-z0-9_-]{0,31}$", username) or not re.match(r"^[0-9a-f]{32}\$[0-9a-f]{256}$", hashed):
        raise PrepareError("enrollment.json has an invalid collector_auth")
    return username, hashed


def glances_conf(locked=False, hosts=()):
    # The hub polls server-side, so no browser CORS origin is needed.
    if " " in str(AGENT_DIR) or " " in str(SERVICES_CONFIG) or " " in sys.executable:
        raise PrepareError("Glances AMP commands cannot contain spaces in paths")
    command = f"{sys.executable} {AGENT_DIR / 'read_services.py'} --config {SERVICES_CONFIG}"
    # Glances reads <username>.pwd from this folder instead of asking for a password.
    passwords = f"[passwords]\nlocal_password_path={AGENT_DIR}\n\n" if locked else ""
    # Glances 4.5 answers only requests whose Host is one of these (the node's own tailnet address and
    # name, which is what the hub sends), so a web page cannot reach it through DNS rebinding.
    allowed = [host for host in hosts if host and re.fullmatch(r"[A-Za-z0-9.:-]+", host)]
    outputs = "[outputs]\n" + (f"webui_allowed_hosts={','.join(allowed)}\n" if allowed else "")
    return (
        outputs + "\n"
        + passwords +
        # Glances lists only block devices unless told otherwise: ZFS datasets and the mergerfs and Unraid (shfs)
        # pools are where a NAS keeps its data. The hub leaves out the system's and containers' own mounts.
        "[fs]\n"
        f"allow={GLANCES_FS_ALLOW}\n\n"
        "[amp_services]\n"
        "enable=true\n"
        f"refresh={SERVICES_REFRESH_SECONDS}\n"
        "one_line=false\n"
        f"command={command}\n\n"
        "[amp_projects]\n"
        "enable=true\n"
        f"refresh={SERVICES_REFRESH_SECONDS}\n"
        "one_line=false\n"
        f"command={sys.executable} {AGENT_DIR / 'read_environments.py'} --config {SERVICES_CONFIG}\n\n"
        "[amp_facts]\n"
        "enable=true\n"
        f"refresh={SERVICES_REFRESH_SECONDS}\n"
        "one_line=false\n"
        f"command={sys.executable} {AGENT_DIR / 'read_facts.py'} --config {SERVICES_CONFIG}\n\n"
        "[amp_processes]\n"
        "enable=true\n"
        f"refresh={SERVICES_REFRESH_SECONDS}\n"
        "one_line=false\n"
        f"command={sys.executable} {AGENT_DIR / 'read_processes.py'}\n\n"
        "[amp_storage]\n"
        "enable=true\n"
        f"refresh={SERVICES_REFRESH_SECONDS}\n"
        "one_line=false\n"
        f"command={sys.executable} {AGENT_DIR / 'read_storage.py'} --config {SERVICES_CONFIG}\n"
    )


def glances_command(enrollment, ipv4):
    port = enrollment["tailnet"]["collector_port"]
    auth = collector_auth(enrollment)
    return [str(AGENT_DIR / "venv/bin/glances"), "-C", str(AGENT_DIR / "glances.conf"), "-w", "-B", ipv4,
            "-p", str(port), "--disable-process", "--disable-webui", "--disable-autodiscover", "--disable-history",
            "--disable-check-update",  # no request to PyPI from the node; the versions are pinned
            "--disable-plugin", "all", "--enable-plugin", GLANCES_PLUGINS, "-t", "5"] + (["-u", auth[0]] if auth else [])


def launchd_plist(argv):
    args = "\n".join(f"    <string>{arg}</string>" for arg in argv)
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>{LAUNCHD_LABEL}</string>
  <key>ProgramArguments</key>
  <array>
{args}
  </array>
  <key>WorkingDirectory</key><string>{AGENT_DIR}</string>
  <key>EnvironmentVariables</key><dict><key>PYTHONUNBUFFERED</key><string>1</string></dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>15</integer>
  <key>ProcessType</key><string>Background</string>
  <key>LowPriorityIO</key><true/>
  <key>StandardOutPath</key><string>{STATE_DIR}/glances.out.log</string>
  <key>StandardErrorPath</key><string>{STATE_DIR}/glances.err.log</string>
</dict>
</plist>
"""


def venv_check(venv_python):
    """ExecStartPre: a venv whose Python a system upgrade removed or replaced fails here with the fix in the log, instead
    of leaving only Python's own error. No quotes, $ or % in the message: systemd would read them."""
    return (f"/bin/sh -c '{venv_python} -c \"import glances\" || (echo \"LabMon: the Glances venv no longer runs, most "
            "likely because a system upgrade changed python3. Build an update bundle on the hub (node_enroll.py "
            "update-bundle) and run prepare_node.py update here: it rebuilds the venv.\" >&2; exit 1)'")


def systemd_unit(argv):
    # No PrivateTmp, ProtectSystem or ProtectHome: in a user unit they need a user namespace, in which every other
    # user's processes show as nobody and rootless Podman cannot run. The cost: Glances, which listens on the
    # tailnet, can now write wherever this user can, including ~/.ssh/authorized_keys, ~/.config/systemd/user and
    # shell start-up files, so a Glances compromise could persist as this user. The collector password, the
    # tailnet-only bind and the pinned Glances limit that exposure; NoNewPrivileges and the resource limits stay.
    return f"""[Unit]
Description=LabMon agent: Glances vitals API (Tailscale address only)
After=network-online.target
StartLimitIntervalSec=0

[Service]
Type=simple
ExecStartPre={venv_check(AGENT_DIR / "venv/bin/python")}
ExecStart={' '.join(argv)}
WorkingDirectory={AGENT_DIR}
Environment=PYTHONUNBUFFERED=1
Restart=on-failure
RestartSec=10
CPUQuota=20%
MemoryMax=256M
TasksMax=64
NoNewPrivileges=true

[Install]
WantedBy=default.target
"""


def python_version(executable):
    """(major, minor) of an interpreter, or None if it does not run."""
    result = run([str(executable), "-c", "import sys; print('%d.%d' % sys.version_info[:2])"])
    found = re.fullmatch(r"(\d+)\.(\d+)", result.stdout.strip()) if result.returncode == 0 else None
    return (int(found[1]), int(found[2])) if found else None


def working_venv(venv):
    """(major, minor) of the venv's Python, or None when there is no venv or it no longer works: a distro upgrade
    removed its interpreter or swapped in a newer one (lib/pythonX.Y then names the old version), so pip or Glances
    cannot be imported."""
    if not (venv / "bin/pip").exists():
        return None
    version = python_version(venv / "bin/python")
    if version is None or not (venv / f"lib/python{version[0]}.{version[1]}").is_dir():
        return None
    imports = "import pip, glances" if (venv / "bin/glances").exists() else "import pip"
    return version if run([str(venv / "bin/python"), "-c", imports]).returncode == 0 else None


def versioned_python(executable, version):
    """The interpreter by its versioned name (python3.12, not python3) for the venv to point at. An upgrade to a new
    Python then leaves the venv on the old one or removes it (and install rebuilds the venv), instead of running
    the venv's packages on a Python they were not installed for."""
    path = Path(executable)
    if re.fullmatch(r"python\d+\.\d+", path.name):
        return str(path)
    sibling = path.with_name(f"python{version[0]}.{version[1]}")
    try:
        if sibling.is_file() and os.path.samefile(str(sibling), str(path)):
            return str(sibling)
    except OSError:
        pass
    real = os.path.realpath(str(path))
    return real if re.fullmatch(r"python\d+\.\d+", os.path.basename(real)) else str(path)


def collector_python(current=None):
    """(interpreter, version) for the collector's venv: this Python, or a newer one when this is older than 3.10."""
    current = current or sys.version_info[:2]
    if current >= SAFE_PYTHON:
        return sys.executable, tuple(current)
    search = os.pathsep.join([os.environ.get("PATH", ""), *(str(Path(d).expanduser()) for d in PYTHON_DIRS)])
    for name in NEWER_PYTHONS:
        found = shutil.which(name, path=search)
        version = python_version(found) if found else None
        if version and version >= SAFE_PYTHON:
            return found, version
    return sys.executable, tuple(current)


def newer_python():
    """An interpreter of at least MIN_PYTHON to run this script with, when the default python3 is older."""
    search = os.pathsep.join([os.environ.get("PATH", ""), *(str(Path(d).expanduser()) for d in PYTHON_DIRS)])
    for name in (*NEWER_PYTHONS, "python3.9"):
        found = shutil.which(name, path=search)
        if found and (python_version(found) or (0, 0)) >= MIN_PYTHON:
            return found
    return None


def old_python_warning(version):
    return (f"The collector runs on Python {version[0]}.{version[1]}, which can only use Glances 4.4.1. That release has known "
            "vulnerabilities, fixed in Glances 4.5.6 and later, which need Python 3.10. Install Python 3.10 or newer on this "
            "node and run `python3 prepare_node.py install` again. Until then, the collector's password and its "
            "Tailscale-only address are what protect it.")


def install_glances(enrollment, ipv4, bundle=BUNDLE, dns_name=""):
    AGENT_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    venv = AGENT_DIR / "venv"
    python, wanted = collector_python()
    version = working_venv(venv)
    # No venv yet, one that a Python upgrade broke, or one that a newer Python can replace.
    if version is None or version < SAFE_PYTHON <= wanted:
        python = versioned_python(python, wanted)
        made = run([python, "-m", "venv", "--clear", str(venv)], timeout=PIP_TIMEOUT)
        if made.returncode != 0:
            # Debian prints its "apt install python3-venv" hint on stdout, so show both streams.
            why = " ".join(part.strip() for part in (made.stderr, made.stdout) if part.strip())
            raise PrepareError("Could not create the Glances venv: " + (why[:400] or f"{python} -m venv failed"))
        version = wanted
    # On every run: pip changes nothing when the pinned versions are installed, and brings an older
    # collector up to them. Every file must match a hash recorded in the requirements.
    pip = run([str(venv / "bin/pip"), "install", "--disable-pip-version-check", "--require-hashes", "-r",
               str(bundle / "payload/glances-requirements.txt")], timeout=PIP_TIMEOUT)
    if pip.returncode != 0:
        raise PrepareError("Glances install failed: " + pip.stderr.strip()[-600:])
    auth = collector_auth(enrollment)
    if auth:  # only the hub knows the password; this is the hash Glances compares against
        write_private(AGENT_DIR / f"{auth[0]}.pwd", auth[1])
    write_private(AGENT_DIR / "glances.conf", glances_conf(locked=bool(auth), hosts=(ipv4, dns_name)))
    argv = glances_command(enrollment, ipv4)
    result = {"python": f"{version[0]}.{version[1]}"}
    if version < SAFE_PYTHON:
        result["warning"] = old_python_warning(version)
    if is_macos():
        plist = HOME / "Library/LaunchAgents" / f"{LAUNCHD_LABEL}.plist"
        write_private(plist, launchd_plist(argv), mode=0o644)
        domain = f"gui/{os.getuid()}"
        run(["launchctl", "bootout", f"{domain}/{LAUNCHD_LABEL}"])
        loaded = run(["launchctl", "bootstrap", domain, str(plist)])
        if loaded.returncode != 0:
            raise PrepareError("launchctl bootstrap failed: " + loaded.stderr.strip()[:300])
        return {"manager": "launchd", "unit": str(plist), **result}
    unit = HOME / ".config/systemd/user" / SYSTEMD_UNIT
    write_private(unit, systemd_unit(argv), mode=0o644)
    # restart, not only start: a collector that was already running must pick up a new Glances or config.
    for argv_step in (["systemctl", "--user", "daemon-reload"], ["systemctl", "--user", "enable", SYSTEMD_UNIT],
                      ["systemctl", "--user", "restart", SYSTEMD_UNIT]):
        step = run(argv_step)
        if step.returncode != 0:
            raise PrepareError(" ".join(argv_step) + " failed: " + step.stderr.strip()[:300])
    return {"manager": "systemd", "unit": str(unit), **result}


def is_update(enrollment):
    return enrollment.get("purpose") == "update"


def update(enrollment, bundle=BUNDLE):
    """Bring an enrolled node's collector up to this bundle: readers, Glances, glances.conf and the service unit.

    The SSH keys are not touched (the hub needs no SSH after enrollment), and the service list is kept."""
    if not is_update(enrollment):
        raise PrepareError("This is an enrollment bundle; on a new node run `python3 prepare_node.py all`")
    verify_payload(enrollment, bundle)
    preflight = check(enrollment)
    if not preflight["ok"]:
        raise PrepareError("Preflight failed: " + "; ".join(preflight["problems"]))
    STATE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    steps = {"service_reader": install_service_reader(bundle)}
    steps["collector"] = install_glances(enrollment, preflight["tailscale"]["ipv4"], bundle,
                                         dns_name=preflight["tailscale"].get("dns_name", ""))
    steps["collector_check"] = collector_probe(enrollment, preflight["tailscale"]["ipv4"], wait=COLLECTOR_START_SECONDS)
    if steps["collector"].get("warning"):
        steps["warning"] = steps["collector"]["warning"]
    if not steps["collector_check"]["ok"]:
        return {"ok": False, "steps": steps, "error": collector_failure(steps["collector_check"])}
    return {"ok": True, "updated": enrollment["node_id"], "steps": steps,
            "next": "Nothing to do on the hub: it reads the updated collector at its next poll."}


def install(enrollment, bundle=BUNDLE):
    if is_update(enrollment):
        raise PrepareError("This is an update bundle for a node that is already enrolled: run `python3 prepare_node.py update`")
    verify_payload(enrollment, bundle)
    preflight = check(enrollment)
    if not preflight["ok"]:
        raise PrepareError("Preflight failed: " + "; ".join(preflight["problems"]))
    STATE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    steps = {"authorized_key": install_authorized_key(enrollment)}
    steps["service_reader"] = install_service_reader(bundle)
    steps["collector"] = install_glances(enrollment, preflight["tailscale"]["ipv4"], bundle,
                                         dns_name=preflight["tailscale"].get("dns_name", ""))
    if steps["collector"].get("warning"):
        steps["warning"] = steps["collector"]["warning"]  # where the person running this sees it
    if preflight.get("firewall"):
        steps["firewall"] = preflight["firewall"]
    if not is_macos():
        steps["note"] = "On a headless Linux node run `loginctl enable-linger \"$(id -un)\"` so the collector survives logout."
    return {"ok": True, "steps": steps}


def collector_probe(enrollment, ipv4, wait=0):
    """The collector is bound to the Tailscale address only, so probe that. A collector with a password answers 401
    here, which shows it is running and refuses requests without one. ``wait``: seconds to allow a collector that
    was just (re)started to come up."""
    url = f"http://{ipv4}:{enrollment['tailnet']['collector_port']}/api/4/system"
    locked = collector_auth(enrollment) is not None
    deadline = time.monotonic() + wait
    while True:
        result = run(["curl", "-sS", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", "5", url])
        code = result.stdout.strip() if result.returncode == 0 else ""
        ok = code == ("401" if locked else "200")
        if ok or time.monotonic() >= deadline:
            return {"url": url, "ok": ok, "status": code, "password_required": code == "401"}
        time.sleep(1)


def collector_failure(probe):
    log = (f"tail {STATE_DIR}/glances.err.log" if is_macos()
           else f"journalctl --user -u {SYSTEMD_UNIT} -n 20 (or systemctl --user status {SYSTEMD_UNIT})")
    return (f"The collector did not answer at {probe['url']} (status {probe['status'] or 'none'}) within "
            f"{COLLECTOR_START_SECONDS} seconds. Its log says why: {log}. Fix that and run this again.")


def manifest(enrollment):
    if is_update(enrollment):
        raise PrepareError("An update bundle has no enrollment manifest: run `python3 prepare_node.py update`")
    preflight = check(enrollment)
    if not preflight["ok"]:
        raise PrepareError("Preflight failed: " + "; ".join(preflight["problems"]))
    reader = AGENT_DIR / "read_services.py"
    ts = preflight["tailscale"]
    document = {
        "schema": 1,
        "generated_at": now(),
        "node_id": enrollment["node_id"],
        "nonce": enrollment["nonce"],
        "evidence": {
            "os": preflight["os"],
            "python": preflight["python"],
            "user": preflight["user"],
            "hostname": run(["hostname"]).stdout.strip(),
            "tailscale_dns": ts["dns_name"],
            "tailscale_ipv4": ts["ipv4"],
            "tailscale_public_key": ts["public_key"],
            "ssh_host_keys": preflight["ssh_host_keys"],
            "hub_key_authorized": preflight["hub_key_authorized"],
            "service_reader_sha256": sha256(reader) if reader.exists() else None,
            "collector": collector_probe(enrollment, ts["ipv4"], wait=COLLECTOR_START_SECONDS),
        },
    }
    write_private(MANIFEST, json.dumps(document, indent=2) + "\n")
    return {"ok": True, "manifest": str(MANIFEST), "evidence": document["evidence"]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("check", "install", "manifest", "all", "update", "restrict-key", "remove-key"))
    parser.add_argument("--login-key", action="store_true",
                        help="with remove-key or restrict-key: also change the hub owner's own login key, not only the line "
                             "LabMon added. That key then loses its SSH access to this machine.")
    args = parser.parse_args(argv)
    if sys.version_info < MIN_PYTHON:
        newer = newer_python()
        if newer:  # e.g. Rocky 8, whose python3 is 3.6 but which has python3.11 or python3.12 packages
            os.execv(newer, [newer, os.path.abspath(__file__), *(sys.argv[1:] if argv is None else argv)])
        print(json.dumps({"ok": False, "error": f"Python {platform.python_version()} is too old: LabMon needs Python 3.9 or "
                          "newer. Install one (for example: sudo dnf install python3.12, or sudo apt install python3.11) "
                          "and run this again with it."}, indent=2))
        return 1
    os.umask(0o077)
    try:
        enrollment = load_enrollment(BUNDLE, fresh=args.command not in ("restrict-key", "remove-key"))
        if args.command == "check":
            result = check(enrollment)
        elif args.command == "install":
            result = install(enrollment)
        elif args.command == "manifest":
            result = manifest(enrollment)
        elif args.command == "update":
            result = update(enrollment)
        elif args.command == "restrict-key":
            result = restrict_existing_key(enrollment, login_key=args.login_key)
        elif args.command == "remove-key":
            result = remove_key(enrollment, login_key=args.login_key)
        else:
            result = {"install": install(enrollment), "manifest": manifest(enrollment)}
            probe = result["manifest"]["evidence"]["collector"]
            result["ok"] = probe["ok"]
            if not probe["ok"]:
                result["error"] = collector_failure(probe)
    except PrepareError as error:
        result = {"ok": False, "error": str(error)}
    print(json.dumps(result, indent=2))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
