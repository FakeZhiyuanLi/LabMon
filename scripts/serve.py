#!/usr/bin/env python3
"""Serve the LabMon dashboard and API on one explicit interface.

By default the hub binds only to this machine's Tailscale IPv4 address
(``"bind": "tailscale"`` in the config), so the dashboard is reachable only
from the tailnet. Write requests must come from the dashboard's own origin.
With an access policy in the config, each caller is identified and needs a
role: read to view, write to change, and POST /mcp serves LabMon's MCP tools
to the roles that allow them. A caller is identified by an access token
(``Authorization: Bearer``) if it sends one, else (only with
``access.tailscale_serve``, only on loopback) by the login ``tailscale serve``
passes on, else with ``tailscale whois``.
"""
from __future__ import annotations

import argparse
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import gzip
from io import BytesIO
import ipaddress
import json
from pathlib import Path
import signal
import sqlite3
import sys
import threading
from urllib.parse import parse_qs, urlsplit

from access_tokens import PREFIX as TOKEN_PREFIX, AccessTokens
from collector_auth import CollectorPasswords
from labmon_config import (BIND_TAILSCALE, WITHOUT_TAILSCALE_DOCS, ConfigError, access_problems, config_path, identifies_callers,
                           load_config, resolve_bind, tailscale_binary)
import mcp_server
from node_registry import RegistryError
from public_mcp import make_public_server
from tailnet_devices import TailnetDevices
from tailnet_identity import LOCAL, TAGGED, UNKNOWN, AccessPolicy, Identity, TailnetIdentifier, role_at_least
from hub_settings import SettingsError, SettingsService
from tracker_backend import APIError, RegistryWatcher, TrackerApp, load_node_config

ROOT = Path(__file__).resolve().parent.parent
JS_MODULES = ("app", "api", "format", "health", "ui", "editor", "dashboard", "widgets", "nodes", "services", "projects", "tasks", "activity", "tailnet", "catalog", "prefs", "layout", "shortcuts", "icons", "jump", "settings", "detail", "processes", "breakdown", "metric", "agents", "nodefilter")
FILES = {"/index.html", "/assets/app.css", *(f"/assets/js/{name}.js" for name in JS_MODULES)}
MAX_BODY = 262144  # a full dashboard spec from the layout editor can be larger than a project
GZIP_MIN_BYTES = 1024  # smaller replies are not worth compressing
SERVE_LOGIN_HEADER = "Tailscale-User-Login"  # set by tailscale serve, which drops any copy the client sent
SERVE_NAME_HEADER = "Tailscale-User-Name"
FUNNEL_HEADER = "Tailscale-Funnel-Request"  # set by tailscale serve on Funnel (public internet) traffic
PROXIED_ON_HUB = ("This request came through a proxy or tailscale serve on the hub machine that forwards to the hub's "
                  "Tailscale address, so tailscale whois would name the hub's own owner for every caller. LabMon does "
                  "not identify such requests. Bind the hub to 127.0.0.1 and set access.tailscale_serve (see \"Behind a "
                  "reverse proxy\" in the docs), or use an access token.")
HOST_DENIED = ("This address is not the hub's own name or address. If you open LabMon through a reverse proxy, "
               "tailscale serve or a tunnel, add that address to public_origins in the hub config.")
STORAGE_ERROR = {"error": {"code": "storage_unavailable", "message": "Tracker storage is temporarily unavailable"}, "message": "Tracker storage is temporarily unavailable"}


class OverviewHandler(SimpleHTTPRequestHandler):
    timeout = 30  # seconds per socket read or write; a stalled client cannot hold a thread for ever

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(getattr(args[2], "asset_root", ROOT)), **kwargs)

    def _json_head(self, status, document, headers=()):
        body = json.dumps(document, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8") + b"\n"
        compressed = len(body) >= GZIP_MIN_BYTES and self._accepts_gzip()
        if compressed:
            body = gzip.compress(body, compresslevel=5, mtime=0)
        self.send_response(status)
        if status == 401 and isinstance(document, dict) and (document.get("error") or {}).get("code") == "invalid_token":
            headers = [*headers, ("WWW-Authenticate", 'Bearer error="invalid_token"')]  # not an OAuth challenge
        for name, value in headers:
            self.send_header(name, value)
        if compressed:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        return BytesIO(body)

    def _accepts_gzip(self):
        for part in (self.headers.get("Accept-Encoding") or "").split(","):
            name, _, params = part.strip().partition(";")
            if name.strip().lower() == "gzip":
                return params.replace(" ", "").lower() not in {"q=0", "q=0.0", "q=0.00", "q=0.000"}
        return False

    def send_head(self):
        self._static_response = False
        try:
            self._guard_host()
        except APIError as error:
            return self._json_head(error.status, error.payload())
        parsed = urlsplit(self.path)
        route = parsed.path
        if route == "/":
            self.send_response(302)
            self.send_header("Location", "index.html")  # relative, so a path prefix in front of the hub keeps working
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None
        if route == "/healthz":
            return self._json_head(200, {"ok": True, "service": "labmon"})
        if route == "/mcp":
            return self._json_head(405, {"error": {"code": "method_not_allowed", "message": "POST JSON-RPC messages to /mcp"}}, [("Allow", "POST")])
        denied = self._require("read")
        if denied:
            return self._json_head(denied.status, denied.payload())
        if route.startswith("/api/"):
            try:
                if route == "/api/settings":  # what it shows depends on the caller's role
                    # On a hub without a policy only the hub machine may change settings (see _write); say so up front.
                    note = None if self.server.access.enabled or self._from_hub_machine() else open_hub_settings_note(self.server.server_address)
                    return self._json_head(200, self.server.app.settings_call("view", role=self._role(), edit_note=note))
                status, body = self.server.app.route("GET", route, parse_qs(parsed.query))
                if route == "/api/overview":
                    body = {**body, "viewer": self._viewer()}
                return self._json_head(status, body)
            except APIError as error:
                return self._json_head(error.status, error.payload())
            except sqlite3.Error:
                return self._json_head(503, STORAGE_ERROR)
        path = Path(self.directory) / route.lstrip("/")
        if route not in FILES or path.resolve() != path or not path.is_file():
            self.send_error(404)
            return None
        self._static_response = True
        return super().send_head()

    def end_headers(self):
        if getattr(self, "_static_response", False):
            # Revalidate on every load so a new release is picked up at once.
            self.send_header("Cache-Control", "no-cache")
            self._static_response = False
        # No other site may frame the dashboard (clickjacking) or learn its URLs from a Referer.
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
        self.send_header("Referrer-Policy", "same-origin")
        super().end_headers()

    def _guard_host(self):
        """Reject DNS-rebinding: the Host must be the hub's own name or address."""
        host = self.headers.get("Host", "")
        if not host or any(char in host for char in "/\\@\r\n\t "):
            raise APIError(403, "origin_denied", HOST_DENIED)
        try:
            parsed_host = urlsplit("http://" + host)
            explicit_port = parsed_host.port
        except ValueError:
            raise APIError(403, "origin_denied", "Invalid request origin")
        host_port = explicit_port or 80
        address = self.server.server_address[0]
        allowed_hosts = {address, *self.server.allowed_hostnames}
        if ipaddress.ip_address(address).is_loopback:
            allowed_hosts |= {"127.0.0.1", "localhost"}
        if parsed_host.hostname in allowed_hosts and host_port == self.server.server_address[1]:
            return parsed_host, host_port
        for scheme, hostname, port in self.server.public_origins:  # a proxy, tailscale serve or a tunnel in front
            if parsed_host.hostname == hostname and (explicit_port or (443 if scheme == "https" else 80)) == port:
                self._public_host = True
                return parsed_host, port
        raise APIError(403, "origin_denied", HOST_DENIED)

    # ---- identity and roles --------------------------------------------------

    def parse_request(self):
        self._auth = None  # who is calling is worked out again for every request
        self._public_host = False  # set by _guard_host when the Host is one of public_origins
        self._auth_note = None  # why a caller was not identified, for the refusal
        return super().parse_request()

    def _authenticate(self):
        """(identity, role, refusal) for this request, worked out once. An access token comes first; then, only with
        access.tailscale_serve and only on loopback, the login tailscale serve passes on; then tailscale whois."""
        if getattr(self, "_auth", None) is not None:
            return self._auth
        access = self.server.access
        if not access.enabled:
            self._auth = (UNKNOWN, "write", None)
        elif self._bearer() is not None:
            found = self.server.tokens.check(self._bearer()) if self.server.tokens else None
            if found:
                self._auth = (Identity("token:" + found[0], found[0], "access token"), found[1], None)
            else:  # never fall back to another identity: a wrong token is refused outright
                message = "The access token is not valid. Make one on the hub with: labmon token add NAME --role read|propose|write"
                if self.server.tokens and self.server.tokens.error:
                    message += ". The hub's token file has an error, so no token works until it is fixed; see Settings > Health."
                self._auth = (UNKNOWN, None, APIError(401, "invalid_token", message))
        elif access.tailscale_serve and self._from_hub_machine():
            login = self.headers.get(SERVE_LOGIN_HEADER, "").strip()
            if login and len(login) <= 254 and login.isprintable() and login not in (LOCAL, TAGGED, "*") and ":" not in login:
                identity = Identity(login, self.headers.get(SERVE_NAME_HEADER, "")[:120], "tailscale serve")
                self._auth = (identity, access.role_for(identity), None)
            else:
                # Tagged devices and Funnel traffic come through serve without a login: they are not "local".
                self._auth = (UNKNOWN, None, None)
        elif self._proxied_on_hub():
            # Fail closed: whois of the hub's own address names the hub's owner, whoever is behind the proxy.
            self._auth_note = PROXIED_ON_HUB
            self._auth = (UNKNOWN, None, None)
        else:
            identity = self.server.identify(self.client_address[0])
            self._auth = (identity, access.role_for(identity), None)
        return self._auth

    def _proxied_on_hub(self):
        """Whether this request came through tailscale serve or a proxy that LabMon does not read identities from:
        Funnel or serve headers while access.tailscale_serve is off, or a connection from the hub's own non-loopback
        address for one of public_origins (a proxy on the hub that forwards to its Tailscale address)."""
        if not self.server.access.tailscale_serve and (self.headers.get(FUNNEL_HEADER) is not None
                                                       or self.headers.get(SERVE_LOGIN_HEADER) is not None):
            return True
        return self._public_host and self._from_own_address()

    def _from_own_address(self):
        address = self.client_address[0]
        return address == self.server.server_address[0] and not ipaddress.ip_address(address).is_loopback

    def _bearer(self):
        """The LabMon access token in an ``Authorization: Bearer lmt_...`` header, or None. Other schemes (such as a
        proxy's Basic login) and other bearer values (a proxy's own OAuth or OIDC token) are not LabMon's and are
        ignored, so the caller is identified as before."""
        scheme, _, token = (self.headers.get("Authorization") or "").strip().partition(" ")
        token = token.strip()
        return token if scheme.lower() == "bearer" and token.startswith(TOKEN_PREFIX) else None

    def _caller(self):
        """Who is calling (see _authenticate); UNKNOWN on a hub without an access policy."""
        return self._authenticate()[0]

    def _from_hub_machine(self):
        return ipaddress.ip_address(self.client_address[0]).is_loopback

    def _role(self):
        return self._authenticate()[1]

    def _require(self, needed):
        """None when allowed; otherwise the APIError to send."""
        if not self.server.access.enabled:
            return None
        identity, role, refusal = self._authenticate()
        if refusal:
            return refusal
        if role and role_at_least(role, needed):
            return None
        who = identity.label or "This device"
        verb = "view" if needed == "read" else "change"
        message = f"{who} may not {verb} this LabMon" + (f" (role: {role})." if role else ".")
        if not role and identity.login == TAGGED:
            example = identity.tags[0] if identity.tags else "tag:server"
            message += (" Tagged devices act for no user, so \"*\" does not cover them. To let this one in, give its tag a "
                        f"role in access.users, for example \"{example}\": \"read\", or use an access token (labmon token add).")
        elif not role and getattr(self, "_auth_note", None):
            message += " " + self._auth_note
        elif not role and self.server.access.tailscale_serve and self._from_hub_machine():
            message += (" access.tailscale_serve is on, so a request to 127.0.0.1 needs the login that tailscale serve "
                        "adds (tagged devices and Funnel get none) or an access token; \"local\" does not apply.")
        elif not role and not self.server.identifies_callers:
            # Off Tailscale nobody but the hub machine can be identified, so "*" and logins in the policy never match.
            message += (" This hub is not on Tailscale, so it cannot tell who is calling: of the access policy only "
                        "\"local\" applies, and only when the hub is bound to 127.0.0.1 (open it on the hub machine or "
                        f"through an SSH tunnel). See \"Without Tailscale\": {WITHOUT_TAILSCALE_DOCS}")
        return APIError(403, "forbidden", message)

    def _viewer(self):
        if not self.server.access.enabled:
            # Settings and alert mutes change only from the hub machine on an open hub: say so, so the page can
            # leave out buttons that would be refused.
            note = None if self._from_hub_machine() else open_hub_settings_note(self.server.server_address)
            return {"identified": False, "login": None, "role": "write", "scope": self.server.open_scope, "settingsNote": note}
        identity = self._caller()
        return {"identified": True, "login": identity.login or None, "name": identity.name, "node": identity.node, "role": self._role(),
                "tags": list(identity.tags)}

    # ---- writes --------------------------------------------------------------

    def _check_origin(self, parsed_host, host_port, required=True):
        """The Origin must be the Host itself or one of public_origins (a proxy may send its own Host upstream)."""
        if "Origin" not in self.headers and not required:
            return
        try:
            origin = urlsplit(self.headers.get("Origin", ""))
            origin_port = origin.port or (443 if origin.scheme == "https" else 80)
        except ValueError:
            raise APIError(403, "origin_denied", "Invalid request origin")
        if origin.scheme not in {"http", "https"} or origin.username or origin.password or origin.path or origin.query or origin.fragment:
            raise APIError(403, "origin_denied", "Use the dashboard's own origin to save changes")
        if (origin.scheme, origin.hostname, origin_port) in self.server.public_origins:
            return
        if origin.hostname != parsed_host.hostname or origin_port != host_port:
            raise APIError(403, "origin_denied", "Use the dashboard's own origin to save changes")

    def _guard_write(self):
        """Writes need an Origin that exactly matches the Host (CSRF defence). A request with an access token may omit
        it: browsers never add an Authorization header across sites, so such a request is not a forged one."""
        parsed_host, host_port = self._guard_host()
        self._check_origin(parsed_host, host_port, required=not (self.server.access.enabled and self._bearer() is not None))
        if self.headers.get("Sec-Fetch-Site") not in {None, "same-origin", "none"}:
            raise APIError(403, "origin_denied", "Cross-site changes are not allowed")

    def _read_json(self):
        if self.headers.get("Transfer-Encoding"):
            raise APIError(400, "invalid_body", "Chunked request bodies are not supported")
        if self.headers.get_content_type() != "application/json":
            raise APIError(415, "unsupported_media_type", "Send application/json")
        try:
            length = int(self.headers.get("Content-Length", ""))
        except (ValueError, TypeError):
            raise APIError(400, "invalid_body", "A valid Content-Length is required")
        if length < 0 or length > MAX_BODY:
            raise APIError(413, "body_too_large", "Request body is too large")
        try:
            self.connection.settimeout(5)
            raw = self.rfile.read(length)
            if len(raw) != length:
                raise ValueError()

            def reject_constant(value):
                raise ValueError("Non-finite JSON number")
            result = json.loads(raw, parse_constant=reject_constant)
        except (ValueError, UnicodeError, OSError):
            raise APIError(400, "invalid_json", "Request body must be valid JSON")
        if not isinstance(result, dict):
            raise APIError(400, "invalid_json", "Expected a JSON object")
        return result

    def _mcp(self, method):
        """Streamable HTTP for MCP: one JSON-RPC message per POST, JSON replies."""
        try:
            parsed_host, host_port = self._guard_host()
            self._check_origin(parsed_host, host_port, required=False)  # non-browser clients send none
            if method != "POST":
                raise APIError(405, "method_not_allowed", "POST JSON-RPC messages to /mcp")
            if not self.server.access.enabled or not self.server.config_path:
                raise APIError(403, "mcp_off", "Remote MCP is off. Add an access policy (access.users) to the hub config.")
            denied = self._require("read")
            if denied:
                raise denied
            status, reply = mcp_server.http_reply(self._read_json(), config_path=self.server.config_path,
                                                  author=self._caller().author, role=self._role(),
                                                  protocol=self.headers.get("MCP-Protocol-Version"))
        except APIError as error:
            status, reply = error.status, error.payload()
        except sqlite3.Error:
            status, reply = 503, STORAGE_ERROR
        if reply is None:
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        file = self._json_head(status, reply)
        self.copyfile(file, self.wfile)
        file.close()

    def _write(self, method):
        if urlsplit(self.path).path == "/mcp":
            return self._mcp(method)
        try:
            self._guard_write()
            # Proposing a layout changes nothing live, so the propose role is enough; the owner applies it on the hub.
            denied = self._require("propose" if urlsplit(self.path).path == "/api/dashboard/proposals" else "write")
            if denied:
                raise denied
            parsed = urlsplit(self.path)
            if not self.server.access.enabled and parsed.path.startswith(("/api/settings", "/api/alerts/")) and not self._from_hub_machine():
                # Without a policy nobody is identified, so alerts, mutes, polling and history stay the hub owner's to change.
                raise APIError(403, "forbidden", open_hub_settings_note(self.server.server_address))
            body = self._read_json() if method in {"POST", "PATCH"} else None
            author = self._caller().author if self.server.access.enabled else None
            status, document = self.server.app.route(method, parsed.path, parse_qs(parsed.query), body, author=author)
        except APIError as error:
            status, document = error.status, error.payload()
        except sqlite3.Error:
            status, document = 503, STORAGE_ERROR
        file = self._json_head(status, document)
        self.copyfile(file, self.wfile)
        file.close()

    def do_POST(self):
        self._write("POST")

    def do_PATCH(self):
        self._write("PATCH")

    def do_DELETE(self):
        self._write("DELETE")

    def log_request(self, code="-", size="-"):
        self.log_message("%s %s %s", self.command, code, size)


def open_hub_settings_note(server_address):
    """Why Settings and alert mutes cannot be changed from here on a hub without an access policy, and how to change them."""
    host, port = server_address[0], server_address[1]
    if ipaddress.ip_address(host).is_loopback:
        return (f"This hub has no access policy, so its settings and alert mutes can be changed only from the hub machine: a "
                f"browser on it at http://127.0.0.1:{port}/ or through an SSH tunnel to it. You can also edit config.json on the hub.")
    return ("This hub has no access policy, so its settings and alert mutes cannot be changed in the browser. Edit config.json "
            "on the hub and restart it (mute with labmon alerts mute there), or add an access policy (\"access\") to the config.")


def make_server(bind, port, state_dir, asset_root=ROOT, fetcher=None, start_collector=True, node_config=(), hub_hostname=None,
                hub_node=None, poll_seconds=15, access=AccessPolicy(), identify=None, config_path=None, watcher=None,
                tailnet_domain="", check_hosts=(), prober=None, history_days=90, alerts=None, tailnet=None, notifier=None,
                ssh_reader=None, ssh_key=None, lifecycle=None, collector_passwords=None, public_origins=()):
    app = TrackerApp(state_dir, node_config=node_config, fetcher=fetcher, poll_seconds=poll_seconds, hub_node=hub_node, watcher=watcher,
                     tailnet_domain=tailnet_domain, extra_check_hosts=check_hosts, prober=prober, history_days=history_days,
                     alerts=alerts, tailnet=tailnet, notifier=notifier, ssh_reader=ssh_reader, ssh_key=ssh_key, lifecycle=lifecycle,
                     collector_passwords=collector_passwords)
    server = ThreadingHTTPServer((bind, port), OverviewHandler)
    server.app = app
    server.asset_root = Path(asset_root).resolve()
    server.allowed_hostnames = frozenset({hub_hostname} if hub_hostname else ())
    server.open_scope = "tailnet"  # who an open hub (no access policy) is open to; main() sets "network" off Tailscale
    server.identifies_callers = True  # main() sets False off Tailscale, where only loopback callers are known
    server.access = access
    server.tokens = AccessTokens(access.tokens_file) if access.enabled and access.tokens_file else None
    # (scheme, host, port) of each public origin; a path prefix matters only for links.
    server.public_origins = frozenset((p.scheme, p.hostname, p.port or (443 if p.scheme == "https" else 80))
                                      for p in map(urlsplit, public_origins))
    server.identify = identify or (TailnetIdentifier(tailscale_binary()) if access.enabled else (lambda address: UNKNOWN))
    server.config_path = str(config_path) if config_path else None
    if config_path:
        try:
            app.settings = SettingsService(app, config_path)
        except SettingsError as error:  # the hub still runs; the Settings page says why it is unavailable
            print(f"labmon: settings page off: {error.message}", file=sys.stderr, flush=True)
    if start_collector:
        app.collector.start()
    return server


def stop_on_sigterm(server):
    """systemd and launchd stop the hub with SIGTERM: stop serving, so main() writes what the hub keeps in memory
    before it exits. Return the previous handler (None when not on the main thread, where signals cannot be set)."""
    if threading.current_thread() is not threading.main_thread():
        return None
    # shutdown() waits for serve_forever() to return, so it must not run in the signal handler on the main thread.
    return signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown, daemon=True).start())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", help="LabMon config file (default: $LABMON_CONFIG or ~/.config/labmon/config.json)")
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
        bind = resolve_bind(config)
        node_config = load_node_config(config.registry, config.tailnet_domain, config.collector_port)
    except (ConfigError, RegistryError) as error:
        print(f"labmon: {error}", file=sys.stderr)
        return 2
    holder = {}

    def monitored():
        app = holder.get("app")
        return {urlsplit(node.get("collector_url") or node["url"]).hostname for node in app.node_config} | \
            {urlsplit(node["url"]).hostname.split(".")[0] for node in app.node_config} if app else set()
    binary = tailscale_binary()
    server = make_server(bind, config.port, config.state_dir, node_config=node_config, hub_hostname=config.hub_hostname,
                         hub_node=config.hub_node, poll_seconds=config.poll_seconds, access=config.access,
                         config_path=config_path(args.config),
                         watcher=RegistryWatcher(config.registry, config.tailnet_domain, config.collector_port),
                         tailnet_domain=config.tailnet_domain, check_hosts=config.check_hosts, history_days=config.history_days,
                         alerts=config.alerts, tailnet=TailnetDevices(binary, monitored) if binary else None, ssh_key=config.ssh_key,
                         lifecycle=config.lifecycle_rules, collector_passwords=CollectorPasswords(config.collector_passwords),
                         public_origins=config.public_origins)
    holder["app"] = server.app
    server.open_scope = "tailnet" if config.bind == BIND_TAILSCALE else "network"
    server.identifies_callers = identifies_callers(config.bind, config.access.tailscale_serve)
    for problem, fix in access_problems(config):
        print(f"labmon: warning: {problem} {fix}", file=sys.stderr, flush=True)
    if not config.access.enabled:
        where = "on your tailnet" if config.bind == BIND_TAILSCALE else f"at {bind}"
        print(f"labmon: warning: no access policy, so anyone who can reach port {config.port} {where} can change projects "
              "and tasks. Add \"access\" to the config (see the README's security model).", file=sys.stderr, flush=True)
    targets = len(config.alerts.targets)
    print(f"Alerts {'on' if config.alerts.enabled else 'off'} ({targets} notification target{'s' if targets != 1 else ''})", flush=True)
    public = None
    if config.public_mcp:
        public = make_public_server(config.public_mcp.port, config.public_mcp.base_url, server.app.store, config_path(args.config))
        threading.Thread(target=public.serve_forever, daemon=True, name="public-mcp").start()
        print(f"Public MCP for chat apps on 127.0.0.1:{config.public_mcp.port} as {config.public_mcp.base_url}/mcp "
              "(read and propose only; expose it with tailscale funnel)", flush=True)
    with server:
        previous = stop_on_sigterm(server)
        tokens = server.tokens.count() if server.tokens else 0
        access = (f"access policy for {len(config.access.users)} entries" + (f" and {tokens} access tokens" if tokens else "")
                  + ", MCP at /mcp") if config.access.enabled else "no access policy, remote MCP off"
        nodes = f"{len(node_config)} node{'' if len(node_config) == 1 else 's'}"
        print(f"LabMon listening on http://{bind}:{config.port}/ ({nodes}; {access})", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.app.collector.stop()
            if public:
                public.shutdown()
            if previous is not None:
                signal.signal(signal.SIGTERM, previous)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
