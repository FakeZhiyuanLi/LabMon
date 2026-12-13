"""Add (or remove) a node that the hub reaches over SSH instead of Tailscale.

``node_enroll.py ssh-add nas --target admin@nas.lan --role "Storage"``:

1. Takes the node's SSH host key from your ``~/.ssh/known_hosts``. It never
   trusts a key on first sight: connect once with ``ssh`` yourself and check
   the fingerprint first.
2. Uses your own SSH access (key or agent, no password prompts) to copy the
   read-only readers into ``~/.local/share/labmon-agent``, to suggest a
   service list (Docker containers included) and a containers and VMs block
   if Incus, Podman, Proxmox VE or libvirt is there, and to add the hub's
   monitoring key to ``authorized_keys`` with
   ``restrict`` and a forced command, so that key can only print readings.
3. Reads the node once through that key with the host key pinned, shows the
   result, and adds the node to the registry after you type its id.

``--check`` does none of this: it connects with your SSH access, reads the
machine's system and Python, and prints what ssh-add would install and
register, with the host key fingerprint. Nothing changes on the node or the hub.

``ssh-remove <id>`` takes the hub's key and the readers off the node again.
"""
from __future__ import annotations

import base64
import json
from pathlib import Path
import shlex
import subprocess
import tempfile
import time

try:
    from ssh_collector import HOST_KEY_RE, TARGET_RE, SshReader, ensure_key, known_hosts_name
    from tracker_backend import sanitize_glances
except ImportError:  # pragma: no cover - imported as scripts.node_ssh
    from scripts.ssh_collector import HOST_KEY_RE, TARGET_RE, SshReader, ensure_key, known_hosts_name
    from scripts.tracker_backend import sanitize_glances

ROOT = Path(__file__).resolve().parents[1]
READERS = ("read_node.py", "read_services.py", "read_environments.py", "read_facts.py", "macos_sensors.py", "read_processes.py")
KEY_PREFERENCE = ("ssh-ed25519", "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384", "ecdsa-sha2-nistp521", "ssh-rsa")

# Runs on the node with the operator's own SSH access, after BOOTSTRAP. Linux or macOS, Python 3.9+, standard library.
INSTALLER = r'''
import base64, json, os, shlex, shutil, subprocess, sys, time
from pathlib import Path
payload = json.loads(base64.b64decode(PAYLOAD))
home = Path.home()
agent, config_dir, ssh = home / ".local/share/labmon-agent", home / ".config/labmon-agent", home / ".ssh"
if payload["action"] == "remove":
    keys = ssh / "authorized_keys"
    blob = payload["pubkey"].split()[1]
    removed = 0
    if keys.exists():
        lines = keys.read_text().splitlines()
        kept = [l for l in lines if blob not in l.split()]
        removed = len(lines) - len(kept)
        keys.write_text("".join(l + "\n" for l in kept))
    for name in payload["readers"]:
        (agent / name).unlink(missing_ok=True)
    shutil.rmtree(agent / "__pycache__", ignore_errors=True)
    for folder in (agent, config_dir):
        try:
            folder.rmdir()  # only when empty: an edited services.json stays
        except OSError:
            pass
    print(json.dumps({"ok": True, "keyLinesRemoved": removed, "servicesFileKept": (config_dir / "services.json").exists()}))
    sys.exit(0)
if not Path("/proc/stat").exists() and sys.platform != "darwin":
    print(json.dumps({"ok": False, "error": "SSH nodes must run Linux or macOS"}))
    sys.exit(0)
if payload["action"] == "check":  # read only: what an install would find and do
    services = config_dir / "services.json"
    try:
        document = json.loads(services.read_text()) if services.exists() else None
    except ValueError:
        document = {}
    keys = ssh / "authorized_keys"
    blob = payload["pubkey"].split()[1] if payload["pubkey"] else None
    print(json.dumps({"ok": True, "python": sys.version.split()[0], "system": " ".join(os.uname()[i] for i in (0, 2, 4)),
                      "hostname": os.uname()[1], "servicesFile": str(services), "servicesExists": document is not None,
                      "services": len((document or {}).get("services", [])),
                      "environmentSources": ((document or {}).get("environments") or {}).get("sources", []) if document is not None
                      else [s for s, c in (("incus", "incus"), ("podman", "podman"), ("proxmox", "pvesh"), ("libvirt", "virsh"))
                            if shutil.which(c) and (s != "proxmox" or os.geteuid() == 0) and (s != "libvirt" or os.path.isdir("/run/libvirt"))],
                      "readersInstalled": (agent / "read_node.py").exists(),
                      "hubKeyPresent": bool(blob) and keys.exists() and any(blob in l.split() for l in keys.read_text().splitlines())}))
    sys.exit(0)
os.umask(0o077)
agent.mkdir(parents=True, exist_ok=True)
config_dir.mkdir(parents=True, exist_ok=True)
for name, data in payload["files"].items():
    target = agent / name
    target.write_bytes(base64.b64decode(data))
    target.chmod(0o700)
services = config_dir / "services.json"
created = False
if not services.exists():
    found = subprocess.run([sys.executable, str(agent / "read_services.py"), "--suggest"], capture_output=True, text=True, timeout=60)
    document = json.loads(found.stdout) if found.returncode == 0 and found.stdout.strip() else {"services": []}
    # Docker's containers are in the services list ("container": "*"); this finds Incus, Podman, Proxmox and libvirt.
    found = subprocess.run([sys.executable, str(agent / "read_environments.py"), "--suggest"], capture_output=True, text=True, timeout=60)
    try:
        block = json.loads(found.stdout).get("environments") if found.returncode == 0 else None
    except ValueError:
        block = None
    if block:
        document["environments"] = block
    services.write_text(json.dumps(document, indent=2) + "\n")
    created = True
command = f"{shlex.quote(sys.executable)} -B {shlex.quote(str(agent / 'read_node.py'))} --config {shlex.quote(str(services))}"
line = 'restrict,command="' + command.replace('"', '\\"') + '" ' + payload["pubkey"]
ssh.mkdir(mode=0o700, exist_ok=True)
keys = ssh / "authorized_keys"
blob = payload["pubkey"].split()[1]
existing = keys.read_text().splitlines() if keys.exists() else []
kept = [l for l in existing if blob not in l.split()]
keys.write_text("".join(l + "\n" for l in kept + [line]))
keys.chmod(0o600)
document = json.loads(services.read_text())
print(json.dumps({"ok": True, "python": sys.version.split()[0], "system": " ".join(os.uname()[i] for i in (0, 2, 4)),
                  "hostname": os.uname()[1], "servicesFile": str(services), "servicesCreated": created,
                  "services": len(document.get("services", [])), "environmentSources": (document.get("environments") or {}).get("sources", [])}))
'''

# What runs first on the node, with whatever python3 is there. Rocky and RHEL 8 ship Python 3.6, where the
# installer would crash (capture_output, missing_ok), so this checks the version before anything else, using
# only what Python 3.6 can parse and run. With an older python3 it hands SCRIPT to a newer python3.x when the
# node has one, as prepare_node.py does, and otherwise answers with an error that names the version.
BOOTSTRAP = r'''
import json, os, shutil, subprocess, sys
MINIMUM = (3, 9)
if sys.version_info[:2] < MINIMUM:
    search = os.pathsep.join([os.environ.get("PATH", ""), os.path.expanduser("~/.local/bin"), "/usr/local/bin", "/opt/homebrew/bin"])
    for name in ("python3.14", "python3.13", "python3.12", "python3.11", "python3.10", "python3.9"):
        found = shutil.which(name, path=search)
        test = "import sys; sys.exit(0 if sys.version_info[:2] >= %r else 1)" % (MINIMUM,)
        if found and subprocess.call([found, "-c", test], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) == 0:
            child = subprocess.Popen([found, "-"], stdin=subprocess.PIPE)
            child.communicate(SCRIPT.encode("utf-8"))
            sys.exit(child.returncode)
    version = sys.version.split()[0]
    print(json.dumps({"ok": False, "python": version, "error": "Python %s is too old: LabMon's readers need Python 3.9 or newer, "
                      "and this machine has no python3.9 to python3.14 either. Install one (for example: sudo dnf install "
                      "python3.12, or sudo apt install python3.11) and run this again; it finds it by name." % version}))
    sys.exit(0)
exec(compile(SCRIPT, "<labmon-installer>", "exec"))
'''


class SshAddError(Exception):
    pass


def split_target(target, port=22):
    match = TARGET_RE.fullmatch(target or "")
    if not match:
        raise SshAddError("--target must be user@host (an IP address or DNS name, not an SSH config alias)")
    if not 1 <= port <= 65535:
        raise SshAddError("--port must be a TCP port number")
    return match[1], match[2]


def known_host_key(host, port=22, runner=subprocess.run):
    """The host key you already accepted for this host (strongest type first), from ~/.ssh/known_hosts."""
    result = runner(["ssh-keygen", "-F", known_hosts_name(host, port)], capture_output=True, text=True, check=False)
    found = []
    for line in (result.stdout or "").splitlines():
        parts = line.split()
        if not parts or line.startswith("#"):
            continue
        for i in range(len(parts) - 1):
            candidate = f"{parts[i]} {parts[i + 1]}"
            if HOST_KEY_RE.fullmatch(candidate):
                found.append(candidate)
                break
    if not found:
        raise SshAddError(f"{known_hosts_name(host, port)} is not in your ~/.ssh/known_hosts. Connect once with "
                          f"`ssh -p {port} <user>@{host}`, compare the host key fingerprint with the node's own "
                          "(`ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` there), then run this again.")
    return sorted(found, key=lambda key: KEY_PREFERENCE.index(key.split()[0]))[0]


def fingerprint(host_key, runner=subprocess.run):
    with tempfile.NamedTemporaryFile("w", suffix=".pub") as handle:
        handle.write(host_key + "\n")
        handle.flush()
        result = runner(["ssh-keygen", "-lf", handle.name], capture_output=True, text=True, check=False)
    return (result.stdout or "").split()[1] if result.returncode == 0 and result.stdout else "unknown"


SSH_FAILED = 255  # ssh's own exit status when it could not connect or log in; anything else is the remote command's


def operator_ssh(target, port, script, runner=subprocess.run, timeout=120):
    """Run a Python script on the node with the operator's own SSH access; the host must match known_hosts.

    ``UpdateHostKeys=no``: OpenSSH 8.5 and newer may otherwise add the node's other host keys to the operator's
    known_hosts, and ``--check`` promises to change nothing. The hub pins the key read before connecting either way."""
    argv = ["ssh", "-T", "-p", str(port), "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "UpdateHostKeys=no",
            "-o", "ConnectTimeout=10", target, "python3", "-"]
    try:
        result = runner(argv, input=script.encode(), capture_output=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as error:
        raise SshAddError(f"SSH to {target} timed out") from error
    if result.returncode != 0:
        stderr = (result.stderr or b"").decode("utf-8", "replace")
        last = (stderr.strip().splitlines()[-1:] or [""])[0][:200]
        if "Host key verification failed" in stderr:
            raise SshAddError(f"SSH to {target} failed: {last} (its host key is not the one in your ~/.ssh/known_hosts)")
        if result.returncode == SSH_FAILED:  # a remote PermissionError (exit 1) is the installer's, not SSH's
            raise SshAddError(f"SSH to {target} failed: {last} "
                              "(you need SSH access without a password prompt, e.g. a key or ssh-agent)")
        if result.returncode == 127:
            raise SshAddError(f"{target} has no python3 ({last}); install Python 3.9 or newer there")
        raise SshAddError(f"The installer failed on {target} (exit {result.returncode}): {last}")
    try:
        return json.loads((result.stdout or b"").decode().strip().splitlines()[-1])
    except (ValueError, IndexError) as error:
        raise SshAddError("The node's installer gave no result; is python3 (3.9+) installed there?") from error


def installer_script(action, pubkey):
    """``action``: install, remove or check (reads only). Sent to ``python3 -`` on the node."""
    files = {name: base64.b64encode((ROOT / "agent" / name).read_bytes()).decode() for name in READERS} if action == "install" else {}
    payload = base64.b64encode(json.dumps({"action": action, "pubkey": pubkey, "files": files, "readers": READERS}).encode()).decode()
    script = f"PAYLOAD = {payload!r}\n" + INSTALLER
    return f"SCRIPT = {script!r}\n" + BOOTSTRAP


def first_reading(config, node, host_key, reader_factory=SshReader):
    """Read the node once through the hub's key, with only this host key trusted."""
    with tempfile.TemporaryDirectory() as temp:
        reader = reader_factory(temp, config.ssh_key)
        candidate = {**node, "ssh_host_key": host_key}
        reader.update([candidate])
        raw = reader(candidate)
    return sanitize_glances(raw, time.time())


def summary(node_id, target, port, role, host_print, installed, reading):
    metrics = reading["metrics"]
    def pct(value):
        return "-" if value is None else f"{value:.0f}%"
    return "\n".join([
        f"Add SSH node {node_id} ({role})",
        f"  ssh:       {target}" + (f" port {port}" if port != 22 else ""),
        f"  host key:  {host_print} (from your known_hosts; the hub will accept no other)",
        f"  system:    {installed.get('system')} {installed.get('hostname')}, Python {installed.get('python')}",
        f"  reading:   CPU {pct(metrics.get('cpuPercent'))}, memory {pct(metrics.get('memoryPercent'))}, disk {pct(metrics.get('diskPercent'))}",
        f"  services:  {len(reading['services'])} listed in {installed.get('servicesFile')}"
        + (" (suggested now; review it)" if installed.get("servicesCreated") else ""),
        f"  containers and VMs: {len(reading['environments'])} from {', '.join(installed.get('environmentSources') or []) or 'none configured'}",
        "  The hub's key on the node runs only the reader: restrict, forced command.",
    ])


def check_summary(node_id, target, port, role, host_print, found, key_path, key_exists):
    services = (f"{found.get('services')} listed in {found.get('servicesFile')} (kept)" if found.get("servicesExists")
                else f"a list suggested from the machine's services, in {found.get('servicesFile')}")
    return "\n".join([
        f"Would add SSH node {node_id} ({role})",
        f"  ssh:       {target}" + (f" port {port}" if port != 22 else ""),
        f"  host key:  {host_print} (from your known_hosts; the hub will accept no other)",
        f"  system:    {found.get('system')} {found.get('hostname')}, Python {found.get('python')}",
        "  readers:   copied to ~/.local/share/labmon-agent" + (" (replacing the ones there)" if found.get("readersInstalled") else ""),
        f"  services:  {services}",
        f"  containers and VMs: from {', '.join(found.get('environmentSources') or []) or 'none found'}",
        f"  hub key:   {key_path}" + ("" if key_exists else " (created first)") + ", added to ~/.ssh/authorized_keys there"
        + (" (replacing its line)" if found.get("hubKeyPresent") else "") + " with restrict and a forced command: it runs only the reader.",
        "  Then the hub reads the node once through that key and adds it to the registry.",
        "  Nothing has been changed yet.",
    ])


def add_command(node_id, target, port, role, name, config_file=None):
    words = ["python3", "scripts/node_enroll.py"] + (["--config", str(config_file)] if config_file else [])
    words += ["ssh-add", node_id, "--target", target, "--role", role]
    words += ["--port", str(port)] if port != 22 else []
    words += ["--name", name] if name else []
    return " ".join(shlex.quote(word) for word in words + ["--yes"])


def ssh_add(node_id, *, config, target, role, port=22, name=None, assume_yes=False, confirm=None, runner=subprocess.run,
            reader_factory=SshReader, registry_ops=None, check_only=False, config_file=None):
    """Install the reader, read once, confirm, then register. ``registry_ops`` = (read, with_node, write) for tests.
    ``check_only``: only read the machine and say what would happen; nothing is installed, created or written.
    ``config_file``: the --config the operator gave, kept in the command the check suggests next."""
    _, host = split_target(target, port)
    read_registry, registry_with_node, write_registry = registry_ops
    registry = read_registry(config.registry)
    if any(n["id"] == node_id for n in registry["nodes"]):
        raise SshAddError(f"{node_id} is already in the registry")
    host_key = known_host_key(host, port, runner)
    if check_only:
        pubkey_path = Path(str(config.ssh_key) + ".pub")
        key_exists = pubkey_path.exists()
        found = operator_ssh(target, port, installer_script("check", pubkey_path.read_text().strip() if key_exists else ""), runner)
        if not found.get("ok"):
            raise SshAddError(found.get("error") or "Reading the machine failed")
        host_print = fingerprint(host_key, runner)
        text = check_summary(node_id, target, port, role, host_print, found, config.ssh_key, key_exists)
        return {"ok": True, "node": node_id, "checked": True, "hostKey": host_print, "summary": text.splitlines(),
                "next": f"Show this summary to the owner. Only if they approve, run: {add_command(node_id, target, port, role, name, config_file)}"}
    pubkey = ensure_key(config.ssh_key, comment=f"labmon-hub@{config.hub_node}", runner=runner)
    installed = operator_ssh(target, port, installer_script("install", pubkey), runner)
    if not installed.get("ok"):
        raise SshAddError(installed.get("error") or "Installing the reader failed")
    node = {"id": node_id, "transport": "ssh", "ssh_target": target, "ssh_port": port}
    reading = first_reading(config, node, host_key, reader_factory)
    text = summary(node_id, target, port, role, fingerprint(host_key, runner), installed, reading)
    if not (assume_yes or (confirm and confirm(node_id, text))):
        return {"ok": False, "node": node_id, "blocked": "not-approved",
                "note": "The reader and the hub's restricted key stay on the node; remove them with ssh-remove."}
    entry = {"id": node_id, "hostname": node_id, "name": name or node_id, "role": role, "runtime": "host", "transport": "ssh",
             "ssh_target": target, "ssh_host_key": host_key, "managed": True, "monitoring": {"enabled": True}}
    if port != 22:
        entry["ssh_port"] = port
    write_registry(config.registry, registry_with_node(registry, entry))
    return {"ok": True, "node": node_id, "transport": "ssh", "hostKey": fingerprint(host_key, runner), "summary": text.splitlines(),
            "next": "The hub starts collecting from the node within one poll; no restart is needed."}


def ssh_remove(target, *, config, port=22, runner=subprocess.run):
    split_target(target, port)
    pubkey_path = Path(str(config.ssh_key) + ".pub")
    if not pubkey_path.exists():
        raise SshAddError(f"{pubkey_path} not found; this hub has no SSH monitoring key")
    result = operator_ssh(target, port, installer_script("remove", pubkey_path.read_text().strip()), runner)
    return {"ok": bool(result.get("ok")), "target": target, **result,
            "next": "Retire the node in the registry too: python3 scripts/node_registry.py retire <id> --apply"}
