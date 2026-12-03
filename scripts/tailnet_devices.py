"""Every device on the tailnet, as the hub's own tailscaled sees it.

Reads ``tailscale status --json`` (no API key, no admin access) at most once
a minute and keeps only what the dashboard shows: name, OS, owner, online,
last seen, key expiry, tags and exit-node use. Addresses are kept so the
dashboard can tell which devices LabMon monitors. Nothing is ever changed.
"""
from __future__ import annotations

import json
import subprocess
import threading
import time

STATUS_TIMEOUT_SECONDS = 8
CACHE_SECONDS = 60
ZERO_TIME = "0001-01-01T00:00:00Z"
MAX_DEVICES = 1000


def _time(value):
    return value if isinstance(value, str) and value and value != ZERO_TIME else None


def parse_status(document, monitored_addresses=()):
    """Devices from a decoded ``tailscale status --json`` document."""
    if not isinstance(document, dict):
        return []
    users = document.get("User") if isinstance(document.get("User"), dict) else {}
    monitored = set(monitored_addresses)
    peers = [("self", document.get("Self"))] + list((document.get("Peer") or {}).items())
    devices = []
    for key, peer in peers[:MAX_DEVICES]:
        if not isinstance(peer, dict):
            continue
        owner = users.get(str(peer.get("UserID")), {}) if isinstance(users, dict) else {}
        addresses = [a for a in peer.get("TailscaleIPs") or [] if isinstance(a, str)]
        dns = str(peer.get("DNSName") or "").rstrip(".")
        devices.append({
            "name": str(peer.get("HostName") or dns.split(".")[0] or "unknown")[:100],
            "dnsName": dns[:255],
            "os": str(peer.get("OS") or "")[:40],
            "owner": str(owner.get("LoginName") or "")[:128] if not peer.get("Tags") else "",
            "tags": [str(tag)[:80] for tag in (peer.get("Tags") or [])][:20],
            "online": bool(peer.get("Online")) or key == "self",
            "self": key == "self",
            "lastSeen": _time(peer.get("LastSeen")),
            "keyExpiry": _time(peer.get("KeyExpiry")),
            "exitNode": bool(peer.get("ExitNode")),
            "offersExitNode": bool(peer.get("ExitNodeOption")),
            "addresses": addresses[:4],
            "monitored": bool(monitored & set(addresses)) or dns.split(".")[0] in monitored,
        })
    devices.sort(key=lambda d: (not d["self"], not d["online"], d["name"].lower()))
    return devices


class TailnetDevices:
    """Cached device list; ``devices()`` never blocks for more than the status timeout."""

    def __init__(self, binary, monitored=lambda: (), runner=subprocess.run, clock=time.monotonic):
        self.binary, self.monitored, self.runner, self.clock = binary, monitored, runner, clock
        self.lock = threading.Lock()
        self.cached, self.checked, self.error = [], None, None

    def devices(self):
        with self.lock:
            if self.checked is not None and self.clock() - self.checked < CACHE_SECONDS:
                return self.cached
            self.checked = self.clock()
            if not self.binary:
                self.error = "tailscale command not found"
                return self.cached
            try:
                result = self.runner([self.binary, "status", "--json"], capture_output=True, text=True, timeout=STATUS_TIMEOUT_SECONDS, check=False)
                if result.returncode != 0:
                    raise ValueError("tailscale status failed")
                self.cached, self.error = parse_status(json.loads(result.stdout), self.monitored()), None
            except (OSError, ValueError, subprocess.TimeoutExpired) as error:
                self.error = type(error).__name__  # keep the last good list
            return self.cached

    def view(self, refresh=True):
        """The device list; with refresh=False only the cache (page requests never wait on tailscale)."""
        devices = self.devices() if refresh else self.cached
        return {"devices": devices, "error": self.error,
                "counts": {"total": len(devices), "online": sum(d["online"] for d in devices),
                           "monitored": sum(d["monitored"] for d in devices)}}
