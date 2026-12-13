"""Access tokens: a way in for agents and scripts that Tailscale cannot identify.

A token is a random secret sent as ``Authorization: Bearer <token>`` to
``/mcp`` (the agent hooks use it too) and the ``/api`` routes. Each token has a
name and one role (read, propose or write). The hub keeps only a SHA-256
hash of each token, in a private file next to its config
(``access-tokens.json``, or ``access.tokens`` in the config), and reloads the
file when it changes, so ``labmon token add`` and ``labmon token revoke`` take
effect without a restart. The token itself is shown once, when it is made,
and is never logged or stored.

Tokens count only on a hub with an access policy (``access.users``): an open
hub needs none, and a token never opens a hub that has no policy.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import hmac
import json
import os
import re
import secrets
import tempfile
import threading
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover - not POSIX
    fcntl = None

try:
    from tailnet_identity import ROLES
except ImportError:  # pragma: no cover - imported as scripts.access_tokens
    from scripts.tailnet_identity import ROLES

PREFIX = "lmt_"
NAME = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,62}$")
MAX_TOKENS = 100


class TokenError(ValueError):
    """A token file or request that cannot be used as given."""


def digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8", "replace")).hexdigest()


def _valid_entry(entry) -> bool:
    return (isinstance(entry, dict) and entry.get("role") in ROLES and isinstance(entry.get("sha256"), str)
            and re.fullmatch(r"[0-9a-f]{64}", entry["sha256"]) is not None)


def unsafe_file(path, file_stat=None):
    """Why the hub must not trust this token file, or None. The file holds only hashes, so reading it gains nothing;
    but anyone who can write it (or owns it) can add a token of their own, so such a file accepts no token."""
    try:
        file_stat = file_stat or os.stat(path)
    except FileNotFoundError:
        return None
    mode = file_stat.st_mode & 0o777
    if mode & 0o022:
        return f"{Path(path).name} can be changed by other users (mode {mode:o}): chmod 600 {path}"
    getuid = getattr(os, "getuid", None)
    if getuid and file_stat.st_uid != getuid():
        return f"{Path(path).name} belongs to another user (uid {file_stat.st_uid}): chown it to the hub's user"
    return None


def read_tokens(path) -> dict:
    """{name: {"role", "sha256", "created"}}; an absent file has no tokens."""
    try:
        document = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except ValueError as error:
        raise TokenError(f"{Path(path).name} is not valid JSON: {error}") from error
    tokens = document.get("tokens") if isinstance(document, dict) else None
    if not isinstance(tokens, dict) or not all(isinstance(k, str) and NAME.fullmatch(k) and _valid_entry(v) for k, v in tokens.items()):
        raise TokenError(f'{Path(path).name} must be {{"tokens": {{"<name>": {{"role": "read", "sha256": "<hex>"}}}}}}')
    return tokens


def _write(path: Path, tokens: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    handle, temp = tempfile.mkstemp(prefix=".access-tokens.", dir=path.parent)
    try:
        os.fchmod(handle, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump({"tokens": tokens}, stream, indent=2, sort_keys=True)
            stream.write("\n")
        os.replace(temp, path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


@contextlib.contextmanager
def _locked(path: Path):
    """Hold a lock beside the token file, so two `labmon token` commands at once cannot lose a token."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(path.with_name("." + path.name + ".lock"), "a") as lock:
        if fcntl:
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def add_token(path, name: str, role: str, clock=None) -> str:
    """Make a token, store its hash and return the token itself (shown once)."""
    path = Path(path).expanduser()
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise TokenError("a token name is 1 to 63 lowercase letters, digits, '.', '_' or '-', starting with a letter or digit")
    if role not in ROLES:
        raise TokenError("role must be one of " + ", ".join(ROLES))
    with _locked(path):
        tokens = read_tokens(path)
        if name in tokens:
            raise TokenError(f"a token named {name} exists; revoke it first or pick another name")
        if len(tokens) >= MAX_TOKENS:
            raise TokenError(f"at most {MAX_TOKENS} tokens")
        token = PREFIX + secrets.token_urlsafe(32)
        created = dt.datetime.fromtimestamp(clock() if clock else dt.datetime.now().timestamp(), dt.timezone.utc)
        tokens[name] = {"role": role, "sha256": digest(token), "created": created.isoformat(timespec="seconds")}
        _write(path, tokens)
    return token


def list_tokens(path) -> list:
    return [{"name": name, "role": entry["role"], "created": entry.get("created")}
            for name, entry in sorted(read_tokens(Path(path).expanduser()).items())]


def revoke_token(path, name: str) -> bool:
    path = Path(path).expanduser()
    with _locked(path):
        tokens = read_tokens(path)
        if name not in tokens:
            return False
        del tokens[name]
        _write(path, tokens)
    return True


class AccessTokens:
    """The hub's view of the token file, reloaded when the file changes. A broken file accepts no token."""

    def __init__(self, path):
        self.path = Path(path).expanduser()
        self._lock = threading.Lock()
        self._stamp, self._tokens = None, {}
        self.error = None

    def _refresh(self):
        try:
            stat = self.path.stat()
            stamp = (stat.st_mtime_ns, stat.st_size, stat.st_ino, stat.st_mode, stat.st_uid)
        except FileNotFoundError:
            stat = stamp = None
        except OSError as error:
            self._stamp, self._tokens, self.error = "unreadable", {}, f"{self.path.name} cannot be read: {error}"
            return
        if stamp == self._stamp:
            return
        self._stamp = stamp
        unsafe = unsafe_file(self.path, stat) if stat else None
        if unsafe:  # fail closed: another user could have added a token of their own
            self._tokens, self.error = {}, unsafe
            return
        try:
            self._tokens, self.error = (read_tokens(self.path) if stamp else {}), None
        except (OSError, TokenError) as error:  # fail closed: no token works until the file is fixed
            self._tokens, self.error = {}, str(error)

    def check(self, token: str):
        """(name, role) for a valid token, else None."""
        if not isinstance(token, str) or not token.startswith(PREFIX) or len(token) > 200:
            return None
        presented = digest(token)
        with self._lock:
            self._refresh()
            entries = list(self._tokens.items())
        found = None
        for name, entry in entries:  # compare every entry, in constant time each
            if hmac.compare_digest(presented, entry["sha256"]):
                found = (name, entry["role"])
        return found

    def count(self) -> int:
        with self._lock:
            self._refresh()
            return len(self._tokens)
