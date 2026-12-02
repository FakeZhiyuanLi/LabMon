"""Shared test helpers: import paths and synthetic, non-routable fixtures.

Addresses come from TEST-NET-1 (192.0.2.0/24, RFC 5737) and names from
example-tailnet.ts.net, so no test refers to a real tailnet, node or user.
"""
from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
for folder in ("scripts", "agent"):
    if str(ROOT / folder) not in sys.path:
        sys.path.insert(0, str(ROOT / folder))

from labmon_config import parse_config  # noqa: E402

TAILNET = "example-tailnet.ts.net"
PUBKEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExampleExampleExampleExampleExampleExample operator"


def nodekey(digit: str) -> str:
    """A well-formed but obviously synthetic Tailscale node key."""
    return "nodekey:" + digit * 64


def node(ident: str, octet: int, **overrides) -> dict:
    entry = {
        "id": ident,
        "hostname": ident,
        "role": f"{ident} test node",
        "tailscale_ipv4": f"192.0.2.{octet}",
        "tailscale_public_key": nodekey(format(octet % 16, "x")),
        "managed": True,
        "monitoring": {"enabled": True},
    }
    entry.update(overrides)
    return entry


def registry(*nodes: dict) -> dict:
    return {"schema": 1, "nodes": list(nodes)}


def make_config(base: Path, **overrides):
    document = {
        "tailnet_domain": TAILNET,
        "hub_node": "hub",
        "bind": "127.0.0.1",
        "port": 8187,
        "state_dir": str(base / "state"),
        "node_user": "labmon",
        "registry": str(base / "nodes.json"),
    }
    document.update(overrides)
    return parse_config(document, base)
