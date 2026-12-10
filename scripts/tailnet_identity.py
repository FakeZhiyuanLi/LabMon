"""Who is calling, according to Tailscale, and what they may do.

The hub asks its own tailscaled (``tailscale whois``) about the caller's
tailnet address. Nothing the client sends is trusted for identity, so a
header cannot be forged to gain access. Results are cached briefly per
address.

Roles, from least to most: ``read`` (view), ``propose`` (also submit and
discard dashboard proposals), ``write`` (also edit projects, tasks and
notes, and change Settings: alerts on or off, alert rules and how often
they repeat, the poll interval, history retention (lowering it deletes
history after a confirmation), the extra health-check hosts
(``check_hosts``) and the quiet and archive thresholds). Give ``write`` only
to people you would trust to turn alerts off. No role applies, rolls back or
resets the dashboard layout: that needs a shell on the hub
(``labmon dashboard apply``).

Logins and ``"*"`` need Tailscale. ``"local"`` is any loopback caller: the
hub machine itself, an SSH tunnel to it, another account there, or a reverse
proxy on the hub and everyone behind it. Without Tailscale it is the only
identity that can match.
"""
from __future__ import annotations

from dataclasses import dataclass
import ipaddress
import json
import subprocess
import threading
import time

ROLES = ("read", "propose", "write")
LOCAL = "local"  # requests from the hub machine itself (loopback)
ANYONE = "*"
TAGGED = "tagged-devices"
WHOIS_TIMEOUT_SECONDS = 4
CACHE_SECONDS = 60
FAILURE_CACHE_SECONDS = 5


@dataclass(frozen=True)
class Identity:
    login: str  # Tailscale login (e.g. alice@example.com), "local", or "" when unknown
    name: str = ""
    node: str = ""

    @property
    def known(self):
        return bool(self.login) and self.login != TAGGED


UNKNOWN = Identity("")


def role_at_least(role, needed):
    return role in ROLES and ROLES.index(role) >= ROLES.index(needed)


@dataclass(frozen=True)
class AccessPolicy:
    """Maps identities to roles. ``users`` pairs logins (or "*", "local") with roles."""

    users: tuple = ()

    @property
    def enabled(self):
        return bool(self.users)

    def role_for(self, identity):
        table = dict(self.users)
        if identity.known and identity.login in table:
            return table[identity.login]
        if identity.known and identity.login != LOCAL and ANYONE in table:
            return table[ANYONE]
        return None


def parse_whois(document):
    """Reduce `tailscale whois --json` output to an Identity."""
    if not isinstance(document, dict):
        return UNKNOWN
    profile = document.get("UserProfile") if isinstance(document.get("UserProfile"), dict) else {}
    node = document.get("Node") if isinstance(document.get("Node"), dict) else {}
    login = profile.get("LoginName") if isinstance(profile.get("LoginName"), str) else ""
    if node.get("Tags"):
        login = TAGGED  # tagged devices act for no user
    name = profile.get("DisplayName") if isinstance(profile.get("DisplayName"), str) else ""
    host = node.get("ComputedName") or str(node.get("Name", "")).split(".")[0]
    return Identity(login=login[:254], name=name[:120], node=str(host)[:120])


class TailnetIdentifier:
    """Resolves a caller's address with the local tailscale CLI; thread-safe and cached."""

    def __init__(self, binary, runner=subprocess.run, clock=time.monotonic):
        self.binary, self.runner, self.clock = binary, runner, clock
        self.cache = {}
        self.lock = threading.Lock()

    def __call__(self, address):
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            return UNKNOWN
        if ip.is_loopback:
            return Identity(LOCAL, "This machine", "localhost")
        now = self.clock()
        with self.lock:
            hit = self.cache.get(str(ip))
            if hit and hit[0] > now:
                return hit[1]
        identity = self._lookup(str(ip))
        ttl = CACHE_SECONDS if identity.login else FAILURE_CACHE_SECONDS
        with self.lock:
            self.cache[str(ip)] = (now + ttl, identity)
        return identity

    def _lookup(self, ip):
        if not self.binary:
            return UNKNOWN
        try:
            result = self.runner([self.binary, "whois", "--json", ip], capture_output=True, text=True,
                                 timeout=WHOIS_TIMEOUT_SECONDS, check=False)
        except (OSError, subprocess.TimeoutExpired):
            return UNKNOWN
        if result.returncode != 0:
            return UNKNOWN
        try:
            return parse_whois(json.loads(result.stdout))
        except json.JSONDecodeError:
            return UNKNOWN
