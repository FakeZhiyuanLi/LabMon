"""Public MCP endpoint for chat apps (ChatGPT, Claude.ai, Grok, ...), off by default.

Chat apps reach MCP servers from their own clouds, so this endpoint must be
public (for example through Tailscale Funnel). It is a separate listener on
127.0.0.1 that serves only OAuth and /mcp; the dashboard and its API are
never exposed. Access is capped at the ``propose`` role: chat apps can read
and propose, but never apply, roll back or edit projects and tasks.

OAuth 2.1, as MCP clients expect: dynamic client registration, the
authorization code flow with PKCE (S256), one-hour access tokens and rotating
refresh tokens. There are no passwords. The authorization page shows a code;
the request completes only when the owner runs ``labmon connect approve
<code>`` on the hub. Approval is not an MCP tool, so no agent can approve its
own access. Tokens and client secrets are stored as SHA-256 hashes.

Because anyone on the internet can reach it, the listener times out slow
clients, serves a bounded number of connections at once, and never
redirects a browser to an app's address until the owner has decided.
"""
from __future__ import annotations

import base64
import html
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

import mcp_server
from oauth_store import AUTH_METHODS, CHALLENGE, MAX_BODY, ROLE, SCOPE, OAuthError, OAuthStore, redirect_host

REQUEST_TIMEOUT_SECONDS = 10  # per socket read or write; a slow client is dropped
MAX_CONNECTIONS = 32
BUSY = b"HTTP/1.0 503 Service Unavailable\r\nContent-Length: 0\r\nRetry-After: 5\r\nConnection: close\r\n\r\n"

PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
{refresh}<title>LabMon access request</title><style>body{{font:16px system-ui,sans-serif;max-width:34rem;margin:3rem auto;padding:0 1rem;color:#222}}
code,.code{{font-family:ui-monospace,monospace}}.code{{font-size:2rem;letter-spacing:.1em;margin:1rem 0}}small{{color:#666}}</style></head>
<body><h1>{title}</h1>{body}</body></html>"""


class BoundedHTTPServer(ThreadingHTTPServer):
    """A threading server that turns away connections beyond a fixed number."""

    daemon_threads = True

    def __init__(self, address, handler, max_connections=MAX_CONNECTIONS):
        self._slots = threading.BoundedSemaphore(max_connections)
        super().__init__(address, handler)

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            try:
                request.settimeout(1)
                request.sendall(BUSY)
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


class PublicHandler(BaseHTTPRequestHandler):
    server_version = "LabMon"
    timeout = REQUEST_TIMEOUT_SECONDS

    def _send(self, status, body=b"", content_type="application/json", headers=()):
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status, document, headers=()):
        self._send(status, json.dumps(document).encode(), headers=headers)

    def _page(self, status, title, body, refresh=False):
        markup = PAGE.format(refresh='<meta http-equiv="refresh" content="3">' if refresh else "", title=html.escape(title), body=body)
        self._send(status, markup.encode(), "text/html; charset=utf-8")

    def _redirect(self, uri, params):
        joiner = "&" if urlsplit(uri).query else "?"
        self._send(302, headers=[("Location", uri + joiner + urlencode(params))])

    def _host_ok(self):
        host = (self.headers.get("Host") or "").split(":")[0].lower()
        return host in self.server.allowed_hosts

    def _body(self):
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            raise OAuthError("invalid_request", "Content-Length is required")
        if not 0 <= length <= MAX_BODY:
            raise OAuthError("invalid_request", "Request body is too large", 413)
        raw = self.rfile.read(length).decode("utf-8", "replace")
        if self.headers.get_content_type() == "application/json":
            try:
                return json.loads(raw)
            except json.JSONDecodeError:
                raise OAuthError("invalid_request", "Body must be JSON")
        return {key: values[0] for key, values in parse_qs(raw).items()}

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        if not self._host_ok():
            return self._json(403, {"error": "invalid_host"})
        url = urlsplit(self.path)
        query = {key: values[0] for key, values in parse_qs(url.query).items()}
        base = self.server.base_url
        if url.path.startswith("/.well-known/oauth-protected-resource"):
            return self._json(200, {"resource": base + "/mcp", "authorization_servers": [base], "scopes_supported": [SCOPE],
                                    "bearer_methods_supported": ["header"], "resource_name": "LabMon (read and propose)"})
        if url.path == "/.well-known/oauth-authorization-server":
            return self._json(200, {"issuer": base, "authorization_endpoint": base + "/authorize", "token_endpoint": base + "/token",
                                    "registration_endpoint": base + "/register", "response_types_supported": ["code"],
                                    "grant_types_supported": ["authorization_code", "refresh_token"], "scopes_supported": [SCOPE],
                                    "code_challenge_methods_supported": ["S256"], "token_endpoint_auth_methods_supported": list(AUTH_METHODS)})
        if url.path == "/authorize":
            return self._authorize(query)
        if url.path == "/authorize/wait":
            return self._wait(query.get("request", ""))
        if url.path == "/mcp":
            return self._json(405, {"error": "method_not_allowed"}, [("Allow", "POST")])
        return self._json(404, {"error": "not_found"})

    def do_POST(self):
        if not self._host_ok():
            return self._json(403, {"error": "invalid_host"})
        path = urlsplit(self.path).path
        try:
            if path == "/register":
                return self._json(201, self.server.oauth.register(self._body()))
            if path == "/token":
                return self._json(200, self._token(self._body()))
            if path == "/mcp":
                return self._mcp()
            return self._json(404, {"error": "not_found"})
        except OAuthError as error:
            headers = [("WWW-Authenticate", 'Basic realm="labmon"')] if error.status == 401 and path == "/token" else []
            return self._json(error.status, {"error": error.error, "error_description": error.description}, headers)

    def _authorize(self, query):
        oauth = self.server.oauth
        try:
            client = oauth.client(query.get("client_id", ""))
        except OAuthError:
            return self._page(400, "Unknown app", "<p>This app is not registered with LabMon.</p>")
        redirect_uri = query.get("redirect_uri") or (client["redirect_uris"][0] if len(client["redirect_uris"]) == 1 else "")
        if redirect_uri not in client["redirect_uris"]:
            return self._page(400, "Invalid redirect", "<p>The redirect address does not match the app's registration.</p>")
        state = query.get("state", "")
        problem = None
        if query.get("response_type") != "code":
            problem = ("unsupported_response_type", "Only the authorization code flow is supported")
        elif query.get("code_challenge_method") != "S256" or not CHALLENGE.fullmatch(query.get("code_challenge", "")):
            problem = ("invalid_request", "PKCE with S256 is required")
        elif query.get("resource") and query["resource"].rstrip("/") not in {self.server.base_url, self.server.base_url + "/mcp"}:
            problem = ("invalid_target", "Unknown resource")
        # Anyone can register an app with any https redirect, so errors are shown here instead of
        # sent there: this endpoint must not bounce a browser to an address the owner never approved.
        if problem:
            return self._page(400, "Invalid request", f"<p>{html.escape(problem[1])}. Start again from the app.</p>")
        try:
            started = oauth.start(client["client_id"], redirect_uri, state, query["code_challenge"])
        except OAuthError as error:
            return self._page(error.status, "Try again later", f"<p>{html.escape(error.description)}.</p>")
        self._redirect(self.server.base_url + "/authorize/wait", {"request": started["id"]})

    def _wait(self, request_id):
        oauth = self.server.oauth
        try:
            request = oauth.request(request_id)
        except OAuthError:
            return self._page(404, "Unknown request", "<p>Start again from the app.</p>")
        params = {"state": request["state"], "iss": self.server.base_url}
        if request["status"] == "approved":
            return self._redirect(request["redirect_uri"], {"code": oauth.issue_code(request_id), **params})
        if request["status"] == "denied":
            return self._redirect(request["redirect_uri"], {"error": "access_denied", **params})
        if request["status"] != "pending":
            return self._page(410, "Request expired", "<p>This request is no longer valid. Start again from the app.</p>")
        app = html.escape(request["client_name"])
        host = html.escape(redirect_host(request["redirect_uri"]))
        code = html.escape(request["user_code"])
        body = (f"<p>An app that calls itself <strong>{app}</strong> and returns to <strong>{host}</strong> wants to read "
                "your LabMon dashboard and propose layout changes. It cannot apply changes or edit projects and tasks.</p>"
                "<p><small>Anyone can choose an app's name, so check the address before you approve.</small></p>"
                f"<p>To allow it, run this on the LabMon hub:</p><p class=\"code\">labmon connect approve {code}</p>"
                f"<p><small>Or deny it with <code>labmon connect deny {code}</code>. This page continues by itself once you decide, "
                "and the request expires in 10 minutes.</small></p>")
        self._page(200, "Approve this connection on your hub", body, refresh=True)

    def _token(self, form):
        oauth = self.server.oauth
        client_id, secret = form.get("client_id", ""), form.get("client_secret")
        header = self.headers.get("Authorization", "")
        if header.startswith("Basic "):
            try:
                client_id, _, secret = base64.b64decode(header[6:]).decode().partition(":")
            except ValueError:
                raise OAuthError("invalid_client", "Malformed client credentials", 401)
        client = oauth.authenticate(client_id, secret)
        grant = form.get("grant_type")
        if grant == "authorization_code":
            return oauth.redeem(client, form.get("code"), form.get("redirect_uri"), form.get("code_verifier"))
        if grant == "refresh_token":
            return oauth.refresh(client, form.get("refresh_token"))
        raise OAuthError("unsupported_grant_type", "Use authorization_code or refresh_token")

    def _mcp(self):
        header = self.headers.get("Authorization", "")
        caller = self.server.oauth.bearer(header[7:]) if header.startswith("Bearer ") else None
        if caller is None:
            challenge = f'Bearer resource_metadata="{self.server.base_url}/.well-known/oauth-protected-resource", scope="{SCOPE}"'
            return self._json(401, {"error": "invalid_token"}, [("WWW-Authenticate", challenge)])
        try:
            message = self._body()
        except OAuthError as error:
            return self._json(error.status, {"error": error.error})
        status, reply = mcp_server.http_reply(message, config_path=self.server.config_path, author=f"{caller['name']} (public MCP)",
                                              role=ROLE, protocol=self.headers.get("MCP-Protocol-Version"))
        if reply is None:
            return self._send(status)
        self._json(status, reply)

    def log_message(self, fmt, *args):
        # Never log query strings: they carry OAuth state and codes.
        # A client that times out before its request line has no command or path yet.
        path = urlsplit(getattr(self, "path", "") or "").path
        print(f"public-mcp {getattr(self, 'command', None) or '-'} {path} {args[1] if len(args) > 1 else args[0] if args else ''}", flush=True)


def make_public_server(port, base_url, tracker_store, config_path, clock=time.time):
    server = BoundedHTTPServer(("127.0.0.1", port), PublicHandler)
    server.base_url = base_url.rstrip("/")
    server.allowed_hosts = frozenset({urlsplit(server.base_url).hostname, "127.0.0.1", "localhost"})
    server.oauth = OAuthStore(tracker_store, clock)
    server.config_path = str(config_path)
    return server
