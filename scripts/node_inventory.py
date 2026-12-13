"""Environments (containers and VMs) that a node reports through Glances.

Nodes publish them in a Glances AMP named "Projects", one line per entry::

    checked_at|2026-01-01T00:00:00+00:00
    capacity|<running>|<limit>                       (optional)
    project|<name>|<state>|<memory bytes>|<memory limit>|<link>|<repo link>[|<kind>]

agent/read_environments.py writes this for Incus, Podman, Docker, Proxmox VE
and libvirt, with a "failed|<source>" line for each source it could not read
and "failed|config" when its settings are invalid; older
node scripts that write the 7-field form work too, and the node's runtime
then names the kind. Only these explicit fields are kept, and links must be
plain http(s) URLs without credentials or query strings.
"""
from __future__ import annotations

import math
from urllib.parse import urlsplit

AMP_NAME = "Projects"
RUNTIME_KINDS = {"incus": "Incus", "podman": "Podman", "docker": "Docker"}
SOURCE_KINDS = {**RUNTIME_KINDS, "proxmox": "Proxmox", "libvirt": "libvirt"}
MAX_ENVIRONMENTS = 100


def _text(value, limit):
    return "".join(c for c in str(value)[:limit] if c >= " ")


def _count(value):
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(result) or result < 0:
        return None
    return int(result) if result.is_integer() else result


def safe_link(value):
    if not isinstance(value, str) or len(value) > 1000:
        return ""
    try:
        parsed = urlsplit(value)
        parsed.port
    except ValueError:
        return ""
    ok = parsed.scheme in {"http", "https"} and parsed.hostname and not parsed.username and not parsed.password and not parsed.query
    return value if ok else ""


def parse_environments(rows, checked, stale):
    """(environments, capacity) from the AMP rows; stale samples keep names only.

    ``kind`` is None when the feed does not name it; see ``with_kind``.
    """
    environments, capacity = [], None
    for row in rows:
        if len(row) == 3 and row[0] == "capacity":
            capacity = {"running": _count(row[1]), "limit": _count(row[2]), "checkedAt": checked, "stale": stale}
        elif len(row) in (7, 8) and row[0] == "project" and len(environments) < MAX_ENVIRONMENTS:
            environments.append({
                "id": _text(row[1], 100), "name": _text(row[1], 100),
                "state": "unknown" if stale else _text(row[2], 60),
                "memoryBytes": None if stale else _count(row[3]),
                "memoryLimit": _text(row[4], 80),
                "url": safe_link(row[5]) or safe_link(row[6]),
                "kind": _text(row[7], 40) if len(row) == 8 and row[7] else None,
                "checkedAt": checked, "stale": stale,
            })
    return environments, capacity


def failed_sources(rows):
    """Runtime kinds the node could not read this time ("failed|incus" lines)."""
    return [SOURCE_KINDS[row[1]] for row in rows if len(row) == 2 and row[0] == "failed" and row[1] in SOURCE_KINDS]


def config_failed(rows):
    """True when the node says its environments settings are invalid ("failed|config")."""
    return any(len(row) == 2 and row[0] == "failed" and row[1] == "config" for row in rows)


def keep_failed(current, previous, failed_kinds):
    """The new list, plus the last-known entries of each runtime that could not be read, marked stale."""
    if not failed_kinds:
        return current
    names = {entry["name"] for entry in current}
    kept = [entry for entry in previous or [] if entry["name"] not in names
            and any(str(entry.get("kind") or "").startswith(kind) for kind in failed_kinds)]
    return current + mark_stale(kept)


def with_kind(environments, runtime):
    """Name the kind from the node's runtime where the feed left it out."""
    default = RUNTIME_KINDS.get(runtime or "", "Container")
    return [entry if entry["kind"] else {**entry, "kind": default} for entry in environments]


def mark_stale(environments):
    return [{**entry, "state": "unknown", "memoryBytes": None, "stale": True} for entry in environments]
