"""OAuth 2.1 state for the public MCP endpoint: clients, approvals and tokens.

Kept apart from the HTTP handler so that `labmon connect` (approve, deny,
revoke) can use it without importing the MCP server.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import time
from urllib.parse import urlsplit

ROLE = "propose"
SCOPE = "labmon"
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
REQUEST_SECONDS = 600
CODE_SECONDS = 60
ACCESS_SECONDS = 3600
REFRESH_SECONDS = 30 * 86400
MAX_CLIENTS = 50
MAX_PENDING = 10
MAX_PENDING_PER_CLIENT = 2
UNUSED_CLIENT_SECONDS = 3600  # an app never approved within this time is forgotten
REGISTER_WINDOW_SECONDS = 600
MAX_REGISTRATIONS_PER_WINDOW = 20
MAX_BODY = 16384
VERIFIER = re.compile(r"^[A-Za-z0-9._~-]{43,128}$")
CHALLENGE = re.compile(r"^[A-Za-z0-9_-]{43}$")  # base64url(SHA-256), unpadded
AUTH_METHODS = ("none", "client_secret_post", "client_secret_basic")


class OAuthError(Exception):
    def __init__(self, error, description, status=400):
        super().__init__(description)
        self.error, self.description, self.status = error, description, status


def _hash(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _redirect_allowed(uri):
    try:
        parsed = urlsplit(uri)
    except ValueError:
        return False
    if parsed.fragment or parsed.username or parsed.password or not parsed.hostname:
        return False
    return parsed.scheme == "https" or (parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1"})


def redirect_host(uri):
    """The host an app returns to: the part of its identity a stranger cannot fake by picking a name."""
    try:
        return urlsplit(uri).hostname or "unknown"
    except ValueError:
        return "unknown"


class OAuthStore:
    """Clients, pending authorizations and tokens, in the tracker's SQLite file."""

    def __init__(self, tracker, clock=time.time):
        self.tracker, self.clock = tracker, clock
        with tracker.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS oauth_clients (client_id TEXT PRIMARY KEY, created_at REAL NOT NULL, name TEXT NOT NULL,
                    redirect_uris TEXT NOT NULL, auth_method TEXT NOT NULL, secret_hash TEXT, revoked INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS oauth_requests (id TEXT PRIMARY KEY, user_code TEXT UNIQUE NOT NULL, client_id TEXT NOT NULL,
                    redirect_uri TEXT NOT NULL, state TEXT NOT NULL, challenge TEXT NOT NULL, created_at REAL NOT NULL,
                    status TEXT NOT NULL, code_hash TEXT, code_expires REAL);
                CREATE TABLE IF NOT EXISTS oauth_tokens (token_hash TEXT PRIMARY KEY, kind TEXT NOT NULL, client_id TEXT NOT NULL,
                    expires_at REAL NOT NULL, revoked INTEGER NOT NULL DEFAULT 0);
            """)

    # -- clients ------------------------------------------------------------
    def register(self, body):
        if not isinstance(body, dict):
            raise OAuthError("invalid_client_metadata", "Expected a JSON object")
        uris = body.get("redirect_uris")
        if not isinstance(uris, list) or not 1 <= len(uris) <= 5 or not all(isinstance(u, str) and _redirect_allowed(u) for u in uris):
            raise OAuthError("invalid_redirect_uri", "Give 1-5 https redirect URIs (http only for localhost)")
        method = body.get("token_endpoint_auth_method", "none")
        if method not in AUTH_METHODS:
            raise OAuthError("invalid_client_metadata", "Unsupported token_endpoint_auth_method")
        name = body.get("client_name") if isinstance(body.get("client_name"), str) else "Unnamed app"
        name = "".join(c for c in name if c.isprintable())[:100] or "Unnamed app"
        client_id, secret = secrets.token_urlsafe(16), secrets.token_urlsafe(32) if method != "none" else None
        now = self.clock()
        with self.tracker.connection(True) as db:
            # Registration is open to the internet: forget apps the owner never approved, and slow down bursts.
            unused = [row[0] for row in db.execute(
                "SELECT client_id FROM oauth_clients c WHERE created_at < ? AND NOT EXISTS (SELECT 1 FROM oauth_tokens t WHERE "
                "t.client_id=c.client_id) AND NOT EXISTS (SELECT 1 FROM oauth_requests r WHERE r.client_id=c.client_id AND "
                "r.status IN ('approved', 'issued', 'used'))", (now - UNUSED_CLIENT_SECONDS,))]
            db.executemany("DELETE FROM oauth_requests WHERE client_id=?", [(c,) for c in unused])
            db.executemany("DELETE FROM oauth_clients WHERE client_id=?", [(c,) for c in unused])
            if db.execute("SELECT COUNT(*) FROM oauth_clients WHERE created_at > ?", (now - REGISTER_WINDOW_SECONDS,)).fetchone()[0] >= MAX_REGISTRATIONS_PER_WINDOW:
                raise OAuthError("temporarily_unavailable", "Too many new apps; try again in a few minutes", 429)
            if db.execute("SELECT COUNT(*) FROM oauth_clients WHERE revoked=0").fetchone()[0] >= MAX_CLIENTS:
                raise OAuthError("invalid_client_metadata", "Too many registered apps; revoke some with labmon connect revoke")
            db.execute("INSERT INTO oauth_clients VALUES (?,?,?,?,?,?,0)",
                       (client_id, now, name, json.dumps(uris), method, _hash(secret) if secret else None))
        reply = {"client_id": client_id, "client_id_issued_at": int(self.clock()), "client_name": name, "redirect_uris": uris,
                 "token_endpoint_auth_method": method, "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"]}
        if secret:
            reply.update(client_secret=secret, client_secret_expires_at=0)
        return reply

    def client(self, client_id):
        with self.tracker.connection() as db:
            row = db.execute("SELECT client_id, name, redirect_uris, auth_method, secret_hash, revoked FROM oauth_clients WHERE client_id=?",
                             (client_id,)).fetchone()
        if row is None or row[5]:
            raise OAuthError("invalid_client", "Unknown or revoked client", 401)
        return {"client_id": row[0], "name": row[1], "redirect_uris": json.loads(row[2]), "auth_method": row[3], "secret_hash": row[4]}

    def authenticate(self, client_id, secret):
        client = self.client(client_id)
        if client["auth_method"] != "none" and (not secret or not secrets.compare_digest(_hash(secret), client["secret_hash"] or "")):
            raise OAuthError("invalid_client", "Client authentication failed", 401)
        return client

    # -- authorization requests --------------------------------------------
    def start(self, client_id, redirect_uri, state, challenge):
        now = self.clock()
        request_id = secrets.token_urlsafe(16)
        user_code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
        user_code = f"{user_code[:4]}-{user_code[4:]}"
        with self.tracker.connection(True) as db:
            db.execute("UPDATE oauth_requests SET status='expired' WHERE status='pending' AND created_at < ?", (now - REQUEST_SECONDS,))
            if db.execute("SELECT COUNT(*) FROM oauth_requests WHERE status='pending' AND client_id=?",
                          (client_id,)).fetchone()[0] >= MAX_PENDING_PER_CLIENT:
                raise OAuthError("temporarily_unavailable", "This app already has requests waiting; approve or deny them first", 429)
            if db.execute("SELECT COUNT(*) FROM oauth_requests WHERE status='pending'").fetchone()[0] >= MAX_PENDING:
                raise OAuthError("temporarily_unavailable", "Too many pending requests; try again in a few minutes", 429)
            db.execute("INSERT INTO oauth_requests VALUES (?,?,?,?,?,?,?, 'pending', NULL, NULL)",
                       (request_id, user_code, client_id, redirect_uri, state, challenge, now))
        return {"id": request_id, "user_code": user_code}

    def request(self, request_id):
        with self.tracker.connection() as db:
            row = db.execute("SELECT r.id, r.user_code, r.client_id, r.redirect_uri, r.state, r.status, r.created_at, c.name "
                             "FROM oauth_requests r JOIN oauth_clients c ON c.client_id=r.client_id WHERE r.id=?", (request_id,)).fetchone()
        if row is None:
            raise OAuthError("invalid_request", "Unknown authorization request", 404)
        status = "expired" if row[5] == "pending" and self.clock() - row[6] > REQUEST_SECONDS else row[5]
        return {"id": row[0], "user_code": row[1], "client_id": row[2], "redirect_uri": row[3], "state": row[4], "status": status, "client_name": row[7]}

    def decide(self, user_code, approve):
        """The owner's decision, from `labmon connect approve|deny CODE` on the hub."""
        code = user_code.strip().upper().replace(" ", "")
        if len(code) == 8:
            code = f"{code[:4]}-{code[4:]}"
        with self.tracker.connection(True) as db:
            row = db.execute("SELECT id, status, created_at FROM oauth_requests WHERE user_code=?", (code,)).fetchone()
            if row is None or row[1] != "pending" or self.clock() - row[2] > REQUEST_SECONDS:
                raise OAuthError("invalid_request", f"No pending request with code {code}", 404)
            db.execute("UPDATE oauth_requests SET status=? WHERE id=?", ("approved" if approve else "denied", row[0]))
        return {"code": code, "status": "approved" if approve else "denied"}

    def issue_code(self, request_id):
        """One authorization code for an approved request; valid for a minute, once."""
        code = secrets.token_urlsafe(32)
        with self.tracker.connection(True) as db:
            changed = db.execute("UPDATE oauth_requests SET status='issued', code_hash=?, code_expires=? WHERE id=? AND status='approved'",
                                 (_hash(code), self.clock() + CODE_SECONDS, request_id)).rowcount
        if not changed:
            raise OAuthError("invalid_request", "This request is not approved", 400)
        return code

    def redeem(self, client, code, redirect_uri, verifier):
        if not isinstance(verifier, str) or not VERIFIER.fullmatch(verifier):
            raise OAuthError("invalid_grant", "A PKCE code_verifier is required")
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        with self.tracker.connection(True) as db:
            row = db.execute("SELECT id, client_id, redirect_uri, challenge, code_expires FROM oauth_requests WHERE code_hash=? AND status='issued'",
                             (_hash(code or ""),)).fetchone()
            if row is not None:
                db.execute("UPDATE oauth_requests SET status='used' WHERE id=?", (row[0],))
        # The code is now spent in a committed transaction, so a failed check below cannot give it back.
        if row is None:
            raise OAuthError("invalid_grant", "Unknown, used or expired authorization code")
        if row[1] != client["client_id"] or row[2] != redirect_uri or row[4] < self.clock() or not secrets.compare_digest(row[3], challenge):
            raise OAuthError("invalid_grant", "The authorization code does not match this request")
        with self.tracker.connection(True) as db:
            return self._tokens(db, client["client_id"])

    def refresh(self, client, refresh_token):
        with self.tracker.connection(True) as db:
            row = db.execute("SELECT client_id, expires_at, revoked FROM oauth_tokens WHERE token_hash=? AND kind='refresh'",
                             (_hash(refresh_token or ""),)).fetchone()
            if row is None or row[2] or row[1] < self.clock() or row[0] != client["client_id"]:
                raise OAuthError("invalid_grant", "Unknown, revoked or expired refresh token")
            db.execute("UPDATE oauth_tokens SET revoked=1 WHERE token_hash=?", (_hash(refresh_token),))  # rotate
            return self._tokens(db, client["client_id"])

    def _tokens(self, db, client_id):
        now = self.clock()
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        db.execute("DELETE FROM oauth_tokens WHERE expires_at < ?", (now,))
        db.executemany("INSERT INTO oauth_tokens VALUES (?,?,?,?,0)",
                       [(_hash(access), "access", client_id, now + ACCESS_SECONDS), (_hash(refresh), "refresh", client_id, now + REFRESH_SECONDS)])
        return {"access_token": access, "token_type": "Bearer", "expires_in": ACCESS_SECONDS, "refresh_token": refresh, "scope": SCOPE}

    def bearer(self, token):
        """The client behind a valid access token, or None."""
        with self.tracker.connection() as db:
            row = db.execute("SELECT t.client_id, t.expires_at, t.revoked, c.name, c.revoked FROM oauth_tokens t "
                             "JOIN oauth_clients c ON c.client_id=t.client_id WHERE t.token_hash=? AND t.kind='access'",
                             (_hash(token),)).fetchone()
        if row is None or row[2] or row[4] or row[1] < self.clock():
            return None
        return {"client_id": row[0], "name": row[3]}

    # -- owner commands -----------------------------------------------------
    def overview(self):
        now = self.clock()
        with self.tracker.connection() as db:
            clients = [{"client_id": r[0], "name": r[1], "registered": int(r[2]), "revoked": bool(r[3]),
                        "active_tokens": r[4]} for r in db.execute(
                "SELECT c.client_id, c.name, c.created_at, c.revoked, (SELECT COUNT(*) FROM oauth_tokens t WHERE t.client_id=c.client_id "
                "AND t.revoked=0 AND t.expires_at>?) FROM oauth_clients c ORDER BY c.created_at", (now,))]
            pending = [{"code": r[0], "app": r[1], "returns_to": redirect_host(r[3]), "age_seconds": int(now - r[2])} for r in db.execute(
                "SELECT r.user_code, c.name, r.created_at, r.redirect_uri FROM oauth_requests r JOIN oauth_clients c ON c.client_id=r.client_id "
                "WHERE r.status='pending' AND r.created_at > ? ORDER BY r.created_at", (now - REQUEST_SECONDS,))]
        return {"pending": pending, "apps": clients}

    def revoke(self, client_id):
        with self.tracker.connection(True) as db:
            if not db.execute("UPDATE oauth_clients SET revoked=1 WHERE client_id=?", (client_id,)).rowcount:
                raise OAuthError("invalid_client", f"No app with client id {client_id}", 404)
            db.execute("UPDATE oauth_tokens SET revoked=1 WHERE client_id=?", (client_id,))
        return {"revoked": client_id}
