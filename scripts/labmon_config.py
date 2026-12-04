"""Load the single LabMon hub configuration file.

Every owner-specific value (tailnet domain, hub node, bind address, port,
state directory, node user and registry path) lives in this one JSON file.
Nothing else in LabMon hardcodes a hostname, user or address.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from urllib.parse import urlsplit

try:
    from alerts import AlertConfig, AlertConfigError, parse_alerts
    from tailnet_identity import ANYONE, LOCAL, ROLES, AccessPolicy
except ImportError:  # pragma: no cover - imported as scripts.labmon_config
    from scripts.alerts import AlertConfig, AlertConfigError, parse_alerts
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
    "registry", "collector_port", "poll_seconds", "access", "check_hosts", "public_mcp",
    "history_days", "alerts", "ssh_key", "lifecycle", "collector_passwords",
}
MAX_CHECK_HOSTS = 50
LOGIN = re.compile(r"^[^\s@]{1,128}@[^\s@]{1,125}$")


class ConfigError(ValueError):
    """The configuration file is missing or invalid."""


@dataclass(frozen=True)
class PublicMcp:
    """The public endpoint for chat apps: its https address and local port."""
    base_url: str
    port: int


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
    check_hosts: tuple = ()
    public_mcp: Optional[PublicMcp] = None
    history_days: int = 90
    alerts: AlertConfig = AlertConfig()
    ssh_key: Path = Path("~/.config/labmon/ssh/labmon_ed25519").expanduser()
    # Each enrolled collector's password; private to the hub (see collector_auth.py).
    collector_passwords: Path = Path("~/.config/labmon/collector-passwords.json").expanduser()
    # Days without activity before something is called quiet, and before it is worth archiving.
    lifecycle: tuple = (("quiet_days", 30), ("sunset_days", 90))

    @property
    def lifecycle_rules(self) -> dict:
        return dict(self.lifecycle)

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


def _check_hosts(value) -> tuple:
    """Extra hosts that http-check widgets may probe, besides registered nodes."""
    if value is None:
        return ()
    if not isinstance(value, list) or len(value) > MAX_CHECK_HOSTS:
        raise ConfigError(f"check_hosts must be a list of at most {MAX_CHECK_HOSTS} host names or IP addresses")
    hosts = []
    for host in value:
        try:
            ipaddress.ip_address(host)
        except (TypeError, ValueError):
            if not isinstance(host, str) or not host or any(not DNS_LABEL.fullmatch(label) for label in host.split(".")):
                raise ConfigError(f"check_hosts: {host!r} is not a host name or IP address")
        hosts.append(host.lower())
    return tuple(sorted(set(hosts)))


def _public_mcp(value, dashboard_port) -> Optional[PublicMcp]:
    """{"base_url": "https://hub.example-tailnet.ts.net", "port": 8188}; absent means off."""
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != {"base_url", "port"}:
        raise ConfigError('public_mcp must be {"base_url": "https://...", "port": N}')
    url = value["base_url"]
    try:
        parsed = urlsplit(url) if isinstance(url, str) else None
    except ValueError:
        parsed = None
    if not parsed or parsed.scheme != "https" or not parsed.hostname or parsed.path.strip("/") or parsed.query or parsed.username:
        raise ConfigError("public_mcp.base_url must be the public https origin, e.g. https://hub.example-tailnet.ts.net")
    port = _port(value["port"], "public_mcp.port")
    if port == dashboard_port:
        raise ConfigError("public_mcp.port must differ from the dashboard port")
    return PublicMcp(url.rstrip("/"), port)


def _path(value, field: str, base: Path) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{field} must be a path")
    path = Path(value).expanduser()
    return path if path.is_absolute() else (base / path)


def _lifecycle(value) -> tuple:
    """{"quiet_days": 30, "sunset_days": 90}: when projects, services and containers count as quiet, then worth archiving."""
    rules = {"quiet_days": 30, "sunset_days": 90}
    if value is None:
        return tuple(rules.items())
    if not isinstance(value, dict) or set(value) - set(rules):
        raise ConfigError("lifecycle may contain quiet_days and sunset_days")
    for key, number in value.items():
        if type(number) is not int or not 1 <= number <= 3650:
            raise ConfigError(f"lifecycle.{key} must be an integer from 1 to 3650")
        rules[key] = number
    if rules["quiet_days"] >= rules["sunset_days"]:
        raise ConfigError("lifecycle.quiet_days must be less than lifecycle.sunset_days")
    return tuple(rules.items())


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
    days = document.get("history_days", 90)
    if type(days) is not int or not 1 <= days <= 400:
        raise ConfigError("history_days must be an integer from 1 to 400")
    try:
        alerts = parse_alerts(document.get("alerts"))
    except AlertConfigError as error:
        raise ConfigError(str(error)) from error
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
        check_hosts=_check_hosts(document.get("check_hosts")),
        public_mcp=_public_mcp(document.get("public_mcp"), document.get("port", 8187)),
        history_days=days,
        alerts=alerts,
        ssh_key=_path(document.get("ssh_key", "ssh/labmon_ed25519"), "ssh_key", base),
        collector_passwords=_path(document.get("collector_passwords", "collector-passwords.json"), "collector_passwords", base),
        lifecycle=_lifecycle(document.get("lifecycle")),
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


def draft_config(status: dict, user: str) -> dict:
    """A first config from ``tailscale status --json``: this machine as hub, its owner with write access."""
    me = status.get("Self") or {}
    dns = str(me.get("DNSName") or "").rstrip(".").lower()
    suffix = str(status.get("MagicDNSSuffix") or dns.partition(".")[2]).strip(".").lower()
    hub = dns.partition(".")[0]
    if not hub or not suffix or not NODE_ID.fullmatch(hub):
        raise ConfigError("could not read this machine's Tailscale name; is Tailscale up with MagicDNS on?")
    document = {"tailnet_domain": _domain(suffix), "hub_node": hub, "bind": BIND_TAILSCALE, "port": 8187,
                "state_dir": "~/.local/state/labmon", "node_user": user if POSIX_USER.fullmatch(user or "") else "labmon",
                "registry": "nodes.json", "collector_port": 61208, "poll_seconds": 15}
    owner = (status.get("User") or {}).get(str(me.get("UserID")), {}).get("LoginName")
    if owner and LOGIN.fullmatch(owner) and not me.get("Tags"):
        # Only the owner may change things; add more logins (or "*": "read") later.
        document["access"] = {"users": {owner: "write"}}
    parse_config(document, Path("/"))  # never write a config the hub would refuse
    return document


def init_config(path: Path, runner=subprocess.run) -> dict:
    """Write a first config for this machine, unless one exists."""
    if path.exists():
        raise ConfigError(f"{path} already exists; not overwriting it")
    binary = tailscale_binary()
    if not binary:
        raise ConfigError("the tailscale command was not found")
    try:
        result = runner([binary, "status", "--json"], capture_output=True, text=True, timeout=8, check=False)
        status = json.loads(result.stdout) if result.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError) as error:
        raise ConfigError(f"tailscale status failed: {error}") from error
    if not isinstance(status, dict):
        raise ConfigError("tailscale status failed; is Tailscale up?")
    document = draft_config(status, os.environ.get("USER", ""))
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(document, indent=2) + "\n")
    return document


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


if __name__ == "__main__":  # deploy/install-hub.sh: python3 labmon_config.py init PATH
    import sys
    if len(sys.argv) != 3 or sys.argv[1] != "init":
        print("usage: labmon_config.py init CONFIG_PATH", file=sys.stderr)
        raise SystemExit(2)
    try:
        written = init_config(Path(sys.argv[2]).expanduser())
    except ConfigError as error:
        print(f"labmon: {error}", file=sys.stderr)
        raise SystemExit(1)
    owner = next(iter(written.get("access", {}).get("users", {})), None)
    print(f"Wrote {sys.argv[2]}: hub {written['hub_node']}.{written['tailnet_domain']}, node user {written['node_user']}"
          + (f", write access for {owner} only" if owner else ", no access policy (tagged device)"))
