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

``--agent-dir /boot/config/labmon`` puts the readers and ``services.json`` in
that folder instead, for appliances whose home folder does not survive a
reboot (Unraid keeps only ``/boot`` and its disks).

Running ``ssh-add`` again for a node that is already registered, with the same
id and target, reinstalls the readers and the key line and leaves the registry
record as it is: the fix when a reboot or an OS update removed them.

``ssh-remove <id>`` takes the hub's key and the readers off the node again.
"""
from __future__ import annotations

import base64
import json
from pathlib import Path
import re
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
READERS = ("read_node.py", "read_services.py", "read_environments.py", "read_facts.py", "macos_sensors.py", "read_processes.py",
           "read_storage.py")
KEY_PREFERENCE = ("ssh-ed25519", "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384", "ecdsa-sha2-nistp521", "ssh-rsa")

# Where --agent-dir may point: an absolute path the forced command can hold without quoting.
AGENT_DIR_RE = re.compile(r"^/[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*$")
DEFAULT_AGENT_DIR = "~/.local/share/labmon-agent"

# Runs on the node with the operator's own SSH access, after BOOTSTRAP. Linux or macOS, Python 3.9+, standard library.
INSTALLER = r'''
import base64, json, os, re, shlex, shutil, stat, subprocess, sys, time
from pathlib import Path
payload = json.loads(base64.b64decode(PAYLOAD))
home = Path.home()
agent, config_dir, ssh = home / ".local/share/labmon-agent", home / ".config/labmon-agent", home / ".ssh"
default_agent = agent


def key_line_folders():
    """(readers folder, services.json folder) that the hub's key line runs now, or None."""
    hub_blob = payload["pubkey"].split()[1] if payload["pubkey"] else None
    try:
        line = next(l for l in (ssh / "authorized_keys").read_text().splitlines() if hub_blob and hub_blob in l.split())
        words = shlex.split(re.search(r'command="((?:[^"\\]|\\.)*)"', line)[1].replace('\\"', '"'))
        reader, services = Path(words[words.index("-B") + 1]), Path(words[words.index("--config") + 1])
    except (OSError, StopIteration, TypeError, ValueError, IndexError):
        return None
    return (reader.parent, services.parent) if reader.name == "read_node.py" and reader.is_absolute() and services.is_absolute() else None


def unsafe_folder(folder):
    """Why another user could replace the readers in ``folder`` (which the hub runs as this user), or None."""
    path = Path(os.path.realpath(str(folder)))
    if path != Path(folder):  # the caller resolved it: a symbolic link that appears now was made by someone else
        return f"{folder} passes through a symbolic link"
    for current in [path] + list(path.parents):
        try:
            info = current.stat()
        except FileNotFoundError:
            continue
        except OSError as error:
            return f"{current} cannot be checked ({error.strerror})"
        if info.st_uid not in (0, os.getuid()):
            return f"{current} belongs to another user"
        # A parent writable by others is safe only with the sticky bit (/tmp): then no one else can rename our folder.
        if info.st_mode & 0o022 and (current == path or not info.st_mode & stat.S_ISVTX):
            return f"{current} can be written by other users"
    return None


in_use = key_line_folders()
moved_from = None
if payload.get("agent_dir"):  # one folder that survives a reboot holds the readers and services.json
    agent = config_dir = Path(payload["agent_dir"])
elif in_use:  # ssh-add again without --agent-dir: keep the folder that the node was added with
    agent, config_dir = in_use
if agent != default_agent:  # check, write and name in the key line the real folder, not a symbolic link to it
    agent, config_dir = Path(os.path.realpath(str(agent))), Path(os.path.realpath(str(config_dir)))
old_services = None
if payload.get("agent_dir") and in_use and Path(os.path.realpath(str(in_use[0]))) != agent:
    moved_from = str(in_use[0])
    old_services = in_use[1] / "services.json"
problem = None
if agent != default_agent and payload["action"] != "remove":
    problem = unsafe_folder(agent) or (unsafe_folder(config_dir) if config_dir != agent else None)
if problem:
    print(json.dumps({"ok": False, "agentDir": str(agent), "error": f"Refusing {agent}: {problem}. Anyone who can change that "
                      "folder could replace the readers, which the hub runs as this user at every poll. Use a folder that "
                      "only this user (or root) can write, for example after chmod go-w on it."}))
    sys.exit(0)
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
    print(json.dumps({"ok": True, "agentDir": str(agent), "movedFrom": moved_from,
                      "python": sys.version.split()[0], "system": " ".join(os.uname()[i] for i in (0, 2, 4)),
                      "hostname": os.uname()[1], "servicesFile": str(services), "servicesExists": document is not None,
                      "servicesCopyFrom": str(old_services) if document is None and old_services and old_services.is_file() else None,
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
problem = unsafe_folder(agent) or unsafe_folder(config_dir) if agent != default_agent else None
if problem:  # checked again now that the folders exist: someone else may have made them first
    print(json.dumps({"ok": False, "agentDir": str(agent), "error": f"Refusing {agent}: {problem}. Use a folder that only "
                      "this user (or root) can write."}))
    sys.exit(0)
for name, data in payload["files"].items():
    target = agent / name
    target.write_bytes(base64.b64decode(data))
    try:
        target.chmod(0o700)
    except OSError:  # a FAT flash drive (Unraid's /boot) has no file modes; python3 still reads the file
        pass
services = config_dir / "services.json"
created = False
copied_from = None
if not services.exists() and old_services and old_services.is_file():  # a move keeps the edited service list
    services.write_bytes(old_services.read_bytes())
    copied_from = str(old_services)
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
try:
    keys.chmod(0o600)
except OSError:  # root's keys on Unraid's FAT flash drive: no file modes there either
    pass
document = json.loads(services.read_text())
print(json.dumps({"ok": True, "agentDir": str(agent), "movedFrom": moved_from,
                  "python": sys.version.split()[0], "system": " ".join(os.uname()[i] for i in (0, 2, 4)),
                  "hostname": os.uname()[1], "servicesFile": str(services), "servicesCreated": created,
                  "servicesCopiedFrom": copied_from,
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
    """The host key you already accepted for this host (the strongest type), from ~/.ssh/known_hosts."""
    return known_host_keys(host, port, runner)[0]


def known_host_keys(host, port=22, runner=subprocess.run):
    """Every host key you accepted for this host, strongest type first, from ~/.ssh/known_hosts."""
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
    return sorted(found, key=lambda key: KEY_PREFERENCE.index(key.split()[0]))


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


def check_agent_dir(agent_dir):
    """None (the default folder in the home directory) or a safe absolute path for the readers."""
    if agent_dir is None:
        return None
    agent_dir = agent_dir.rstrip("/") or "/"
    if not AGENT_DIR_RE.fullmatch(agent_dir) or any(part in (".", "..") for part in agent_dir.split("/")):
        raise SshAddError("--agent-dir must be an absolute path of letters, digits, '.', '_', '-' and '/', with no "
                          "spaces or '..', e.g. /boot/config/labmon")
    return agent_dir


def installer_script(action, pubkey, agent_dir=None):
    """``action``: install, remove or check (reads only). Sent to ``python3 -`` on the node.
    ``agent_dir``: the folder for the readers and services.json (default: in the home directory)."""
    files = {name: base64.b64encode((ROOT / "agent" / name).read_bytes()).decode() for name in READERS} if action == "install" else {}
    payload = base64.b64encode(json.dumps({"action": action, "pubkey": pubkey, "files": files, "readers": READERS,
                                           "agent_dir": check_agent_dir(agent_dir)}).encode()).decode()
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


def summary(node_id, target, port, role, host_print, installed, reading, again=False):
    metrics = reading["metrics"]
    def pct(value):
        return "-" if value is None else f"{value:.0f}%"
    return "\n".join([
        f"Reinstalled the readers on SSH node {node_id}; its registry record is unchanged" if again
        else f"Add SSH node {node_id} ({role})",
        f"  readers:   {installed.get('agentDir') or DEFAULT_AGENT_DIR}"
        + (f" (moved from {installed['movedFrom']}; the old copies there stay)" if installed.get("movedFrom") else ""),
        f"  ssh:       {target}" + (f" port {port}" if port != 22 else ""),
        f"  host key:  {host_print} (from your known_hosts; the hub will accept no other)",
        f"  system:    {installed.get('system')} {installed.get('hostname')}, Python {installed.get('python')}",
        f"  reading:   CPU {pct(metrics.get('cpuPercent'))}, memory {pct(metrics.get('memoryPercent'))}, disk {pct(metrics.get('diskPercent'))}",
        f"  services:  {len(reading['services'])} listed in {installed.get('servicesFile')}"
        + (" (suggested now; review it)" if installed.get("servicesCreated") else "")
        + (f" (copied from {installed['servicesCopiedFrom']})" if installed.get("servicesCopiedFrom") else ""),
        f"  containers and VMs: {len(reading['environments'])} from {', '.join(installed.get('environmentSources') or []) or 'none configured'}",
        "  The hub's key on the node runs only the reader: restrict, forced command.",
    ])


def check_summary(node_id, target, port, role, host_print, found, key_path, key_exists, again=False):
    services = (f"{found.get('services')} listed in {found.get('servicesFile')} (kept)" if found.get("servicesExists")
                else f"{found['servicesCopyFrom']} copied to {found.get('servicesFile')}" if found.get("servicesCopyFrom")
                else f"a list suggested from the machine's services, in {found.get('servicesFile')}")
    return "\n".join([
        f"Would reinstall the readers on SSH node {node_id} (already registered; its record stays as it is)" if again
        else f"Would add SSH node {node_id} ({role})",
        f"  ssh:       {target}" + (f" port {port}" if port != 22 else ""),
        f"  host key:  {host_print} (from your known_hosts; the hub will accept no other)",
        f"  system:    {found.get('system')} {found.get('hostname')}, Python {found.get('python')}",
        f"  readers:   copied to {found.get('agentDir') or DEFAULT_AGENT_DIR}" + (" (replacing the ones there)" if found.get("readersInstalled") else "")
        + (f" (moved from {found['movedFrom']})" if found.get("movedFrom") else ""),
        f"  services:  {services}",
        f"  containers and VMs: from {', '.join(found.get('environmentSources') or []) or 'none found'}",
        f"  hub key:   {key_path}" + ("" if key_exists else " (created first)") + ", added to ~/.ssh/authorized_keys there"
        + (" (replacing its line)" if found.get("hubKeyPresent") else "") + " with restrict and a forced command: it runs only the reader.",
        "  Then the hub reads the node once through that key" + ("." if again else " and adds it to the registry."),
        "  Nothing has been changed yet.",
    ])


def add_command(node_id, target, port, role, name, config_file=None, agent_dir=None):
    words = ["python3", "scripts/node_enroll.py"] + (["--config", str(config_file)] if config_file else [])
    words += ["ssh-add", node_id, "--target", target] + (["--role", role] if role else [])
    words += ["--port", str(port)] if port != 22 else []
    words += ["--name", name] if name else []
    words += ["--agent-dir", agent_dir] if agent_dir else []
    return " ".join(shlex.quote(word) for word in words + ["--yes"])


def registered_again(registry, node_id, target, port, host_keys):
    """The pinned host key when ``node_id`` is an SSH node with this target that ssh-add may reinstall, else None.
    Refuses an id that is taken by anything else, and a node whose pinned key is not among ``host_keys`` (from
    your known_hosts)."""
    row = next((n for n in registry["nodes"] if n["id"] == node_id), None)
    if row is None:
        return None
    if (row.get("transport") != "ssh" or row.get("ssh_target") != target or row.get("ssh_port", 22) != port
            or row.get("retired_at") or row.get("managed", True) is not True):
        raise SshAddError(f"{node_id} is already in the registry (running ssh-add again only reinstalls an SSH node that is "
                          "monitored, with the same --target and --port)")
    pinned = " ".join(str(row.get("ssh_host_key") or "").split()[:2])
    if pinned not in host_keys:
        raise SshAddError(f"The host key for {target} in your ~/.ssh/known_hosts is not the one the hub pins for {node_id}. "
                          "Check the node's fingerprint first; if its key really changed, see \"SSH host key changed\" in "
                          "the operations guide.")
    return pinned


def ssh_add(node_id, *, config, target, role, port=22, name=None, assume_yes=False, confirm=None, runner=subprocess.run,
            reader_factory=SshReader, registry_ops=None, check_only=False, config_file=None, agent_dir=None):
    """Install the reader, read once, confirm, then register. ``registry_ops`` = (read, with_node, write) for tests.
    ``check_only``: only read the machine and say what would happen; nothing is installed, created or written.
    ``config_file``: the --config the operator gave, kept in the command the check suggests next.
    ``agent_dir``: where the readers go on the node (default: in its home folder).
    For a node that is already registered with this target, it only reinstalls the readers and the key line."""
    _, host = split_target(target, port)
    agent_dir = check_agent_dir(agent_dir)
    read_registry, registry_with_node, write_registry = registry_ops
    registry = read_registry(config.registry)
    host_keys = known_host_keys(host, port, runner)
    pinned = registered_again(registry, node_id, target, port, host_keys)
    again, host_key = pinned is not None, pinned or host_keys[0]
    if not again and not role:
        raise SshAddError("--role is required to add a node: what it does, shown on the dashboard")
    ignored = [flag for flag, value in (("--name", name), ("--role", role)) if again and value]
    ignored_line = (f"  {' and '.join(ignored)} not applied: a reinstall keeps the registry record (change it in "
                    f"{config.registry})") if ignored else None
    if check_only:
        pubkey_path = Path(str(config.ssh_key) + ".pub")
        key_exists = pubkey_path.exists()
        found = operator_ssh(target, port, installer_script("check", pubkey_path.read_text().strip() if key_exists else "", agent_dir),
                             runner)
        if not found.get("ok"):
            raise SshAddError(found.get("error") or "Reading the machine failed")
        host_print = fingerprint(host_key, runner)
        text = check_summary(node_id, target, port, role, host_print, found, config.ssh_key, key_exists, again)
        text += f"\n{ignored_line}" if ignored_line else ""
        command = add_command(node_id, target, port, None if again else role, None if again else name, config_file, agent_dir)
        return {"ok": True, "node": node_id, "checked": True, "hostKey": host_print, "summary": text.splitlines(),
                "next": f"Show this summary to the owner. Only if they approve, run: {command}"}
    pubkey = ensure_key(config.ssh_key, comment=f"labmon-hub@{config.hub_node}", runner=runner)
    installed = operator_ssh(target, port, installer_script("install", pubkey, agent_dir), runner)
    if not installed.get("ok"):
        raise SshAddError(installed.get("error") or "Installing the reader failed")
    node = {"id": node_id, "transport": "ssh", "ssh_target": target, "ssh_port": port}
    reading = first_reading(config, node, host_key, reader_factory)
    text = summary(node_id, target, port, role, fingerprint(host_key, runner), installed, reading, again)
    text += f"\n{ignored_line}" if ignored_line else ""
    if again:
        return {"ok": True, "node": node_id, "transport": "ssh", "reinstalled": True, "hostKey": fingerprint(host_key, runner),
                "summary": text.splitlines(), "next": "The hub reads the node again at its next poll; no restart is needed."}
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


def ssh_remove(target, *, config, port=22, runner=subprocess.run, agent_dir=None):
    split_target(target, port)
    agent_dir = check_agent_dir(agent_dir)
    pubkey_path = Path(str(config.ssh_key) + ".pub")
    if not pubkey_path.exists():
        raise SshAddError(f"{pubkey_path} not found; this hub has no SSH monitoring key")
    result = operator_ssh(target, port, installer_script("remove", pubkey_path.read_text().strip(), agent_dir), runner)
    return {"ok": bool(result.get("ok")), "target": target, **result,
            "next": "Retire the node in the registry too: python3 scripts/node_registry.py retire <id> --apply"}
