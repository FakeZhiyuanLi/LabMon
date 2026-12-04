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

BUNDLE = Path(__file__).resolve().parent
HOME = Path.home()
AGENT_DIR = HOME / ".local/share/labmon-agent"
SERVICES_CONFIG = HOME / ".config/labmon-agent/services.json"
STATE_DIR = HOME / ".local/state/labmon-agent"
MANIFEST = STATE_DIR / "manifest.json"
LAUNCHD_LABEL = "local.labmon.agent"
SYSTEMD_UNIT = "labmon-agent.service"
TAILSCALE_CANDIDATES = ("tailscale", "/Applications/Tailscale.app/Contents/MacOS/Tailscale")
NODEKEY = re.compile(r"^nodekey:[a-f0-9]{64}$")
# Only what the hub reads (system answers the enrollment probe); every other plugin stays off.
GLANCES_PLUGINS = "cpu,mem,load,network,fs,sensors,uptime,system,amps"
# The hub marks service states stale after 90 seconds, so 30 is fresh enough at half the cost.
SERVICES_REFRESH_SECONDS = 30
COMMAND_TIMEOUT = 30
PIP_TIMEOUT = 600


class PrepareError(Exception):
    pass


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def run(argv, timeout=COMMAND_TIMEOUT):
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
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


def load_enrollment(bundle=BUNDLE):
    path = bundle / "enrollment.json"
    try:
        document = json.loads(path.read_text())
    except (OSError, ValueError) as error:
        raise PrepareError(f"enrollment.json missing or invalid: {error}")
    for field in ("node_id", "nonce", "expires_at", "coordinator_pubkey", "tailnet", "payload"):
        if field not in document:
            raise PrepareError(f"enrollment.json lacks {field}")
    if dt.datetime.fromisoformat(document["expires_at"]) < dt.datetime.now(dt.timezone.utc):
        raise PrepareError("This onboarding bundle has expired; ask the hub operator for a new one")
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
        problems.append(f"Tailscale: {ts['status']} - install Tailscale and log in to the hub's tailnet")
    elif not checks["tailscale_name_matches"]:
        problems.append(f"Tailscale name is {ts['dns_name']!r}; the hub expects {expected_dns!r} (rename the machine in Tailscale)")
    if not checks["ssh_host_keys"]:
        problems.append("No SSH host keys found; enable Remote Login (macOS) or install/enable sshd (Linux)")
    checks["problems"] = problems
    checks["ok"] = not problems
    return checks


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


def restrict_existing_key(enrollment):
    """Rewrite an earlier, unrestricted copy of the hub's key so it can only read the manifest."""
    pubkey = enrollment["coordinator_pubkey"].strip()
    path, lines, found = _key_lines(pubkey)
    if not found:
        return {"ok": True, "key": "absent"}
    changed = 0
    for index in found:
        if not lines[index].lstrip().startswith("restrict,command="):
            lines[index] = restricted_key_line(pubkey)
            changed += 1
    if changed:
        write_private(path, "\n".join(lines) + "\n")
    return {"ok": True, "key": "restricted" if changed else "already restricted", "lines": changed}


def remove_key(enrollment):
    """Remove the hub's key once enrollment is done; the hub never needs SSH again."""
    pubkey = enrollment["coordinator_pubkey"].strip()
    path, lines, found = _key_lines(pubkey)
    if found:
        write_private(path, "".join(line + "\n" for i, line in enumerate(lines) if i not in found))
    return {"ok": True, "removed": len(found)}


def default_services(reader=None):
    """A first service list: the collector itself plus what is running here now (see read_services --suggest).

    Review it on the node afterwards; nothing is listed that the reader did not find running.
    """
    services = [] if is_macos() else [{"type": "systemd", "unit": SYSTEMD_UNIT, "scope": "user", "label": "LabMon agent"}]
    if reader is not None:
        found = run([sys.executable, str(reader), "--suggest"])
        try:
            suggested = json.loads(found.stdout).get("services", []) if found.returncode == 0 else []
        except ValueError:
            suggested = []
        known = {(s["type"], s.get("unit") or s.get("container") or s.get("app")) for s in services}
        services += [s for s in suggested if (s["type"], s.get("unit") or s.get("container") or s.get("app")) not in known]
    return {"services": services}


def install_service_reader(bundle=BUNDLE):
    """Install the generic reader; keep an existing service list untouched."""
    reader = AGENT_DIR / "read_services.py"
    write_private(reader, (bundle / "payload/read_services.py").read_text(), mode=0o700)
    write_private(AGENT_DIR / "read_environments.py", (bundle / "payload/read_environments.py").read_text(), mode=0o700)
    write_private(AGENT_DIR / "read_facts.py", (bundle / "payload/read_facts.py").read_text(), mode=0o700)
    processes = bundle / "payload/read_processes.py"
    if processes.exists():
        write_private(AGENT_DIR / "read_processes.py", processes.read_text(), mode=0o700)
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


def glances_conf(locked=False):
    # The hub polls server-side, so no browser CORS origin is needed.
    if " " in str(AGENT_DIR) or " " in str(SERVICES_CONFIG) or " " in sys.executable:
        raise PrepareError("Glances AMP commands cannot contain spaces in paths")
    command = f"{sys.executable} {AGENT_DIR / 'read_services.py'} --config {SERVICES_CONFIG}"
    # Glances reads <username>.pwd from this folder instead of asking for a password.
    passwords = f"[passwords]\nlocal_password_path={AGENT_DIR}\n\n" if locked else ""
    return (
        "[outputs]\n\n"
        + passwords +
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
        f"command={sys.executable} {AGENT_DIR / 'read_processes.py'}\n"
    )


def glances_command(enrollment, ipv4):
    port = enrollment["tailnet"]["collector_port"]
    auth = collector_auth(enrollment)
    return [str(AGENT_DIR / "venv/bin/glances"), "-C", str(AGENT_DIR / "glances.conf"), "-w", "-B", ipv4,
            "-p", str(port), "--disable-process", "--disable-webui", "--disable-autodiscover", "--disable-history",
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


def systemd_unit(argv):
    return f"""[Unit]
Description=LabMon agent: Glances vitals API (Tailscale address only)
After=network-online.target
StartLimitIntervalSec=0

[Service]
Type=simple
ExecStart={' '.join(argv)}
WorkingDirectory={AGENT_DIR}
Environment=PYTHONUNBUFFERED=1
Restart=on-failure
RestartSec=10
CPUQuota=20%
MemoryMax=256M
TasksMax=64
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=read-only

[Install]
WantedBy=default.target
"""


def install_glances(enrollment, ipv4, bundle=BUNDLE):
    AGENT_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    venv = AGENT_DIR / "venv"
    if not (venv / "bin/glances").exists():
        made = run([sys.executable, "-m", "venv", str(venv)], timeout=PIP_TIMEOUT)
        if made.returncode != 0:
            raise PrepareError("Could not create the Glances venv: " + made.stderr.strip()[:300])
        pip = run([str(venv / "bin/pip"), "install", "--disable-pip-version-check", "-r",
                   str(bundle / "payload/glances-requirements.txt")], timeout=PIP_TIMEOUT)
        if pip.returncode != 0:
            raise PrepareError("Glances install failed: " + pip.stderr.strip()[-600:])
    auth = collector_auth(enrollment)
    if auth:  # only the hub knows the password; this is the hash Glances compares against
        write_private(AGENT_DIR / f"{auth[0]}.pwd", auth[1])
    write_private(AGENT_DIR / "glances.conf", glances_conf(locked=bool(auth)))
    argv = glances_command(enrollment, ipv4)
    if is_macos():
        plist = HOME / "Library/LaunchAgents" / f"{LAUNCHD_LABEL}.plist"
        write_private(plist, launchd_plist(argv), mode=0o644)
        domain = f"gui/{os.getuid()}"
        run(["launchctl", "bootout", f"{domain}/{LAUNCHD_LABEL}"])
        loaded = run(["launchctl", "bootstrap", domain, str(plist)])
        if loaded.returncode != 0:
            raise PrepareError("launchctl bootstrap failed: " + loaded.stderr.strip()[:300])
        return {"manager": "launchd", "unit": str(plist)}
    unit = HOME / ".config/systemd/user" / SYSTEMD_UNIT
    write_private(unit, systemd_unit(argv), mode=0o644)
    for argv_step in (["systemctl", "--user", "daemon-reload"], ["systemctl", "--user", "enable", "--now", SYSTEMD_UNIT]):
        step = run(argv_step)
        if step.returncode != 0:
            raise PrepareError(" ".join(argv_step) + " failed: " + step.stderr.strip()[:300])
    return {"manager": "systemd", "unit": str(unit)}


def install(enrollment, bundle=BUNDLE):
    verify_payload(enrollment, bundle)
    preflight = check(enrollment)
    if not preflight["ok"]:
        raise PrepareError("Preflight failed: " + "; ".join(preflight["problems"]))
    STATE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    steps = {"authorized_key": install_authorized_key(enrollment)}
    steps["service_reader"] = install_service_reader(bundle)
    steps["collector"] = install_glances(enrollment, preflight["tailscale"]["ipv4"], bundle)
    if not is_macos():
        steps["note"] = "On a headless Linux node run `loginctl enable-linger \"$(id -un)\"` so the collector survives logout."
    return {"ok": True, "steps": steps}


def collector_probe(enrollment, ipv4):
    # The collector is bound to the Tailscale address only, so probe that. A collector with a
    # password answers 401 here, which shows it is running and refuses requests without one.
    url = f"http://{ipv4}:{enrollment['tailnet']['collector_port']}/api/4/system"
    result = run(["curl", "-sS", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", "5", url])
    code = result.stdout.strip() if result.returncode == 0 else ""
    locked = collector_auth(enrollment) is not None
    return {"url": url, "ok": code == ("401" if locked else "200"), "status": code, "password_required": code == "401"}


def manifest(enrollment):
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
            "collector": collector_probe(enrollment, ts["ipv4"]),
        },
    }
    write_private(MANIFEST, json.dumps(document, indent=2) + "\n")
    return {"ok": True, "manifest": str(MANIFEST), "evidence": document["evidence"]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("check", "install", "manifest", "all", "restrict-key", "remove-key"))
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        enrollment = load_enrollment()
        if args.command == "check":
            result = check(enrollment)
        elif args.command == "install":
            result = install(enrollment)
        elif args.command == "manifest":
            result = manifest(enrollment)
        elif args.command == "restrict-key":
            result = restrict_existing_key(enrollment)
        elif args.command == "remove-key":
            result = remove_key(enrollment)
        else:
            result = {"install": install(enrollment), "manifest": manifest(enrollment)}
            result["ok"] = True
    except PrepareError as error:
        result = {"ok": False, "error": str(error)}
    print(json.dumps(result, indent=2))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
