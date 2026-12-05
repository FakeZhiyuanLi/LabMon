"""Passwords for node collectors (Glances), kept only on the hub.

Each Tailscale node enrolled with a bundle gets its own random password. The
hub keeps the password in a private file next to its config; the bundle
carries only a salted hash in the format Glances reads from its password
file, so a bundle still holds nothing secret. The hub sends the password as
HTTP Basic auth, which travels inside the tailnet's WireGuard tunnel.

Nodes enrolled before this existed have no entry and are read without one.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import tempfile
import threading
import uuid
from pathlib import Path

USERNAME = "labmon"
ROUNDS = 100000  # what Glances uses; both hashes must match its own


def new_password() -> str:
    return secrets.token_urlsafe(32)


def glances_hash(password: str, salt: str | None = None) -> str:
    """The line Glances expects in ``<username>.pwd``: salt$hash of the client's hash."""
    salt = salt or uuid.uuid4().hex
    sent = hashlib.pbkdf2_hmac("sha256", password.encode(), b"", ROUNDS, dklen=128).hex()
    return salt + "$" + hashlib.pbkdf2_hmac("sha256", sent.encode(), salt.encode(), ROUNDS, dklen=128).hex()


def basic_header(password: str) -> str:
    return "Basic " + base64.b64encode(f"{USERNAME}:{password}".encode()).decode()


def _read(path: Path) -> dict:
    try:
        document = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    if not isinstance(document, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in document.items()):
        raise ValueError(f"{path} must map node ids to passwords")
    return document


def _write(path: Path, document: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    handle, temp = tempfile.mkstemp(prefix=".collector-passwords.", dir=path.parent)
    try:
        os.fchmod(handle, 0o600)
        with os.fdopen(handle, "w") as stream:
            json.dump(document, stream, indent=2, sort_keys=True)
            stream.write("\n")
        os.replace(temp, path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


def remember(path, node_id: str, password: str) -> None:
    path = Path(path).expanduser()
    document = _read(path)
    document[node_id] = password
    _write(path, document)


def password_of(path, node_id: str) -> str | None:
    """The node's collector password, or None if the hub has none for it."""
    return _read(Path(path).expanduser()).get(node_id)


def forget(path, node_id: str) -> bool:
    path = Path(path).expanduser()
    document = _read(path)
    if node_id not in document:
        return False
    del document[node_id]
    _write(path, document)
    return True


class CollectorPasswords:
    """The hub's view of the password file, reloaded when the file changes."""

    def __init__(self, path):
        self.path = Path(path).expanduser()
        self._lock = threading.Lock()
        self._stamp, self._passwords = None, {}
        self.error = None

    def _refresh(self):
        try:
            stat = self.path.stat()
            stamp = (stat.st_mtime_ns, stat.st_size)
        except FileNotFoundError:
            stamp = None
        if stamp == self._stamp:
            return
        self._stamp = stamp
        try:
            self._passwords, self.error = (_read(self.path) if stamp else {}), None
        except (OSError, ValueError) as error:  # keep the last good copy
            self.error = f"{self.path.name} is invalid: {error}"

    def header(self, node_id: str):
        with self._lock:
            self._refresh()
            password = self._passwords.get(node_id)
        return basic_header(password) if password else None

    def has(self, node_id: str) -> bool:
        return self.header(node_id) is not None
