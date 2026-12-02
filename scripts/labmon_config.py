"""Load the single LabMon hub configuration file.

Every owner-specific value (tailnet domain, hub node, bind address, port,
state directory, node user and registry path) lives in this one JSON file.
Nothing else in LabMon hardcodes a hostname, user or address.
"""
from __future__ import annotations

from dataclasses import dataclass
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

try:
    from tailnet_identity import ANYONE, LOCAL, ROLES, AccessPolicy
except ImportError:  # pragma: no cover - imported as scripts.labmon_config
    from scripts.tailnet_identity import ANYONE, LOCAL, ROLES, AccessPolicy

DEFAULT_CONFIG = Path("~/.config/labmon/config.json")
CONFIG_ENV = "LABMON_CONFIG"
BIND_TAILSCALE = "tailscale"
DNS_LABEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,62}$")
NODE_ID = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
POSIX_USER = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
TAILSCALE_CANDIDATES = ("tailscale", "/Applications/Tailscale.app/Contents/MacOS/Tailscale")
KNOWN_KEYS = {
    "tailnet_domain", "hub_node", "bind", "port", "state_dir", "node_user",
    "registry", "collector_port", "poll_seconds", "access",
}
LOGIN = re.compile(r"^[^\s@]{1,128}@[^\s@]{1,125}$")


class ConfigError(ValueError):
    """The configuration file is missing or invalid."""


@dataclass(frozen=True)
class LabMonConfig:
    tailnet_domain: str
    hub_node: str
    bind: str
    port: int
    state_dir: Path
    node_user: str
    registry: Path
    collector_port: int = 61208
    poll_seconds: int = 15
    access: AccessPolicy = AccessPolicy()

    @property
    def hub_hostname(self) -> str:
        return f"{self.hub_node}.{self.tailnet_domain}"

    def node_hostname(self, hostname: str) -> str:
        return f"{hostname}.{self.tailnet_domain}"


def config_path(explicit: str | os.PathLike | None = None) -> Path:
    return Path(explicit or os.environ.get(CONFIG_ENV) or DEFAULT_CONFIG).expanduser()


def _port(value, field: str) -> int:
    if type(value) is not int or not 1 <= value <= 65535:
        raise ConfigError(f"{field} must be a TCP port number")
    return value


def _domain(value) -> str:
    if not isinstance(value, str):
        raise ConfigError("tailnet_domain must be text such as example-tailnet.ts.net")
    domain = value.strip().strip(".").lower()
    if not domain or any(not DNS_LABEL.fullmatch(label) for label in domain.split(".")):
        raise ConfigError("tailnet_domain must be a DNS suffix such as example-tailnet.ts.net")
    return domain


def _bind(value) -> str:
    if value == BIND_TAILSCALE:
        return value
    try:
        address = ipaddress.ip_address(value)
    except (TypeError, ValueError) as error:
        raise ConfigError('bind must be "tailscale" or an IP address') from error
    if address.is_unspecified:
        # 0.0.0.0 / :: would expose the dashboard beyond the tailnet.
        raise ConfigError("bind must be one specific address, not a wildcard such as 0.0.0.0")
    return value


def _access(value) -> AccessPolicy:
    """{"users": {"<tailscale login>" | "*" | "local": "read" | "propose" | "write"}}"""
    if value is None:
        return AccessPolicy()
    if not isinstance(value, dict) or set(value) != {"users"} or not isinstance(value["users"], dict) or not value["users"]:
        raise ConfigError('access must be {"users": {"<tailscale login>": "read" | "propose" | "write"}}')
    pairs = []
    for login, role in value["users"].items():
        if login not in (ANYONE, LOCAL) and not LOGIN.fullmatch(login):
            raise ConfigError(f'access.users: {login!r} is not a Tailscale login (user@example.com), "*" or "local"')
        if role not in ROLES:
            raise ConfigError(f"access.users[{login!r}] must be one of " + ", ".join(ROLES))
        pairs.append((login, role))
    return AccessPolicy(tuple(sorted(pairs)))


def _path(value, field: str, base: Path) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{field} must be a path")
    path = Path(value).expanduser()
    return path if path.is_absolute() else (base / path)


def parse_config(document, base: Path) -> LabMonConfig:
    """Validate a decoded config document; relative paths resolve against ``base``."""
    if not isinstance(document, dict):
        raise ConfigError("config must be a JSON object")
    unknown = set(document) - KNOWN_KEYS
    if unknown:
        raise ConfigError("config has unknown keys: " + ", ".join(sorted(unknown)))
    hub = document.get("hub_node")
    if not isinstance(hub, str) or not NODE_ID.fullmatch(hub):
        raise ConfigError("hub_node must be a lowercase node name")
    user = document.get("node_user")
    if not isinstance(user, str) or not POSIX_USER.fullmatch(user):
        raise ConfigError("node_user must be a POSIX user name")
    poll = document.get("poll_seconds", 15)
    if type(poll) is not int or not 5 <= poll <= 3600:
        raise ConfigError("poll_seconds must be an integer from 5 to 3600")
    return LabMonConfig(
        tailnet_domain=_domain(document.get("tailnet_domain")),
        hub_node=hub,
        bind=_bind(document.get("bind", BIND_TAILSCALE)),
        port=_port(document.get("port", 8187), "port"),
        state_dir=_path(document.get("state_dir", "~/.local/state/labmon"), "state_dir", base),
        node_user=user,
        registry=_path(document.get("registry", "nodes.json"), "registry", base),
        collector_port=_port(document.get("collector_port", 61208), "collector_port"),
        poll_seconds=poll,
        access=_access(document.get("access")),
    )


def load_config(explicit: str | os.PathLike | None = None) -> LabMonConfig:
    path = config_path(explicit)
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise ConfigError(f"config not found: {path} (copy config/labmon.example.json there)") from error
    except (OSError, json.JSONDecodeError) as error:
        raise ConfigError(f"config is not readable JSON: {path}: {error}") from error
    return parse_config(document, path.resolve().parent)


def tailscale_binary() -> str | None:
    for candidate in TAILSCALE_CANDIDATES:
        found = shutil.which(candidate) or (candidate if os.path.isfile(candidate) else None)
        if found:
            return found
    return None


def tailscale_ipv4(runner=subprocess.run) -> str:
    """This machine's Tailscale IPv4 address; fails closed if it is unknown."""
    binary = tailscale_binary()
    if not binary:
        raise ConfigError('bind is "tailscale" but the tailscale command was not found')
    try:
        result = runner([binary, "ip", "-4"], capture_output=True, text=True, timeout=8, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ConfigError(f"tailscale ip -4 failed: {error}") from error
    address = (result.stdout or "").strip().splitlines()[:1]
    try:
        if result.returncode == 0 and address and ipaddress.ip_address(address[0]).version == 4:
            return address[0]
    except ValueError:
        pass
    raise ConfigError("could not read this machine's Tailscale IPv4 address; is Tailscale up?")


def resolve_bind(config: LabMonConfig, runner=subprocess.run) -> str:
    return tailscale_ipv4(runner) if config.bind == BIND_TAILSCALE else config.bind
