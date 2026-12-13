#!/usr/bin/env python3
"""Enroll a new node: build its bundle, then verify and approve it on the hub.

Authority stays with the hub operator. A bundle carries no secret: only the
hub's public enrollment key, checksummed agent files, and a one-time nonce that
ties the node's answer to this request. Nothing the node reports is trusted
on its own. ``enroll`` checks every claim against what this machine observes
directly (Tailscale peer identity, the SSH host key it authenticated, the
service reader checksum, the collector), shows the result, and changes the
registry only after the operator types the node id to confirm.

  bundle  <id> --role TEXT [--runtime ...] [--ssh-target ...] [--ttl-hours N]
  deliver <id>            copy and unpack the bundle over existing SSH
  enroll  <id> [--yes]    pull manifest, verify, confirm, add to the registry
  enroll  <id> --check    verify only and print the summary to approve (for agents: show it to the owner,
                          then run "enroll <id> --yes" only after they approve)

Nodes that are already enrolled:

  update-bundle <id> [--rekey]   current readers, Glances pins and settings for a registered node; then
                                 `deliver <id>` and run `python3 prepare_node.py update` on the node.
                                 --rekey gives the collector a new password (the hub uses it at once).

Nodes without Tailscale (any Linux machine you can SSH to):

  ssh-add <id> --target user@host --role TEXT [--port N] [--name TEXT] [--agent-dir DIR] [--yes]
  ssh-add <id> --target user@host --role TEXT [--port N] --check
                          read the machine and print what ssh-add would do, changing nothing (for agents: show it
                          to the owner, then run the same command with --yes only after they approve)
  ssh-add <id> --target user@host   for a registered SSH node: reinstall its readers and key (after a reboot lost them)
  ssh-remove --target user@host [--port N] [--agent-dir DIR]   take the hub's key and readers off a node
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import http.client
import json
from pathlib import Path
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import tarfile

try:
    from collector_auth import USERNAME as COLLECTOR_USER, basic_header, glances_hash, new_password, password_of, remember
    from labmon_config import ConfigError, load_config
    from ssh_collector import ensure_key
    from node_registry import (EMPTY_REGISTRY, RUNTIMES, RegistryError, backup, is_ssh, load_registry, now as utc_now,
                               peer_map, registry_with_node, safe_json, tailscale_status, write_receipt)
except ImportError:  # pragma: no cover - imported as scripts.node_enroll
    from scripts.collector_auth import USERNAME as COLLECTOR_USER, basic_header, glances_hash, new_password, password_of, remember
    from scripts.labmon_config import ConfigError, load_config
    from scripts.ssh_collector import ensure_key
    from scripts.node_registry import (EMPTY_REGISTRY, RUNTIMES, RegistryError, backup, is_ssh, load_registry, now as utc_now,
                                       peer_map, registry_with_node, safe_json, tailscale_status, write_receipt)

ROOT = Path(__file__).resolve().parents[1]
AGENT_DIR = ROOT / "agent"
BUNDLE_FILES = ("prepare_node.py", "README.md")
# Glances and every dependency, pinned by version and hash in agent/glances-requirements.txt (written
# from glances-requirements.in; scripts/check_pins.py checks the pins against PyPI's advisories).
GLANCES_REQUIREMENTS = AGENT_DIR / "glances-requirements.txt"
REMOTE_MANIFEST = ".local/state/labmon-agent/manifest.json"
DEFAULT_TTL_HOURS = 24
SAFE_ID = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
SSH_OPTIONS = ["-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=10"]
PROBE_TIMEOUT_SECONDS = 6


class EnrollError(Exception):
    pass


def now():
    return dt.datetime.now(dt.timezone.utc)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def run(argv, *, timeout=30, input_bytes=None):
    # Without input, give the child /dev/null: an inherited stdin lets ssh
    # swallow the operator's typed approval before the prompt can read it.
    stdin = {"input": input_bytes} if input_bytes is not None else {"stdin": subprocess.DEVNULL}
    try:
        return subprocess.run(argv, capture_output=True, timeout=timeout, check=False, **stdin)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise EnrollError(f"Command failed to run: {argv[0]}: {error}") from error


def enrollment_dir(state_dir: Path, node_id: str) -> Path:
    return state_dir / "enrollments" / node_id


def safe_node_id(node_id: str) -> str:
    if not SAFE_ID.fullmatch(node_id):
        raise EnrollError("Node id must be lowercase letters, digits and dashes")
    return node_id


def read_registry(path: Path) -> dict:
    """The registry, or an empty one if the operator has not created it yet."""
    return load_registry(path) if Path(path).exists() else json.loads(json.dumps(EMPTY_REGISTRY))


def ssh_config(target: str) -> dict:
    result = run(["ssh", "-G", target])
    if result.returncode != 0:
        raise EnrollError(f"ssh -G {target} failed")
    config = {}
    for line in result.stdout.decode().splitlines():
        key, _, value = line.partition(" ")
        config.setdefault(key, value)
    return config


def enrollment_key(config) -> Path:
    """The hub's own key for reading a new node's manifest once. It is never the owner's login key, so restricting it
    on the node (``restrict``, a forced ``cat`` of the manifest) cannot lock the owner out, wherever their own keys
    live (NixOS's /etc/ssh/authorized_keys.d, AuthorizedKeysCommand, LDAP)."""
    return Path(config.ssh_key).with_name("labmon_enroll_ed25519")


def enrollment_pubkey(config) -> str:
    try:
        return ensure_key(enrollment_key(config), comment=f"labmon-enroll@{config.hub_node}")
    except OSError as error:
        raise EnrollError(f"Could not create the hub's enrollment key: {error}") from error


def payload_files() -> dict:
    return {
        "read_services.py": (AGENT_DIR / "read_services.py").read_bytes(),
        "read_environments.py": (AGENT_DIR / "read_environments.py").read_bytes(),
        "read_facts.py": (AGENT_DIR / "read_facts.py").read_bytes(),
        "macos_sensors.py": (AGENT_DIR / "macos_sensors.py").read_bytes(),
        "read_processes.py": (AGENT_DIR / "read_processes.py").read_bytes(),
        "read_storage.py": (AGENT_DIR / "read_storage.py").read_bytes(),
        "glances-requirements.txt": GLANCES_REQUIREMENTS.read_bytes(),
    }


def build_enrollment(node_id, *, role, runtime, ssh_target, pubkey, tailnet, payload, ttl_hours, created=None):
    created = created or now()
    return {
        "schema": 1,
        "node_id": node_id,
        "nonce": secrets.token_hex(16),
        "created_at": created.isoformat(timespec="seconds"),
        "expires_at": (created + dt.timedelta(hours=ttl_hours)).isoformat(timespec="seconds"),
        "role": role,
        "runtime": runtime,
        "ssh_target": ssh_target,
        "coordinator_pubkey": pubkey,
        "tailnet": dict(tailnet),
        "payload": {path: sha256_bytes(data) for path, data in sorted(payload.items())},
    }


def write_bundle(directory: Path, enrollment: dict, payload: dict) -> Path:
    bundle_dir = directory / "bundle"
    if bundle_dir.exists():
        shutil.rmtree(bundle_dir)
    (bundle_dir / "payload").mkdir(parents=True, mode=0o700)
    for name in BUNDLE_FILES:
        shutil.copy2(AGENT_DIR / name, bundle_dir / name)
    for relative, data in payload.items():
        (bundle_dir / "payload" / relative).write_bytes(data)
    (bundle_dir / "enrollment.json").write_text(json.dumps(enrollment, indent=2) + "\n")
    archive = directory / f"onboard-{enrollment['node_id']}.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(bundle_dir, arcname=f"onboard-{enrollment['node_id']}")
    archive.chmod(0o600)
    return archive


def bundle(node_id, *, config, role, runtime="host", ssh_target=None, ttl_hours=DEFAULT_TTL_HOURS, pubkey=None):
    node_id = safe_node_id(node_id)
    if runtime not in RUNTIMES:
        raise EnrollError(f"runtime must be one of {', '.join(RUNTIMES)}")
    existing = next((row for row in read_registry(config.registry)["nodes"] if row["id"] == node_id), None)
    if existing is not None and existing.get("retired_at"):
        raise EnrollError(f"{node_id} is retired but still in the registry. To add it again, remove its record first: "
                          f"python3 scripts/node_registry.py remove {node_id} --apply")
    if existing is not None:
        raise EnrollError(f"{node_id} is already registered. To update its readers, Glances or collector password, run: "
                          f"python3 scripts/node_enroll.py update-bundle {node_id}")
    target = ssh_target or f"{config.node_user}@{config.node_hostname(node_id)}"
    payload = payload_files()
    tailnet = {"dns_suffix": config.tailnet_domain, "collector_port": config.collector_port}
    enrollment = build_enrollment(node_id, role=role, runtime=runtime, ssh_target=target,
                                  pubkey=pubkey or enrollment_pubkey(config), tailnet=tailnet,
                                  payload=payload, ttl_hours=ttl_hours)
    # The collector's password stays on the hub; the node gets only the hash Glances checks against.
    password = new_password()
    enrollment["collector_auth"] = {"username": COLLECTOR_USER, "hash": glances_hash(password)}
    remember(config.collector_passwords, node_id, password)
    directory = enrollment_dir(config.state_dir, node_id)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    archive = write_bundle(directory, enrollment, payload)
    pending = {key: enrollment[key] for key in ("node_id", "nonce", "created_at", "expires_at", "role", "runtime", "ssh_target", "payload")}
    pending["explicit_ssh_target"] = ssh_target is not None
    pending["collector_password"] = True
    pending["reader_sha256"] = enrollment["payload"]["read_services.py"]
    pending["archive"] = str(archive)
    pending["archive_sha256"] = sha256_bytes(archive.read_bytes())
    safe_json(directory / "pending.json", pending)
    return pending


def update_bundle(node_id, *, config, rekey=False, ttl_hours=DEFAULT_TTL_HOURS, pubkey=None):
    """A bundle that brings a registered Tailscale node's collector up to date: readers, Glances pins, glances.conf
    and the service unit. It keeps the collector's password unless ``rekey`` (or the hub has none for the node)."""
    node_id = safe_node_id(node_id)
    row = next((r for r in read_registry(config.registry)["nodes"] if r["id"] == node_id), None)
    if row is None:
        raise EnrollError(f"{node_id} is not registered; add it with `bundle`")
    if row.get("retired_at") or not row.get("managed", True):
        raise EnrollError(f"{node_id} is retired; nothing reads its collector")
    if is_ssh(row):
        raise EnrollError(f"{node_id} is read over SSH: run `ssh-remove` and `ssh-add` again to replace its readers")
    target = row.get("ssh_target") or f"{config.node_user}@{config.node_hostname(node_id)}"
    payload = payload_files()
    tailnet = {"dns_suffix": config.tailnet_domain, "collector_port": config.collector_port}
    enrollment = build_enrollment(node_id, role=row.get("role", ""), runtime=row.get("runtime", "host"), ssh_target=target,
                                  pubkey=pubkey or enrollment_pubkey(config), tailnet=tailnet, payload=payload, ttl_hours=ttl_hours)
    enrollment["purpose"] = "update"
    password = None if rekey else password_of(config.collector_passwords, node_id)
    rekeyed = password is None
    if rekeyed:
        password = new_password()
    enrollment["collector_auth"] = {"username": COLLECTOR_USER, "hash": glances_hash(password)}
    directory = enrollment_dir(config.state_dir, node_id)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    archive = write_bundle(directory, enrollment, payload)
    if rekeyed:  # from now on the hub sends the new password; the node accepts it once `update` has run there
        remember(config.collector_passwords, node_id, password)
    pending = {key: enrollment[key] for key in ("node_id", "nonce", "created_at", "expires_at", "role", "runtime", "ssh_target", "payload")}
    pending.update({"purpose": "update", "rekeyed": rekeyed, "archive": str(archive), "archive_sha256": sha256_bytes(archive.read_bytes())})
    safe_json(directory / "pending.json", pending)
    steps = [f"python3 scripts/node_enroll.py deliver {node_id}   (or copy {archive.name} to the node and unpack it)",
             f"on the node, in the unpacked folder: python3 prepare_node.py update"]
    note = ("The hub now uses a new collector password, so the node shows password_refused until `update` has run there."
            if rekeyed else "The collector keeps its password, so the hub keeps reading it throughout.")
    return {**pending, "ok": True, "next": steps, "note": note}


def load_pending(state_dir: Path, node_id: str) -> dict:
    path = enrollment_dir(state_dir, node_id) / "pending.json"
    try:
        pending = json.loads(path.read_text())
    except (OSError, ValueError) as error:
        raise EnrollError(f"No open enrollment for {node_id}; run `bundle` first") from error
    if dt.datetime.fromisoformat(pending["expires_at"]) < now():
        raise EnrollError(f"The {node_id} bundle expired at {pending['expires_at']}; build a new one")
    return pending


def deliver(node_id, *, state_dir):
    """Convenience for a node this machine can already reach over SSH."""
    pending = load_pending(state_dir, node_id)
    archive = Path(pending["archive"])
    if sha256_bytes(archive.read_bytes()) != pending["archive_sha256"]:
        raise EnrollError("Local bundle archive changed since it was built")
    remote_dir = f"labmon-onboarding/{node_id}"
    script = (f"set -e; rm -rf {shlex.quote(remote_dir)}; mkdir -p {shlex.quote(remote_dir)}; "
              f"tar -xzf - -C {shlex.quote(remote_dir)}; echo \"$HOME/{remote_dir}/onboard-{node_id}\"")
    result = run(["ssh", *SSH_OPTIONS, pending["ssh_target"], script], input_bytes=archive.read_bytes(), timeout=60)
    if result.returncode != 0:
        raise EnrollError("Delivery failed: " + result.stderr.decode()[-400:])
    return {"ok": True, "node": node_id, "bundle_dir": result.stdout.decode().strip()}


def known_host_fingerprints(target: str) -> set:
    """Fingerprints of the host keys this machine already trusts for the target."""
    config = ssh_config(target)
    name = config.get("hostkeyalias") or config.get("hostname") or target
    result = run(["ssh-keygen", "-F", name, "-l", "-E", "sha256"])
    prints = set()
    for line in result.stdout.decode().splitlines():
        parts = line.split()
        if len(parts) >= 3 and not line.startswith("#") and parts[2].startswith("SHA256:"):
            prints.add(parts[2])
    return prints


def pull_manifest(target: str, key: Path) -> dict:
    # StrictHostKeyChecking=yes: the read itself authenticates the node. Only the enrollment key is offered.
    result = run(["ssh", *SSH_OPTIONS, "-i", str(key), "-o", "IdentitiesOnly=yes", target, "cat", REMOTE_MANIFEST])
    if result.returncode != 0:
        raise EnrollError(f"Could not read the manifest on {target}; has `prepare_node.py all` run there?")
    try:
        return json.loads(result.stdout)
    except ValueError as error:
        raise EnrollError("Node manifest is not valid JSON") from error


def collector_status(ipv4: str, port: int, authorization=None):
    """The HTTP status of the collector's system endpoint, or None if it did not answer."""
    connection = http.client.HTTPConnection(ipv4, port, timeout=PROBE_TIMEOUT_SECONDS)
    headers = {"Connection": "close", **({"Authorization": authorization} if authorization else {})}
    try:
        connection.request("GET", "/api/4/system", headers=headers)
        return connection.getresponse().status
    except (OSError, http.client.HTTPException, ValueError):
        return None
    finally:
        connection.close()


def probe_collector(ipv4: str, port: int, password=None):
    """True if the collector answers; with a password, also whether it refuses requests without it."""
    if not password:
        return collector_status(ipv4, port) == 200
    return {"reachable": collector_status(ipv4, port, basic_header(password)) == 200,
            "locked": collector_status(ipv4, port) == 401}


def verify(pending, manifest, *, peer, known_prints, collector_ok):
    """Return (checks, problems). Each check compares a node claim to a hub observation."""
    evidence = manifest.get("evidence", {})
    device_prints = {key.get("fingerprint") for key in evidence.get("ssh_host_keys", [])}
    checks = {
        "nonce matches this bundle": manifest.get("nonce") == pending["nonce"] and manifest.get("node_id") == pending["node_id"],
        "Tailscale peer online": bool(peer and peer.get("online")),
        "Tailscale nodekey matches": bool(peer) and peer.get("public_key") == evidence.get("tailscale_public_key"),
        "Tailscale IPv4 matches": bool(peer) and peer.get("tailscale_ip") == evidence.get("tailscale_ipv4"),
        "SSH host key matches known_hosts": bool(known_prints) and known_prints <= device_prints,
        "service reader checksum matches bundle": evidence.get("service_reader_sha256") == pending["reader_sha256"],
        "collector reachable from hub": collector_ok["reachable"] if isinstance(collector_ok, dict) else collector_ok,
    }
    if pending.get("collector_password"):
        checks["collector refuses requests without its password"] = isinstance(collector_ok, dict) and collector_ok["locked"]
    return checks, [name for name, ok in checks.items() if not ok]


def registry_entry(pending, manifest):
    evidence = manifest["evidence"]
    entry = {
        "id": pending["node_id"],
        "hostname": pending["node_id"],
        "role": pending["role"],
        "runtime": pending["runtime"],
        "tailscale_ipv4": evidence["tailscale_ipv4"],
        "tailscale_public_key": evidence["tailscale_public_key"],
        "managed": True,
        "monitoring": {"enabled": True},
        "enrolled_at": utc_now(),
    }
    if pending.get("explicit_ssh_target"):
        entry["ssh_target"] = pending["ssh_target"]
    return entry


def prompt_stderr(prompt: str) -> str:
    """Prompt on stderr so stdout stays a single JSON document."""
    print(prompt, end="", file=sys.stderr, flush=True)
    line = sys.stdin.readline()
    if not line:
        raise EOFError
    return line


def confirm(node_id, summary, *, assume_yes=False, reader=prompt_stderr) -> bool:
    print(summary, file=sys.stderr)
    if assume_yes:
        return True
    try:
        answer = reader(f"Type '{node_id}' to approve enrolling this node: ")
    except EOFError:
        return False
    return answer.strip() == node_id


def format_summary(pending, manifest, checks):
    evidence = manifest.get("evidence", {})
    system = evidence.get("os", {})
    lines = [f"Enrollment request for {pending['node_id']} ({pending['role']})",
             f"  device: {evidence.get('hostname')} {system.get('system')} {system.get('release')} {system.get('arch')}",
             f"  tailscale: {evidence.get('tailscale_dns')} {evidence.get('tailscale_ipv4')} {evidence.get('tailscale_public_key')}"]
    lines += [f"  [{'ok' if ok else 'FAIL'}] {name}" for name, ok in checks.items()]
    return "\n".join(lines)


def observe_node(pending, config):
    manifest = pull_manifest(pending["ssh_target"], enrollment_key(config))
    peer = peer_map(tailscale_status()).get(config.node_hostname(pending["node_id"]).lower())
    known = known_host_fingerprints(pending["ssh_target"])
    password = None
    if pending.get("collector_password"):
        try:
            password = json.loads(Path(config.collector_passwords).read_text()).get(pending["node_id"])
        except (OSError, ValueError):
            password = None
    collector = probe_collector(manifest.get("evidence", {}).get("tailscale_ipv4", ""), config.collector_port, password)
    if pending.get("collector_password") and not password:
        collector = {"reachable": False, "locked": False}  # the hub lost the password: build a new bundle
    return manifest, peer, known, collector


def collector_hint(port):
    return (f"The hub got no answer from the collector on port {port}. On the node, check that it runs: "
            "systemctl --user status labmon-agent (Linux). Then check what could block the port: your Tailscale ACLs, "
            "and a firewall on the node (firewalld, ufw or the NixOS firewall). `python3 prepare_node.py check` on the "
            "node names the firewall and the command that lets the hub in.")


def enroll(node_id, *, config, assume_yes=False, reader=prompt_stderr, observe=None, check_only=False):
    """``observe`` lets tests replace the network observations."""
    node_id = safe_node_id(node_id)
    pending = load_pending(config.state_dir, node_id)
    if pending.get("purpose") == "update":
        raise EnrollError(f"The open bundle for {node_id} is an update bundle: it is applied on the node with "
                          "`prepare_node.py update`, and needs no enroll step")
    registry = read_registry(config.registry)
    manifest, peer, known, collector = observe() if observe else observe_node(pending, config)
    checks, problems = verify(pending, manifest, peer=peer, known_prints=known, collector_ok=collector)
    if problems:
        result = {"ok": False, "node": node_id, "blocked": "verification-failed", "problems": problems, "checks": checks}
        if "collector reachable from hub" in problems:
            result["hint"] = collector_hint(config.collector_port)
        return result
    if check_only:  # nothing is written; the owner reads this and decides
        return {"ok": True, "node": node_id, "checked": True, "summary": format_summary(pending, manifest, checks).splitlines(),
                "checks": checks, "next": f"Show this summary to the owner. Only if they approve, run: enroll {node_id} --yes"}
    if not confirm(node_id, format_summary(pending, manifest, checks), assume_yes=assume_yes, reader=reader):
        return {"ok": False, "node": node_id, "blocked": "not-approved", "checks": checks}
    candidate = registry_with_node(registry, registry_entry(pending, manifest))
    receipt = {"version": 1, "at": utc_now(), "action": "enroll", "node": node_id, "ok": True, "checks": checks}
    receipt["backup"] = backup(config.registry, config.state_dir)
    safe_json(config.registry, candidate)
    receipt["receipt"] = write_receipt(config.state_dir, "enroll", node_id, receipt)
    # The nonce is spent; a retry needs a new bundle.
    directory = enrollment_dir(config.state_dir, node_id)
    (directory / "pending.json").rename(directory / f"used-{pending['nonce'][:8]}.json")
    receipt["next"] = "The hub starts collecting from the new node within one poll; no restart is needed."
    return receipt


def ssh_add_command(args, config):
    try:
        from node_ssh import SshAddError, ssh_add
    except ImportError:  # pragma: no cover
        from scripts.node_ssh import SshAddError, ssh_add

    def write(path, document):
        backup(path, config.state_dir)
        safe_json(path, document)
    try:
        result = ssh_add(safe_node_id(args.node), config=config, target=args.target, role=args.role, port=args.port, name=args.name,
                         assume_yes=args.yes, confirm=lambda node, text: confirm(node, text),
                         registry_ops=(read_registry, registry_with_node, write), check_only=args.check,
                         config_file=args.config, agent_dir=args.agent_dir)
    except SshAddError as error:
        return {"ok": False, "node": args.node, "error": str(error)}
    if result.get("ok") and not result.get("checked"):
        result["receipt"] = write_receipt(config.state_dir, "ssh-add", args.node, {"version": 1, "at": utc_now(), **result})
    return result


def ssh_remove_command(args, config):
    try:
        from node_ssh import SshAddError, ssh_remove
    except ImportError:  # pragma: no cover
        from scripts.node_ssh import SshAddError, ssh_remove
    try:
        return ssh_remove(args.target, config=config, port=args.port, agent_dir=args.agent_dir)
    except SshAddError as error:
        return {"ok": False, "error": str(error)}


def parser():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config", help="LabMon config file (default: $LABMON_CONFIG or ~/.config/labmon/config.json)")
    sub = p.add_subparsers(dest="action", required=True)
    b = sub.add_parser("bundle", help="Build a one-time onboarding bundle for a new node")
    b.add_argument("node")
    b.add_argument("--role", required=True, help="What the node does, shown on the dashboard")
    b.add_argument("--runtime", choices=RUNTIMES, default="host")
    b.add_argument("--ssh-target", help="SSH alias or user@host (default: node_user@<node>.<tailnet_domain>)")
    b.add_argument("--ttl-hours", type=int, default=DEFAULT_TTL_HOURS)
    u = sub.add_parser("update-bundle", help="Build a bundle that updates a registered node's readers, Glances and settings")
    u.add_argument("node")
    u.add_argument("--rekey", action="store_true", help="Give the collector a new password (for password_refused)")
    u.add_argument("--ttl-hours", type=int, default=DEFAULT_TTL_HOURS)
    d = sub.add_parser("deliver", help="Copy and unpack the bundle on a node this machine can already SSH to")
    d.add_argument("node")
    e = sub.add_parser("enroll", help="Verify the node's manifest and, after approval, register it")
    e.add_argument("node")
    e.add_argument("--yes", action="store_true", help="Skip the typed confirmation (only after the owner approved the summary)")
    e.add_argument("--check", action="store_true", help="Verify and print the summary without registering anything")
    s = sub.add_parser("ssh-add", help="Add a node the hub reaches over SSH (no Tailscale needed)")
    s.add_argument("node")
    s.add_argument("--target", required=True, help="user@host; the host must already be in your ~/.ssh/known_hosts")
    s.add_argument("--port", type=int, default=22)
    s.add_argument("--role", help="What the node does, shown on the dashboard (required for a new node)")
    s.add_argument("--name", help="Display name (default: the node id)")
    s.add_argument("--agent-dir", help="Folder on the node for the readers and services.json, for appliances whose home "
                                       "folder is lost at reboot (e.g. /boot/config/labmon on Unraid; default: "
                                       "~/.local/share/labmon-agent and ~/.config/labmon-agent)")
    s.add_argument("--yes", action="store_true", help="Skip the typed confirmation")
    s.add_argument("--check", action="store_true",
                   help="Read the machine and print what would be installed and registered, changing nothing")
    r = sub.add_parser("ssh-remove", help="Remove the hub's key and the readers from an SSH node")
    r.add_argument("--target", required=True)
    r.add_argument("--port", type=int, default=22)
    r.add_argument("--agent-dir", help="Where the readers are (default: the folder in the hub's key line on the node)")
    return p


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        config = load_config(args.config)
        if args.action == "bundle":
            result = {"ok": True, **bundle(args.node, config=config, role=args.role, runtime=args.runtime,
                                           ssh_target=args.ssh_target, ttl_hours=args.ttl_hours)}
        elif args.action == "update-bundle":
            result = update_bundle(args.node, config=config, rekey=args.rekey, ttl_hours=args.ttl_hours)
        elif args.action == "deliver":
            result = deliver(args.node, state_dir=config.state_dir)
        elif args.action == "ssh-add":
            result = ssh_add_command(args, config)
        elif args.action == "ssh-remove":
            result = ssh_remove_command(args, config)
        else:
            result = enroll(args.node, config=config, assume_yes=args.yes, check_only=args.check)
    except (EnrollError, RegistryError, ConfigError) as error:
        result = {"ok": False, "error": str(error)}
    print(json.dumps(result, indent=2))
    return 0 if result.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())
