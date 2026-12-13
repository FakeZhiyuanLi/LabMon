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
    from tailnet_identity import ANYONE, LOCAL, ROLES, TAG_PREFIX, TAGGED, TOKEN_PREFIX, AccessPolicy
except ImportError:  # pragma: no cover - imported as scripts.labmon_config
    from scripts.alerts import AlertConfig, AlertConfigError, parse_alerts
    from scripts.tailnet_identity import ANYONE, LOCAL, ROLES, TAG_PREFIX, TAGGED, TOKEN_PREFIX, AccessPolicy

DEFAULT_CONFIG = Path("~/.config/labmon/config.json")
CONFIG_ENV = "LABMON_CONFIG"
BIND_TAILSCALE = "tailscale"
DNS_LABEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,62}$")
NODE_ID = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
POSIX_USER = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
# launchd's PATH is only /usr/bin:/bin:/usr/sbin:/sbin, so look in the usual CLI places too. The macOS app's own
# binary works as a CLI only when TERM or SHLVL is set (see tailscale_binary).
TAILSCALE_CANDIDATES = ("tailscale", "/usr/local/bin/tailscale", "/opt/homebrew/bin/tailscale",
                        "/Applications/Tailscale.app/Contents/MacOS/Tailscale")
KNOWN_KEYS = {
    "tailnet_domain", "hub_node", "bind", "port", "state_dir", "node_user",
    "registry", "collector_port", "poll_seconds", "access", "check_hosts", "public_mcp",
    "history_days", "alerts", "ssh_key", "lifecycle", "collector_passwords", "public_origins",
}
ACCESS_KEYS = {"users", "tokens", "tailscale_serve"}
MAX_PUBLIC_ORIGINS = 10
MAX_CHECK_HOSTS = 50
# Tailscale's own address ranges: a hub bound to one of them still knows its callers through tailscale whois.
TAILSCALE_NETWORKS = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))
WITHOUT_TAILSCALE_DOCS = "https://docs.labmon.betanine.dev/start/install/#without-tailscale"
# A login exactly as `tailscale whois` reports it: user@example.com on Tailscale and with Headscale's OIDC
# users, a bare name such as alice for Headscale's own users.
LOGIN = re.compile(r"^[^\s\"'<>\\]{1,254}$")
# A Tailscale ACL tag as whois reports it in Node.Tags.
TAG = re.compile(r"^tag:[A-Za-z][A-Za-z0-9-]{0,62}$")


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
    # Origins people open the dashboard at through a reverse proxy, tailscale serve or a tunnel (see _public_origins).
    public_origins: tuple = ()

    @property
    def lifecycle_rules(self) -> dict:
        return dict(self.lifecycle)

    @property
    def hub_hostname(self) -> str:
        """The name people open the dashboard by: its tailnet name, or without Tailscale its bind address."""
        if self.tailnet_domain:
            return f"{self.hub_node}.{self.tailnet_domain}"
        return "localhost" if ipaddress.ip_address(self.bind).is_loopback else self.bind

    @property
    def hub_ssh_target(self) -> str:
        """What to give ssh to reach the hub from another computer. A loopback hub without a tailnet name is known
        only as "localhost", which on the user's own computer is that computer, so name this machine instead."""
        if self.tailnet_domain or self.bind == BIND_TAILSCALE or not ipaddress.ip_address(self.bind).is_loopback:
            return self.hub_hostname
        import getpass
        import socket
        try:
            user = getpass.getuser()
        except Exception:  # no login name in the environment or the password database
            user = "you"
        return f"{user}@{socket.gethostname()}"

    def node_hostname(self, hostname: str) -> str:
        return f"{hostname}.{self.tailnet_domain}" if self.tailnet_domain else hostname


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
    if address.is_global:
        # LabMon has no login of its own: on a public address anyone on the internet could read and change it.
        raise ConfigError(f"bind must not be a public address ({value}); use \"tailscale\", 127.0.0.1 with an SSH "
                          "tunnel, or a private LAN address")
    return value


def _access(value, base: Path, bind: str) -> AccessPolicy:
    """{"users": {"<tailscale login>" | "*" | "local" | "tag:<name>": "read" | "propose" | "write"},
    "tokens": "access-tokens.json", "tailscale_serve": false}; only users is required."""
    if value is None:
        return AccessPolicy()
    if (not isinstance(value, dict) or "users" not in value or set(value) - ACCESS_KEYS
            or not isinstance(value["users"], dict) or not value["users"]):
        raise ConfigError('access must be {"users": {"<tailscale login>": "read" | "propose" | "write"}}, '
                          'optionally with "tokens" and "tailscale_serve"')
    pairs = []
    for login, role in value["users"].items():
        if login.startswith(TAG_PREFIX):
            if not TAG.fullmatch(login):
                raise ConfigError(f"access.users: {login!r} is not a Tailscale tag such as tag:server")
        elif login == TAGGED or login.startswith(TOKEN_PREFIX) or (login not in (ANYONE, LOCAL) and not LOGIN.fullmatch(login)):
            raise ConfigError(f'access.users: {login!r} is not a Tailscale login (user@example.com, or a Headscale '
                              'user name), a tag (tag:server), "*" or "local"; access tokens are made with labmon token add')
        if role not in ROLES:
            raise ConfigError(f"access.users[{login!r}] must be one of " + ", ".join(ROLES))
        pairs.append((login, role))
    serve = value.get("tailscale_serve", False)
    if type(serve) is not bool:
        raise ConfigError("access.tailscale_serve must be true or false")
    if serve and (bind == BIND_TAILSCALE or not ipaddress.ip_address(bind).is_loopback):
        # Only a loopback connection can have come through tailscale serve on this machine; anyone else could send the header.
        raise ConfigError('access.tailscale_serve needs "bind": "127.0.0.1", with tailscale serve forwarding to it')
    tokens = _path(value.get("tokens", "access-tokens.json"), "access.tokens", base)
    return AccessPolicy(tuple(sorted(pairs)), tokens_file=str(tokens), tailscale_serve=serve)


def _public_origins(value) -> tuple:
    """["https://hub.example-tailnet.ts.net", "https://example.com/labmon"]: where people open the dashboard through a
    reverse proxy, tailscale serve or a tunnel. The Host and Origin checks accept them; a path is a prefix for links."""
    if value is None:
        return ()
    if not isinstance(value, list) or len(value) > MAX_PUBLIC_ORIGINS:
        raise ConfigError(f"public_origins must be a list of at most {MAX_PUBLIC_ORIGINS} addresses such as https://labmon.example.com")
    origins = []
    for url in value:
        try:
            parsed = urlsplit(url) if isinstance(url, str) else None
            port = parsed.port if parsed else None
        except ValueError:
            parsed = None
        path = parsed.path.rstrip("/") if parsed else ""
        if (not parsed or parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password
                or parsed.query or parsed.fragment or (path and not re.fullmatch(r"(/[A-Za-z0-9._~-]+)+", path))):
            raise ConfigError(f"public_origins: {url!r} must be an address such as https://labmon.example.com, "
                              "optionally with a path prefix such as /labmon")
        host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
        origins.append(f"{parsed.scheme}://{host}{f':{port}' if port else ''}{path}")
    return tuple(dict.fromkeys(origins))


def identifies_callers(bind: str, tailscale_serve: bool = False) -> bool:
    """Whether a hub with this bind can tell who is calling. Only Tailscale can: on "tailscale" or a Tailscale address
    the hub asks tailscale whois, and behind tailscale serve (access.tailscale_serve) it reads the login serve passes
    on. On any other address only the hub machine itself (loopback) is known, as "local"."""
    if bind == BIND_TAILSCALE or tailscale_serve:
        return True
    try:
        address = ipaddress.ip_address(bind)
    except ValueError:
        return False
    return any(address in network for network in TAILSCALE_NETWORKS)


def access_problems(config: "LabMonConfig") -> list:
    """(problem, fix) pairs for an access policy that cannot work with this bind. The hub still starts and stays
    closed: nobody it cannot identify gets in. The hub prints these at startup and setup check lists them."""
    if config.access.tailscale_serve:
        problems = []
        if any(login == LOCAL for login, _ in config.access.users):
            problems.append(("access.users names \"local\", but access.tailscale_serve is on, so \"local\" never matches: "
                             "every loopback request must come through tailscale serve with a login (or carry an access token).",
                             "Remove \"local\", or use an access token (labmon token add) for agents and scripts on the hub."))
        if not config.public_origins:
            problems.append(("access.tailscale_serve is on but public_origins is empty, so the hub refuses the address "
                             "tailscale serve uses, and the links it gives agents point at a port only 127.0.0.1 can reach.",
                             "Add the serve address to public_origins, for example [\"https://"
                             + (config.hub_hostname if config.tailnet_domain else "hub.example-tailnet.ts.net")
                             + "\"] (no port for HTTPS on 443)."))
        others = [origin for origin in config.public_origins if not _is_tailscale_serve_origin(origin)]
        if others:
            problems.append(("access.tailscale_serve is on and public_origins also lists " + ", ".join(others)
                             + ". The hub trusts Tailscale-User-Login on every connection from 127.0.0.1, and a reverse "
                             "proxy such as nginx or Caddy passes a client's own copy of that header on unless told "
                             "not to, so anyone who can reach that proxy could claim any login, write included.",
                             "Make every proxy on the hub other than tailscale serve remove the Tailscale-User-Login, "
                             "Tailscale-User-Name and Tailscale-User-Profile-Pic headers (nginx: proxy_set_header "
                             "Tailscale-User-Login \"\"; Caddy: header_up -Tailscale-User-Login; the same for the other "
                             "two), or remove those addresses from public_origins."))
        return problems
    if (config.access.enabled and config.public_origins and identifies_callers(config.bind)
            and not (config.bind != BIND_TAILSCALE and ipaddress.ip_address(config.bind).is_loopback)):
        warning = [("public_origins is set and the hub listens on its Tailscale address. A proxy or tailscale serve on the "
                    "hub machine that forwards to that address makes every caller look like the hub machine itself, "
                    "so LabMon refuses to identify such requests and they are denied.",
                    "To use tailscale serve, set \"bind\": \"127.0.0.1\", \"access.tailscale_serve\": true and "
                    "\"tailscale serve --bg --https=443 http://127.0.0.1:PORT\". A proxy on another machine is not affected.")]
    else:
        warning = []
    if not config.access.enabled or identifies_callers(config.bind, config.access.tailscale_serve):
        return warning
    if not config.access.enabled or identifies_callers(config.bind, config.access.tailscale_serve):
        return []
    logins = [login for login, _ in config.access.users if login != LOCAL]
    has_local = any(login == LOCAL for login, _ in config.access.users)
    loopback = ipaddress.ip_address(config.bind).is_loopback
    problems = []
    if not loopback and not _has_tokens(config.access.tokens_file):  # with tokens it is an agents-only hub, on purpose
        problems.append((
            f"bind is {config.bind}, not Tailscale or 127.0.0.1, and there is an access policy, so nobody can open "
            "the dashboard: without Tailscale LabMon cannot tell who is calling, and \"local\" matches only "
            "connections to 127.0.0.1. Only agents and scripts with an access token (labmon token add) get in.",
            "Set \"bind\" to \"127.0.0.1\" and open the dashboard through an SSH tunnel (recommended), remove "
            "\"access\" so that anyone on that network can view and change LabMon, or keep it for agents only and "
            "make them access tokens. See \"Without Tailscale\": " + WITHOUT_TAILSCALE_DOCS))
    if logins:
        names = ", ".join(f'"{login}"' for login in logins)
        problems.append((
            f"access.users names {names}, but this hub is not on Tailscale, so it cannot tell who is calling and "
            "these entries never match" + ("." if has_local and loopback else "; nobody can open the dashboard."),
            "Without Tailscale only \"local\" applies (the hub machine itself and SSH tunnels to it, with \"bind\": "
            "\"127.0.0.1\"). Use {\"local\": \"write\"}, or set \"bind\" to \"tailscale\" to use logins. "
            "See \"Without Tailscale\": " + WITHOUT_TAILSCALE_DOCS))
    return problems


def _is_tailscale_serve_origin(origin) -> bool:
    """An https origin on a tailnet name (*.ts.net), which only tailscale serve can answer."""
    parts = urlsplit(origin)
    return parts.scheme == "https" and (parts.hostname or "").endswith(".ts.net")


def _has_tokens(path) -> bool:
    """Whether the access-token file holds at least one entry; a missing or broken file has none."""
    try:
        tokens = json.loads(Path(path).read_text(encoding="utf-8")).get("tokens") if path else None
    except (OSError, ValueError, AttributeError):
        return False
    return isinstance(tokens, dict) and bool(tokens)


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
    bind = _bind(document.get("bind", BIND_TAILSCALE))
    # Without Tailscale (bind is an address) the tailnet domain is optional: names are then plain host names.
    domain = document.get("tailnet_domain")
    return LabMonConfig(
        tailnet_domain="" if domain in (None, "") and bind != BIND_TAILSCALE else _domain(domain),
        hub_node=hub,
        bind=bind,
        port=_port(document.get("port", 8187), "port"),
        state_dir=_path(document.get("state_dir", "~/.local/state/labmon"), "state_dir", base),
        node_user=user,
        registry=_path(document.get("registry", "nodes.json"), "registry", base),
        collector_port=_port(document.get("collector_port", 61208), "collector_port"),
        poll_seconds=poll,
        access=_access(document.get("access"), base, bind),
        check_hosts=_check_hosts(document.get("check_hosts")),
        public_mcp=_public_mcp(document.get("public_mcp"), document.get("port", 8187)),
        history_days=days,
        alerts=alerts,
        ssh_key=_path(document.get("ssh_key", "ssh/labmon_ed25519"), "ssh_key", base),
        collector_passwords=_path(document.get("collector_passwords", "collector-passwords.json"), "collector_passwords", base),
        lifecycle=_lifecycle(document.get("lifecycle")),
        public_origins=_public_origins(document.get("public_origins")),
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


def draft_config(status: dict, user: str, owner: str | None = None) -> dict:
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
    if not owner and not me.get("Tags"):
        owner = (status.get("User") or {}).get(str(me.get("UserID")), {}).get("LoginName")
    if not owner or owner in (ANYONE, LOCAL, TAGGED) or not LOGIN.fullmatch(owner):
        # A tagged machine acts for no user, so its owner must be named; never start a hub anyone can change.
        raise OwnerUnknown("this machine is a tagged device (or its Tailscale login could not be read), so LabMon "
                           "cannot tell who owns it; name the owner's Tailscale login with --owner LOGIN")
    # Only the owner may change things; add more logins (or "*": "read") later.
    document["access"] = {"users": {owner: "write"}}
    parse_config(document, Path("/"))  # never write a config the hub would refuse
    return document


class OwnerUnknown(ConfigError):
    """The hub's owner could not be read from Tailscale; the installer must be told."""


def draft_local_config(user: str, hostname: str) -> dict:
    """A config for a hub without Tailscale: loopback only, reached through an SSH tunnel; the hub machine itself
    (which is where a tunnel arrives) may change things."""
    hub = re.sub(r"[^a-z0-9-]", "-", hostname.split(".")[0].lower()).strip("-")
    document = {"hub_node": hub if NODE_ID.fullmatch(hub or "") else "hub", "bind": "127.0.0.1", "port": 8187,
                "state_dir": "~/.local/state/labmon", "node_user": user if POSIX_USER.fullmatch(user or "") else "labmon",
                "registry": "nodes.json", "poll_seconds": 15, "access": {"users": {LOCAL: "write"}}}
    parse_config(document, Path("/"))
    return document


def init_config(path: Path, runner=subprocess.run, owner: str | None = None, tailscale: bool = True) -> dict:
    """Write a first config for this machine, unless one exists."""
    if path.exists():
        raise ConfigError(f"{path} already exists; not overwriting it")
    if not tailscale:
        import socket
        document = draft_local_config(os.environ.get("USER", ""), socket.gethostname())
    else:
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
        document = draft_config(status, os.environ.get("USER", ""), owner)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(document, indent=2) + "\n")
    return document


def tailscale_binary() -> str | None:
    for candidate in TAILSCALE_CANDIDATES:
        found = shutil.which(candidate) or (candidate if os.path.isfile(candidate) else None)
        if found:
            if ".app/Contents/MacOS/" in found:
                # Started by launchd (no TERM, no SHLVL), the app binary tries to open its GUI and fails.
                os.environ.setdefault("TERM", "dumb")
            return found
    return None


def tailscale_ipv4(runner=subprocess.run) -> str:
    """This machine's Tailscale IPv4 address; fails closed if it is unknown."""
    binary = tailscale_binary()
    if not binary:
        raise ConfigError('bind is "tailscale" but the tailscale command was not found; install Tailscale and log in, '
                          'or set "bind" to "127.0.0.1" to run the hub without it')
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


if __name__ == "__main__":  # deploy/install-hub.sh: python3 labmon_config.py init PATH [--owner LOGIN | --no-tailscale]
    import argparse
    import sys
    parser = argparse.ArgumentParser(prog="labmon_config.py")
    parser.add_argument("command", choices=["init", "where"])
    parser.add_argument("path")
    parser.add_argument("--owner", help="the Tailscale login allowed to change LabMon (needed on a tagged machine)")
    parser.add_argument("--no-tailscale", action="store_true", help="a hub on 127.0.0.1, reached through an SSH tunnel")
    args = parser.parse_args()
    if args.command == "where":  # how to open the dashboard this config describes
        try:
            config = load_config(args.path)
        except ConfigError as error:
            print(f"labmon: {error}", file=sys.stderr)
            raise SystemExit(1)
        if config.bind == BIND_TAILSCALE or not ipaddress.ip_address(config.bind).is_loopback:
            print(f"Open http://{config.hub_hostname}:{config.port}/")
        else:
            print(f"Open http://localhost:{config.port}/ on this machine, or from another computer through an SSH tunnel:\n"
                  f"  ssh -N -L {config.port}:127.0.0.1:{config.port} {os.environ.get('USER', 'you')}@<this machine>\n"
                  f"  then open http://localhost:{config.port}/ there (use the same port on both ends)")
        raise SystemExit(0)
    try:
        written = init_config(Path(args.path).expanduser(), owner=args.owner, tailscale=not args.no_tailscale)
    except OwnerUnknown as error:
        print(f"labmon: {error}", file=sys.stderr)
        raise SystemExit(3)
    except ConfigError as error:
        print(f"labmon: {error}", file=sys.stderr)
        raise SystemExit(1)
    owner = next(iter(written["access"]["users"]))
    if args.no_tailscale:
        print(f"Wrote {args.path}: hub on 127.0.0.1:{written['port']} (no Tailscale), changes allowed from this machine "
              "and through an SSH tunnel to it")
    else:
        print(f"Wrote {args.path}: hub {written['hub_node']}.{written['tailnet_domain']}, node user {written['node_user']}, "
              f"write access for {owner} only")
