#!/usr/bin/env python3
"""Report this node's containers and VMs (Incus, Podman, Docker) for the LabMon hub.

Glances runs this as its ``[amp_projects]`` command. It reads the optional
"environments" block of the node's services.json::

    "environments": {
      "sources": ["incus", "podman", "docker"],
      "prefix": "proj-",                       (optional: only names starting with this)
      "links": {"proj-web": "http://node:6080/vnc.html"},
      "capacity": 2,                           (optional: how many may run at once)
      "strip_prefix": true,                    (optional: show "web" for "proj-web")
      "legacy_lines": true                     (optional: 7-field lines for readers that
                                                know no kind field; the hub then names
                                                the kind from the node's runtime)
    }

and prints the hub's environment lines::

    checked_at|2026-01-01T00:00:00+00:00
    capacity|<running>|<limit>
    project|<name>|<state>|<memory bytes>|<memory limit>|<link>||<kind>

Read-only: it runs ``incus list``, ``podman ps`` and ``docker ps`` with fixed
arguments, never through a shell, and never starts or stops anything.

Rootless Podman cannot run inside a sandboxed collector (ProtectHome makes
/run/user read-only), as collectors set up before the unit dropped its
sandbox are; prepare_node.py update installs the current unit. Or run this
from a user timer with
``--output FILE`` and let Glances read the file (``command=cat FILE``); if the
timer stops, the file's checked_at ages and the hub marks the list stale.
"""
import argparse
import datetime as dt
import json
import os
import tempfile
from pathlib import Path
import re
import subprocess
import sys

from read_services import CONFIG_ENV, DEFAULT_CONFIG, find_command, run

SOURCES = ("incus", "podman", "docker")
MAX_ENVIRONMENTS = 100
PREFIX_RE = re.compile(r"^[A-Za-z0-9_.-]{0,64}$")


class EnvironmentsConfigError(ValueError):
    pass


def _url(value):
    return isinstance(value, str) and len(value) <= 1000 and re.fullmatch(r"https?://[^\s|@?#]+", value) is not None


def parse_config(document):
    block = (document or {}).get("environments") if isinstance(document, dict) else None
    if block is None:
        return None
    if not isinstance(block, dict) or set(block) - {"sources", "prefix", "links", "capacity", "strip_prefix", "legacy_lines",
                                                    "incus_command", "podman_command", "docker_command"}:
        raise EnvironmentsConfigError("environments must be an object with sources, prefix, links, capacity")
    sources = block.get("sources", list(SOURCES))
    if not isinstance(sources, list) or not sources or any(s not in SOURCES for s in sources):
        raise EnvironmentsConfigError("environments.sources must list incus, podman and/or docker")
    prefix = block.get("prefix", "")
    if not isinstance(prefix, str) or not PREFIX_RE.fullmatch(prefix):
        raise EnvironmentsConfigError("environments.prefix must be up to 64 letters, digits, '.', '_' or '-'")
    links = block.get("links", {})
    if not isinstance(links, dict) or not all(isinstance(k, str) and _url(v) for k, v in links.items()):
        raise EnvironmentsConfigError("environments.links must map names to http(s) URLs without credentials or queries")
    capacity = block.get("capacity")
    if capacity is not None and (type(capacity) is not int or not 0 < capacity <= 1000):
        raise EnvironmentsConfigError("environments.capacity must be a positive integer")
    flags = {name: block.get(name, False) for name in ("strip_prefix", "legacy_lines")}
    if not all(type(value) is bool for value in flags.values()):
        raise EnvironmentsConfigError("strip_prefix and legacy_lines must be true or false")
    commands = {s: block.get(f"{s}_command", s) for s in SOURCES}
    if not all(isinstance(c, str) and c and "\n" not in c for c in commands.values()):
        raise EnvironmentsConfigError("*_command must be a command name or absolute path")
    return {"sources": sources, "prefix": prefix, "links": links, "capacity": capacity, "commands": commands, **flags}


def _json(argv, runner, lines=False):
    """Parsed output; [] when the runtime is not installed; None when it is installed but could not be read."""
    binary = find_command(argv[0])
    if not binary:
        return []
    result = run([binary, *argv[1:]], runner)
    if not result or result.returncode != 0:
        return None
    try:
        if lines:
            return [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
        return json.loads(result.stdout or "[]")
    except ValueError:
        return None


def incus_environments(command, runner):
    rows = _json([command, "list", "--format", "json"], runner)
    if rows is None:
        return None
    found = []
    for item in rows if isinstance(rows, list) else []:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            continue
        state = item.get("state") if isinstance(item.get("state"), dict) else {}
        memory = (state.get("memory") or {}).get("usage") if isinstance(state.get("memory"), dict) else None
        kind = "Incus VM" if item.get("type") == "virtual-machine" else "Incus"
        limit = (item.get("config") or {}).get("limits.memory", "") if isinstance(item.get("config"), dict) else ""
        found.append((item["name"], str(item.get("status", "unknown")).lower(), memory, limit, kind))
    return found


def podman_environments(command, runner):
    rows = _json([command, "ps", "--all", "--format", "json"], runner)
    if rows is None:
        return None
    found = []
    for item in rows if isinstance(rows, list) else []:
        names = item.get("Names") if isinstance(item, dict) else None
        name = names[0] if isinstance(names, list) and names else names
        if isinstance(name, str):
            found.append((name, str(item.get("State", "unknown")).lower(), None, "", "Podman"))
    return found


def docker_environments(command, runner):
    rows = _json([command, "ps", "--all", "--no-trunc", "--format", "{{json .}}"], runner, lines=True)
    if rows is None:
        return None
    found = []
    for item in rows:
        name = item.get("Names") if isinstance(item, dict) else None
        if isinstance(name, str):
            found.append((name.split(",")[0], str(item.get("State", "unknown")).lower(), None, "", "Docker"))
    return found


READERS = {"incus": incus_environments, "podman": podman_environments, "docker": docker_environments}


def gather(config, runner=None):
    """(rows, failed sources). A source whose command is missing or fails is reported as failed, so the hub
    keeps what it last saw instead of showing its containers and VMs as gone."""
    runner = runner or subprocess.run  # looked up per call, so tests can replace it
    found, failed = [], []
    for source in config["sources"]:
        rows = READERS[source](config["commands"][source], runner)
        if rows is None:
            failed.append(source)
        else:
            found += rows
    rows = sorted((row for row in found if row[0].startswith(config["prefix"])), key=lambda row: row[0])[:MAX_ENVIRONMENTS]
    return rows, failed


def collect(config, runner=None):
    return gather(config, runner)[0]


def render(config, rows, now=None, failed=()):
    stamp = (now or dt.datetime.now(dt.timezone.utc)).isoformat(timespec="seconds")

    def clean(value):
        return "" if value is None else str(value).replace("|", "/").replace("\n", " ")[:200]
    lines = [f"checked_at|{stamp}"] + [f"failed|{source}" for source in failed]
    if config["capacity"]:
        lines.append(f"capacity|{sum(state == 'running' for _, state, *_ in rows)}|{config['capacity']}")
    for name, state, memory, limit, kind in rows:
        link = config["links"].get(name, "")
        shown = name[len(config["prefix"]):] if config.get("strip_prefix") and config["prefix"] else name
        fields = ["project", clean(shown), clean(state), clean(memory), clean(limit), clean(link), ""]
        lines.append("|".join(fields if config.get("legacy_lines") else fields + [clean(kind)]))
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", default=os.environ.get(CONFIG_ENV, str(DEFAULT_CONFIG)))
    parser.add_argument("--output", help="write to this file (atomically) instead of stdout, e.g. from a timer")
    args = parser.parse_args(argv)
    try:
        config = parse_config(json.loads(Path(args.config).expanduser().read_text(encoding="utf-8")))
    except (OSError, ValueError) as error:
        print(f"read_environments: {error}", file=sys.stderr)
        config = None
    if config is None:  # not configured: report an empty, fresh list
        text = f"checked_at|{dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')}\n"
    else:
        rows, failed = gather(config)
        text = render(config, rows, failed=failed)
    if not args.output:
        sys.stdout.write(text)
        return 0
    write_atomically(Path(args.output).expanduser(), text)
    return 0


def write_atomically(path, text):
    """Readers (Glances) never see a half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(text)
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


if __name__ == "__main__":
    sys.exit(main())
