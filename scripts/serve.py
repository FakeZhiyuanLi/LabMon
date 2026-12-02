#!/usr/bin/env python3
"""Serve the LabMon dashboard and API on one explicit interface.

By default the hub binds only to this machine's Tailscale IPv4 address
(``"bind": "tailscale"`` in the config), so the dashboard is reachable only
from the tailnet. Write requests must come from the dashboard's own origin.
"""
from __future__ import annotations

import argparse
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import ipaddress
import json
from pathlib import Path
import sqlite3
import sys
from urllib.parse import parse_qs, urlsplit

from labmon_config import ConfigError, load_config, resolve_bind
from node_registry import RegistryError
from tracker_backend import APIError, TrackerApp, load_node_config

ROOT = Path(__file__).resolve().parent.parent
JS_MODULES = ("app", "api", "format", "health", "ui", "editor", "dashboard", "widgets", "nodes", "services", "projects", "tasks", "activity")
FILES = {"/index.html", "/assets/app.css", *(f"/assets/js/{name}.js" for name in JS_MODULES)}
MAX_BODY = 65536
STORAGE_ERROR = {"error": {"code": "storage_unavailable", "message": "Tracker storage is temporarily unavailable"}, "message": "Tracker storage is temporarily unavailable"}


class OverviewHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(getattr(args[2], "asset_root", ROOT)), **kwargs)

    def _json_head(self, status, document):
        body = json.dumps(document, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8") + b"\n"
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        return BytesIO(body)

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
            self.send_header("Location", "/index.html")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None
        if route == "/healthz":
            return self._json_head(200, {"ok": True, "service": "labmon"})
        if route.startswith("/api/"):
            try:
                status, body = self.server.app.route("GET", route, parse_qs(parsed.query))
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
        super().end_headers()

    def _guard_host(self):
        """Reject DNS-rebinding: the Host must be the hub's own name or address."""
        host = self.headers.get("Host", "")
        if not host or any(char in host for char in "/\\@\r\n\t "):
            raise APIError(403, "origin_denied", "Use the dashboard's own origin to save changes")
        try:
            parsed_host = urlsplit("http://" + host)
            host_port = parsed_host.port or 80
        except ValueError:
            raise APIError(403, "origin_denied", "Invalid request origin")
        address = self.server.server_address[0]
        allowed_hosts = {address, *self.server.allowed_hostnames}
        if ipaddress.ip_address(address).is_loopback:
            allowed_hosts |= {"127.0.0.1", "localhost"}
        if parsed_host.hostname not in allowed_hosts or host_port != self.server.server_address[1]:
            raise APIError(403, "origin_denied", "Use the dashboard's own origin to save changes")
        return parsed_host, host_port

    def _guard_write(self):
        """Writes need an Origin that exactly matches the Host (CSRF defence)."""
        parsed_host, host_port = self._guard_host()
        try:
            origin = urlsplit(self.headers.get("Origin", ""))
            origin_port = origin.port or (443 if origin.scheme == "https" else 80)
        except ValueError:
            raise APIError(403, "origin_denied", "Invalid request origin")
        if origin.scheme not in {"http", "https"} or origin.username or origin.password or origin.path or origin.query or origin.fragment or origin.hostname != parsed_host.hostname or origin_port != host_port:
            raise APIError(403, "origin_denied", "Use the dashboard's own origin to save changes")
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

    def _write(self, method):
        try:
            self._guard_write()
            parsed = urlsplit(self.path)
            body = self._read_json() if method in {"POST", "PATCH"} else None
            status, document = self.server.app.route(method, parsed.path, parse_qs(parsed.query), body)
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


def make_server(bind, port, state_dir, asset_root=ROOT, fetcher=None, start_collector=True, node_config=(), hub_hostname=None, hub_node=None, poll_seconds=15):
    app = TrackerApp(state_dir, node_config=node_config, fetcher=fetcher, poll_seconds=poll_seconds, hub_node=hub_node)
    server = ThreadingHTTPServer((bind, port), OverviewHandler)
    server.app = app
    server.asset_root = Path(asset_root).resolve()
    server.allowed_hostnames = frozenset({hub_hostname} if hub_hostname else ())
    if start_collector:
        app.collector.start()
    return server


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
    server = make_server(bind, config.port, config.state_dir, node_config=node_config, hub_hostname=config.hub_hostname, hub_node=config.hub_node, poll_seconds=config.poll_seconds)
    with server:
        print(f"LabMon listening on http://{bind}:{config.port}/ ({len(node_config)} nodes)", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.app.collector.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
