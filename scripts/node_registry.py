#!/usr/bin/env python3
"""Validate, inspect and retire nodes in the LabMon node registry.

The registry is the allow-list: the hub collects only nodes recorded here, and
a Tailscale peer is never adopted just because it is visible. A node is
reached over Tailscale (the default) or, with ``"transport": "ssh"``, over
SSH with a pinned host key (``ssh_target``, ``ssh_host_key``, optional
``ssh_port``). Commands are read-only unless ``--apply`` is given.

  validate                 check the registry file
  check-tailscale          compare the registry with `tailscale status --json`
  retire <id> [--apply]    stop monitoring a node (keeps its record)
  remove <id> [--apply]    delete a retired node's record, so the same id can be added again
"""
from __future__ import annotations

import argparse
import copy
import datetime as dt
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any

try:
    from labmon_config import ConfigError, load_config, tailscale_binary
except ImportError:  # pragma: no cover - imported as scripts.node_registry
    from scripts.labmon_config import ConfigError, load_config, tailscale_binary

ID_RE = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
DNS_LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,62}$")
SSH_TARGET_RE = re.compile(r"^(?:[a-z_][a-z0-9_-]{0,31}@)?[A-Za-z0-9_.-]{1,253}$")
NODEKEY_RE = re.compile(r"^nodekey:[a-f0-9]{64}$")
TRANSPORTS = ("tailscale", "ssh")
SSH_USER_AT_HOST_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}@[A-Za-z0-9][A-Za-z0-9.-]{0,252}$")
HOST_KEY_RE = re.compile(r"^(ssh-ed25519|ecdsa-sha2-nistp(?:256|384|521)|ssh-rsa) [A-Za-z0-9+/]{40,1000}={0,3}$")
RUNTIMES = ("host", "macos", "docker", "incus", "podman")
# Optional labels for grouping and filtering nodes on the dashboard. dashboard_spec.TAG_RE must match.
TAG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}$")
MAX_TAGS = 16
EMPTY_REGISTRY = {"schema": 1, "nodes": []}
OFFLINE_ALERT_MAX_MINUTES = 10080  # a week; the same limit as alerts.OFFLINE_ALERT_MAX_MINUTES


class RegistryError(ValueError):
    """A registry or Tailscale state failed validation."""


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def safe_json(path: Path, value) -> None:
    """Atomic, private (0600) JSON write."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def load_registry(path: Path) -> dict[str, Any]:
    try:
        document = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise RegistryError(f"registry not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise RegistryError(f"registry is not valid JSON: {exc}") from exc
    validate_registry(document)
    return document


def _text(node: dict, field: str, prefix: str, limit: int, required: bool = True) -> str | None:
    value = node.get(field)
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise RegistryError(f"{prefix}.{field} must be 1-{limit} characters")
    return value


def _validate_identity(node: dict, prefix: str, seen: dict[str, set]) -> None:
    pending = node.get("managed", True) is False
    address = node.get("tailscale_ipv4")
    if address is not None or not pending:
        try:
            parsed = ipaddress.ip_address(address)
        except (TypeError, ValueError) as exc:
            raise RegistryError(f"{prefix}.tailscale_ipv4 is not an IP address") from exc
        if parsed.version != 4 or address in seen["ips"]:
            raise RegistryError(f"{prefix}.tailscale_ipv4 must be a unique IPv4 address")
        seen["ips"].add(address)
    key = node.get("tailscale_public_key")
    if key is not None or not pending:
        if not isinstance(key, str) or not NODEKEY_RE.fullmatch(key) or key in seen["keys"]:
            raise RegistryError(f"{prefix}.tailscale_public_key must be a unique nodekey fingerprint")
        seen["keys"].add(key)


def _validate_node(node: Any, prefix: str, seen: dict[str, set]) -> None:
    if not isinstance(node, dict):
        raise RegistryError(f"{prefix} must be an object")
    if "managed" in node and type(node["managed"]) is not bool:
        raise RegistryError(f"{prefix}.managed must be boolean")
    ident = node.get("id")
    if not isinstance(ident, str) or not ID_RE.fullmatch(ident) or ident in seen["ids"]:
        raise RegistryError(f"{prefix}.id is invalid or duplicated")
    seen["ids"].add(ident)
    hostname = node.get("hostname")
    if not isinstance(hostname, str) or not DNS_LABEL_RE.fullmatch(hostname) or hostname in seen["hosts"]:
        raise RegistryError(f"{prefix}.hostname is invalid or duplicated")
    seen["hosts"].add(hostname)
    target = node.get("ssh_target")
    if target is not None and (not isinstance(target, str) or not SSH_TARGET_RE.fullmatch(target)):
        raise RegistryError(f"{prefix}.ssh_target must be an SSH alias or user@host")
    if node.get("runtime", "host") not in RUNTIMES:
        raise RegistryError(f"{prefix}.runtime must be one of {', '.join(RUNTIMES)}")
    _text(node, "role", prefix, 240)
    _text(node, "name", prefix, 120, required=False)
    _validate_tags(node.get("tags"), prefix)
    monitoring = node.get("monitoring", {"enabled": True})
    if not isinstance(monitoring, dict) or type(monitoring.get("enabled")) is not bool:
        raise RegistryError(f"{prefix}.monitoring.enabled must be boolean")
    offline_alert = node.get("offline_alert", True)  # false, or minutes, for a node that sleeps
    if type(offline_alert) is not bool and (type(offline_alert) is not int or not 1 <= offline_alert <= OFFLINE_ALERT_MAX_MINUTES):
        raise RegistryError(f"{prefix}.offline_alert must be true, false or minutes from 1 to {OFFLINE_ALERT_MAX_MINUTES}")
    transport = node.get("transport", "tailscale")
    if transport not in TRANSPORTS:
        raise RegistryError(f"{prefix}.transport must be one of {', '.join(TRANSPORTS)}")
    if transport == "ssh":
        _validate_ssh(node, prefix, seen)
        if node.get("tailscale_ipv4") is None and node.get("tailscale_public_key") is None:
            return  # an SSH node needs no Tailscale identity
    _validate_identity(node, prefix, seen)


def _validate_tags(tags: Any, prefix: str) -> None:
    """Optional tags: distinct lowercase labels such as "rack-a" or "gpu"."""
    if tags is None:
        return
    if (not isinstance(tags, list) or len(tags) > MAX_TAGS or len(set(map(str, tags))) != len(tags)
            or not all(isinstance(tag, str) and TAG_RE.fullmatch(tag) for tag in tags)):
        raise RegistryError(f"{prefix}.tags must be a list of at most {MAX_TAGS} distinct tags, each 1-32 lowercase "
                            "letters, digits, dots, dashes or underscores, starting with a letter or digit")


def is_ssh(node: dict) -> bool:
    return node.get("transport", "tailscale") == "ssh"


def _validate_ssh(node: dict, prefix: str, seen: dict[str, set]) -> None:
    """An SSH node: user@host, an optional port, and the host key the hub pins."""
    target, port = node.get("ssh_target"), node.get("ssh_port", 22)
    if not isinstance(target, str) or not SSH_USER_AT_HOST_RE.fullmatch(target):
        raise RegistryError(f"{prefix}.ssh_target must be user@host for an SSH node (no SSH config aliases)")
    if type(port) is not int or not 1 <= port <= 65535:
        raise RegistryError(f"{prefix}.ssh_port must be a TCP port number")
    if (target, port) in seen["ssh"]:
        raise RegistryError(f"{prefix}.ssh_target is already used by another node")
    seen["ssh"].add((target, port))
    key = node.get("ssh_host_key")
    if not isinstance(key, str) or not HOST_KEY_RE.fullmatch(key):
        raise RegistryError(f"{prefix}.ssh_host_key must be the node's SSH host public key, e.g. \"ssh-ed25519 AAAA...\"")


def validate_registry(document: Any) -> None:
    if not isinstance(document, dict) or document.get("schema") != 1:
        raise RegistryError("registry must be an object with schema 1")
    nodes = document.get("nodes")
    if not isinstance(nodes, list):
        raise RegistryError("registry nodes must be a list (it may be empty)")
    seen: dict[str, set] = {"ids": set(), "hosts": set(), "ips": set(), "keys": set(), "ssh": set()}
    for index, node in enumerate(nodes):
        _validate_node(node, f"nodes[{index}]", seen)


def is_monitored(node: dict) -> bool:
    return node.get("managed", True) is True and node.get("monitoring", {"enabled": True}).get("enabled") is True


def ssh_target(node: dict, config) -> str:
    """The node's SSH destination: its explicit target or node_user@<host>.<tailnet>."""
    return node.get("ssh_target") or f"{config.node_user}@{config.node_hostname(node['hostname'])}"


# ---- Tailscale observation ----------------------------------------------------

def tailscale_status(runner=subprocess.run) -> dict[str, Any]:
    binary = tailscale_binary()
    if not binary:
        raise RegistryError("the tailscale command was not found")
    try:
        result = runner([binary, "status", "--json"], check=True, capture_output=True, text=True, timeout=8)
        return json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        raise RegistryError(f"could not read tailscale status: {exc}") from exc


def peer_map(status: dict) -> dict[str, dict]:
    """Observed peers keyed by lowercase MagicDNS name, IPv4 picked explicitly."""
    peers = status.get("Peer") if isinstance(status, dict) else None
    if not isinstance(peers, dict):
        raise RegistryError("tailscale status has no Peer map")
    result = {}
    # This machine is in "Self", not "Peer": include it, so the hub can be one of its own nodes.
    me = status.get("Self") if isinstance(status.get("Self"), dict) else None
    rows = [(row, False) for row in peers.values()] + ([(me, True)] if me else [])
    for row, is_self in rows:
        if not isinstance(row, dict):
            continue
        dns = str(row.get("DNSName", "")).rstrip(".").lower()
        if not dns:
            continue
        result[dns] = {
            "dns": dns,
            "hostname": row.get("HostName") if isinstance(row.get("HostName"), str) else "",
            "public_key": row.get("PublicKey") if isinstance(row.get("PublicKey"), str) else "",
            # Self is online whenever tailscaled is running, which the caller already required.
            "online": row.get("Online") is True or (is_self and status.get("BackendState") == "Running"),
            # Tailscale may list an IPv6 address first.
            "tailscale_ip": next((a for a in (row.get("TailscaleIPs") or []) if isinstance(a, str) and "." in a), None),
        }
    return result


def check_tailscale(document: dict, status: dict, tailnet_domain: str) -> dict[str, Any]:
    peers = peer_map(status)
    results = []
    for node in document["nodes"]:
        if is_ssh(node):
            results.append({"id": node["id"], "state": "ssh", "ssh_target": node["ssh_target"]})
            continue
        observed = peers.get(f"{node['hostname']}.{tailnet_domain}".lower())
        row = {"id": node["id"], "expected_ipv4": node.get("tailscale_ipv4")}
        if observed is None:
            row["state"] = "missing"
        elif not observed["online"]:
            row.update(state="offline", observed_ipv4=observed["tailscale_ip"])
        elif node.get("tailscale_public_key") and observed["public_key"] != node["tailscale_public_key"]:
            row.update(state="identity_changed", observed_ipv4=observed["tailscale_ip"])
        elif observed["tailscale_ip"] != node.get("tailscale_ipv4"):
            row.update(state="address_changed", observed_ipv4=observed["tailscale_ip"])
        else:
            row["state"] = "ok"
        results.append(row)
    registered = {f"{node['hostname']}.{tailnet_domain}".lower() for node in document["nodes"]}
    unregistered = sorted(
        ({"dns": dns, "online": peer["online"], "ipv4": peer["tailscale_ip"]} for dns, peer in peers.items() if dns not in registered),
        key=lambda item: item["dns"],
    )
    return {"nodes": results, "unregistered_peers": unregistered}


# ---- changes -------------------------------------------------------------------

def backup(path: Path, state_dir: Path) -> str | None:
    if not path.exists():
        return None
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    target = state_dir / "backups" / stamp / path.name
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    shutil.copy2(path, target)
    os.chmod(target, 0o600)
    return str(target)


def write_receipt(state_dir: Path, action: str, node_id: str, receipt: dict) -> str:
    stamp = receipt["at"].replace(":", "").replace("+00:00", "Z")
    path = state_dir / "receipts" / f"{stamp}-{action}-{node_id}.json"
    safe_json(path, receipt)
    return str(path)


def registry_with_node(document: dict, entry: dict) -> dict:
    """A validated copy of the registry with one new node appended."""
    if any(row["id"] == entry.get("id") for row in document["nodes"]):
        raise RegistryError(f"{entry.get('id')} is already in the registry")
    candidate = {**copy.deepcopy(document), "nodes": [*copy.deepcopy(document["nodes"]), dict(entry)]}
    validate_registry(candidate)
    return candidate


def registry_without_monitoring(document: dict, node_id: str, at: str) -> dict:
    """A validated copy in which ``node_id`` is kept but no longer managed."""
    if not any(row["id"] == node_id for row in document["nodes"]):
        raise RegistryError(f"{node_id} is not in the registry")
    nodes = [
        {**row, "managed": False, "retired_at": at} if row["id"] == node_id else copy.deepcopy(row)
        for row in document["nodes"]
    ]
    candidate = {**copy.deepcopy(document), "nodes": nodes}
    validate_registry(candidate)
    return candidate


def retire(node_id: str, *, registry_path: Path, state_dir: Path, apply: bool = False) -> dict:
    document = load_registry(registry_path)
    at = now()
    candidate = registry_without_monitoring(document, node_id, at)
    receipt = {"version": 1, "at": at, "action": "retire", "node": node_id, "ok": True, "applied": False}
    if apply:
        receipt["backup"] = backup(registry_path, state_dir)
        safe_json(registry_path, candidate)
        receipt["applied"] = True
        receipt["receipt"] = write_receipt(state_dir, "retire", node_id, receipt)
    return receipt


def remove(node_id: str, *, registry_path: Path, state_dir: Path, apply: bool = False) -> dict:
    """Delete a retired node's record. Only retired nodes: retiring first is what stops the hub reading it."""
    document = load_registry(registry_path)
    row = next((r for r in document["nodes"] if r["id"] == node_id), None)
    if row is None:
        raise RegistryError(f"{node_id} is not in the registry")
    if not row.get("retired_at"):
        raise RegistryError(f"{node_id} is still monitored; retire it first: node_registry.py retire {node_id} --apply")
    candidate = {**copy.deepcopy(document), "nodes": [copy.deepcopy(r) for r in document["nodes"] if r["id"] != node_id]}
    validate_registry(candidate)
    receipt = {"version": 1, "at": now(), "action": "remove", "node": node_id, "ok": True, "applied": False, "removed": row}
    if apply:
        receipt["backup"] = backup(registry_path, state_dir)
        safe_json(registry_path, candidate)
        receipt["applied"] = True
        receipt["receipt"] = write_receipt(state_dir, "remove", node_id, receipt)
        receipt["next"] = f"To add it again: python3 scripts/node_enroll.py bundle {node_id} --role ..."
    return receipt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", help="LabMon config file (default: $LABMON_CONFIG or ~/.config/labmon/config.json)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("validate", help="validate the registry")
    check = sub.add_parser("check-tailscale", help="compare the registry with local tailscale status")
    check.add_argument("--status-file", type=Path, help="read captured `tailscale status --json` output instead")
    retire_parser = sub.add_parser("retire", help="stop monitoring a node; its record is kept")
    retire_parser.add_argument("node")
    retire_parser.add_argument("--apply", action="store_true", help="write the change (default is a dry run)")
    remove_parser = sub.add_parser("remove", help="delete a retired node's record, so the id can be added again")
    remove_parser.add_argument("node")
    remove_parser.add_argument("--apply", action="store_true", help="write the change (default is a dry run)")
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
        if args.command == "retire":
            result = retire(args.node, registry_path=config.registry, state_dir=config.state_dir / "registry", apply=args.apply)
        elif args.command == "remove":
            result = remove(args.node, registry_path=config.registry, state_dir=config.state_dir / "registry", apply=args.apply)
        else:
            document = load_registry(config.registry)
            if args.command == "validate":
                result = {"ok": True, "nodes": [node["id"] for node in document["nodes"]]}
            else:
                status = json.loads(args.status_file.read_text(encoding="utf-8")) if args.status_file else tailscale_status()
                result = check_tailscale(document, status, config.tailnet_domain)
        print(json.dumps(result, indent=2))
        return 0
    except (RegistryError, ConfigError) as exc:
        print(f"node-registry: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
