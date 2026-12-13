"""Read nodes that the hub reaches over SSH instead of Tailscale.

Each SSH node's ``authorized_keys`` holds the hub's monitoring key with
``restrict`` and a forced command (``agent/read_node.py``), so a connection
can only fetch readings. The hub pins every node's SSH host key: it writes
the keys recorded in the registry to its own known_hosts file and connects
with ``StrictHostKeyChecking=yes``, ignoring the user's SSH config and
known_hosts. A changed host key is reported as ``host_key_changed``, never
accepted. A forced command whose reader (or its Python) is gone, as after a
reboot on an appliance whose home folder lives in memory, is reported as
``reader_missing``. Each poll opens one short connection (no shared master
connection: a background master would keep the captured output open).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

SSH_DEADLINE_SECONDS = 10
MAX_OUTPUT = 2 * 1024 * 1024
DEFAULT_KEY = Path("~/.config/labmon/ssh/labmon_ed25519")
HOST_KEY_RE = re.compile(r"^(ssh-ed25519|ecdsa-sha2-nistp(?:256|384|521)|ssh-rsa) [A-Za-z0-9+/]{40,1000}={0,3}$")
TARGET_RE = re.compile(r"^([a-z_][a-z0-9_-]{0,31})@([A-Za-z0-9][A-Za-z0-9.-]{0,252})$")


class HostKeyChanged(OSError):
    """The node presented a different SSH host key than the registry records."""


class SshUnreachable(OSError):
    """SSH could not connect or log in."""


class ReaderMissing(ValueError):
    """The forced command could not start: read_node.py or the Python it names is no longer on the node."""


def known_hosts_name(host, port=22):
    return host if port == 22 else f"[{host}]:{port}"


def known_hosts_text(node_config):
    lines = []
    for node in node_config:
        if node.get("transport") == "ssh":
            host = TARGET_RE.fullmatch(node["ssh_target"])[2]
            lines.append(f"{known_hosts_name(host, node.get('ssh_port', 22))} {node['ssh_host_key']}")
    return "".join(line + "\n" for line in lines)


def ssh_argv(key, known_hosts, target, port=22):
    """The ssh command for one read: pinned host key, the hub's key only, no user config, no prompts."""
    return ["ssh", "-F", "/dev/null", "-T", "-i", str(key), "-p", str(port),
            "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none", "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={known_hosts}", "-o", "GlobalKnownHostsFile=/dev/null",
            "-o", "ConnectTimeout=5", "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=2", "-o", "ControlMaster=no",
            "-o", "ForwardAgent=no", "-o", "ForwardX11=no", "-o", "ClearAllForwardings=yes", target]


class SshReader:
    """Callable used by the collector: returns a node's readings as a Glances-shaped dict."""

    def __init__(self, state_dir, key=DEFAULT_KEY, runner=subprocess.run, timeout=SSH_DEADLINE_SECONDS):
        self.key = Path(key).expanduser()
        self.dir = Path(state_dir).expanduser() / "ssh"
        self.known_hosts = self.dir / "known_hosts"
        self.runner, self.timeout = runner, timeout

    def update(self, node_config):
        """Rewrite the pinned host keys from the registry (at start and on every registry change)."""
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.dir, 0o700)
        fd, temporary = tempfile.mkstemp(dir=self.dir, prefix=".known_hosts.")
        with os.fdopen(fd, "w") as handle:
            handle.write(known_hosts_text(node_config))
        os.chmod(temporary, 0o600)
        os.replace(temporary, self.known_hosts)

    def __call__(self, node):
        argv = ssh_argv(self.key, self.known_hosts, node["ssh_target"], node.get("ssh_port", 22))
        try:
            result = self.runner(argv, capture_output=True, timeout=self.timeout, stdin=subprocess.DEVNULL, check=False)
        except subprocess.TimeoutExpired as error:
            raise TimeoutError("SSH read timed out") from error
        stderr = result.stderr.decode("utf-8", "replace") if isinstance(result.stderr, bytes) else str(result.stderr or "")
        if result.returncode == 255:
            if "Host key verification failed" in stderr or "REMOTE HOST IDENTIFICATION HAS CHANGED" in stderr:
                raise HostKeyChanged("SSH host key does not match the registry")
            raise SshUnreachable("SSH connection failed")
        output = result.stdout if isinstance(result.stdout, bytes) else str(result.stdout).encode()
        # python3 says "can't open file" (exit 2) when the script is gone; the shell exits 127 when python3 is.
        if (result.returncode == 2 and "can't open file" in stderr) or result.returncode == 127:
            raise ReaderMissing("The node's reader is missing")
        if result.returncode != 0 or len(output) > MAX_OUTPUT:
            raise ValueError("Node reader failed")
        document = json.loads(output)
        if not isinstance(document, dict) or "error" in document:
            raise ValueError("Node reader reported an error")
        return document


def ensure_key(key=DEFAULT_KEY, comment="labmon-hub", runner=subprocess.run):
    """The hub's monitoring key pair, created on first use (no passphrase: the hub runs unattended)."""
    key = Path(key).expanduser()
    if not key.exists():
        key.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        result = runner(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", comment, "-f", str(key)], capture_output=True, text=True, check=False)
        if result.returncode != 0:
            raise OSError("ssh-keygen failed: " + (result.stderr or "")[-200:])
    os.chmod(key, 0o600)
    return Path(str(key) + ".pub").read_text().strip()
