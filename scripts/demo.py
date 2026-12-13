#!/usr/bin/env python3
"""A LabMon hub with made-up nodes, for trying LabMon in a minute: ``labmon demo``.

Needs no tailnet, no config and no nodes. Five invented machines (one
reached over SSH instead of Tailscale) report
changing numbers; there are projects, tasks, health checks, alerts, a
service catalog and a tailnet list to click through, plus 30 days of history so the long charts
are full. Everything lives in a temporary folder that is deleted on exit,
and nothing is contacted over the network. By default it listens on
127.0.0.1 only.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import random
import sys
import tempfile
import time
import types

from dashboard_spec import default_spec
from serve import make_server
from tailnet_devices import TailnetDevices
from tailnet_identity import AccessPolicy, Identity
from tracker_backend import HOUR, build_node_config, iso

TAILNET = "demo-tailnet.ts.net"
VIEWER = "demo@example.com"
NODES = [
    # id, role, octet, base cpu, memory %, disk %, services [(label, state)]
    ("nas", "Storage and backups", 11, 9, 41, 91, [("Samba", "active"), ("Restic backup", "inactive"), ("ZFS scrub", "inactive")]),
    ("media", "Jellyfin and downloads", 12, 22, 63, 58, [("Jellyfin", "active"), ("qBittorrent", "failed"), ("Sonarr", "active")]),
    ("pi", "Home Assistant", 13, 14, 52, 33, [("Home Assistant", "active"), ("Mosquitto", "active")]),
    ("gpu", "Model training", 14, 71, 78, 64, [("Jupyter", "active"), ("Ollama", "active")]),
    ("vps", "Public website", 15, 6, 35, 27, [("Caddy", "active"), ("Postgres", "active"), ("Website", "active")]),
]
PROJECTS = [
    ({"name": "Family photo backup", "node": "nas", "status": "active", "description": "Nightly Restic backup of the photo library to the NAS and an offsite bucket.",
      "nextAction": "Test a full restore of one album", "links": [{"label": "Restic docs", "url": "https://restic.net/"}],
      "workspaces": ["github.com/example/photo-backup", "nas:~/backup-scripts"]},
     [("Test a full restore", "todo", "high"), ("Add offsite copy", "in_progress", "medium"), ("Set up retention policy", "done", "medium")]),
    ({"name": "Media server", "node": "media", "status": "active", "description": "Jellyfin for the living room and phones.",
      "links": [{"label": "Jellyfin", "url": "https://jellyfin.org/"}]},
     [("Fix the downloader after the update", "todo", "urgent"), ("Move library to the NAS", "todo", "low")]),
    ({"name": "Local LLM experiments", "node": "gpu", "status": "review", "description": "Compare small models for the home assistant.",
      "links": [{"label": "Ollama", "url": "https://ollama.com/"}]},
     [("Benchmark three models", "review", "medium"), ("Write up results", "todo", "medium")]),
    ({"name": "Personal website", "node": "vps", "status": "active", "description": "Static site behind Caddy with a small Postgres app.",
      "links": [{"label": "Caddy", "url": "https://caddyserver.com/"}]},
     [("Renew the domain", "todo", "high")]),
    ({"name": "Zigbee sensors", "node": "pi", "status": "planned", "description": "Temperature sensors in every room."}, []),
]


CATALOG = [
    ({"id": "local-llm", "name": "Local LLM API", "summary": "Ollama on the GPU box: chat and embeddings for small models.",
      "kind": "http-api", "node": "gpu", "endpoint": "http://gpu:11434/api", "interface": "https://github.com/ollama/ollama/blob/main/docs/api.md",
      "health": "http://gpu:11434/", "owner": "Demo user", "tags": ["llm", "embeddings"],
      "requirements": ["On the tailnet", "Pull a model before first use: ollama pull <model>"],
      "limits": ["One request at a time; long prompts block other users", "No auth: never expose it beyond the tailnet"],
      "usage": "# Local LLM API\n\nUse it for drafts, summaries and embeddings that should not leave the house.\n\n"
               "```sh\ncurl http://gpu:11434/api/generate -d '{\"model\": \"llama3.2\", \"prompt\": \"Hello\"}'\n```\n\n"
               "- Embeddings: POST /api/embed with {\"model\": \"nomic-embed-text\", \"input\": \"...\"}\n"
               "- List models: GET /api/tags\n"}, "Local LLM experiments", "claude-code"),
    ({"id": "media-library", "name": "Media library MCP", "summary": "Search the Jellyfin library and queue downloads from an agent.",
      "kind": "mcp", "node": "media", "endpoint": "http://media:8765/mcp", "health": "http://media:8765/healthz",
      "connect": "claude mcp add --transport http media http://media:8765/mcp", "tags": ["media"],
      "requirements": ["On the tailnet"], "limits": ["Read-only for the library; downloads need the user's OK"],
      "usage": "Tools: search_library(query), recently_added(days), queue_download(title).\n\n"
               "Ask before queue_download: it uses the home connection."}, "Media server", "codex"),
    ({"id": "restic-snapshots", "name": "Backup snapshots", "summary": "List and restore Restic snapshots of the photo library.",
      "kind": "cli", "node": "nas", "connect": "ssh nas restic-snapshots --help", "tags": ["backup"],
      "requirements": ["SSH access to nas"], "limits": ["Restores go to /srv/restore only"],
      "usage": "restic-snapshots list            # newest first\nrestic-snapshots restore ID PATH # into /srv/restore/ID\n"},
     "Family photo backup", "claude-code"),
]
PENDING_CARD = {"id": "site-deploy", "name": "Website deploy", "summary": "Build and publish the personal website from its repository.",
                "kind": "cli", "node": "vps", "connect": "ssh deploy@vps.example.com site-deploy", "tags": ["website"],
                "requirements": ["The deploy SSH key"], "limits": ["Production: run only when asked"],
                "usage": "site-deploy           # build main and switch the live release\nsite-deploy rollback  # the previous release\n"}


SSH_NODES = {"vps"}  # reached over SSH instead of Tailscale, to show both kinds
TAGS = {"nas": ["rack", "storage"], "media": ["rack"], "pi": ["home"], "gpu": ["rack", "gpu"], "vps": ["cloud"]}
DEMO_HOST_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIDemoHostKeyForMadeUpNodesOnlyNotARealKey000"


def registry():
    nodes = []
    for n, role, octet, *_ in NODES:
        entry = {"id": n, "hostname": n, "role": role, "tags": TAGS.get(n, []), "managed": True, "monitoring": {"enabled": True}}
        if n in SSH_NODES:
            entry.update(transport="ssh", ssh_target=f"deploy@{n}.example.com", ssh_host_key=DEMO_HOST_KEY)
        else:
            entry["tailscale_ipv4"] = f"192.0.2.{octet}"
        nodes.append(entry)
    return {"schema": 1, "nodes": nodes}


def ssh_reader(config):
    return reading(next(n for n in NODES if n[0] == config["id"]), time.time())


def wave(seed, now, period, amplitude):
    return amplitude * math.sin(now / period + seed)


PROGRAMS = {
    "nas": [("smbd", "root"), ("restic", "backup"), ("zfs", "root"), ("sshd", "root")],
    "media": [("jellyfin", "jellyfin"), ("ffmpeg", "jellyfin"), ("ffmpeg", "jellyfin"), ("sonarr", "media"), ("python3", "media")],
    "pi": [("hass", "homeassistant"), ("mosquitto", "mosquitto"), ("zigbee2mqtt", "homeassistant")],
    "gpu": [("ollama", "ollama"), ("python3", "alice"), ("python3", "alice"), ("jupyter-lab", "alice"), ("nvidia-smi", "root")],
    "vps": [("caddy", "caddy"), ("postgres", "postgres"), ("postgres", "postgres"), ("node", "web")],
}


def demo_processes(ident, cpu_now, now):
    """A made-up process list in read_processes.py's format: the node's programs plus some system ones."""
    rng = random.Random(f"{ident}{int(now) // 15}")
    programs = PROGRAMS.get(ident, []) + [("systemd", "root"), ("journald", "root"), ("glances", "labmon"), ("tailscaled", "root"), ("cron", "root")]
    lines = [f"checked_at|{iso(now)}", f"total|{180 + len(programs) * 9}"]
    for index, (name, user) in enumerate(programs):
        share = cpu_now * 8 * (0.6 ** index) if index < len(programs) - 5 else rng.uniform(0, 1.5)
        rss = int((2 ** 30) * (0.7 ** index) * rng.uniform(0.6, 1.4))
        lines.append(f"proc|{1000 + index * 37}|{name}|{user}|{round(share + rng.uniform(0, 3), 1)}|{round(rss * 100 / 32 / 2 ** 30, 2)}|{rss}|{rng.randint(1, 40)}|{'R' if share > 20 else 'S'}")
    return "\n".join(lines) + "\n"


TB = 2**40
# File systems besides "/": the NAS keeps its data on a ZFS pool (two datasets) and a backup disk.
EXTRA_DISKS = {
    "nas": [{"mnt_point": "/mnt/tank", "device_name": "tank", "fs_type": "zfs", "used": 0.2 * TB, "size": 1.8 * TB},
            {"mnt_point": "/mnt/tank/media", "device_name": "tank/media", "fs_type": "zfs", "used": 8.6 * TB, "size": 10.2 * TB},
            {"mnt_point": "/mnt/backup", "device_name": "/dev/sdc1", "fs_type": "ext4", "used": 3.1 * TB, "size": 8 * TB, "percent": 38.8}],
}


def reading(node, now):
    """A plausible Glances /api/4/all document for one demo node."""
    ident, _, octet, cpu, memory, disk, services = node
    cpu_now = max(1, min(99, cpu + wave(octet, now, 900, cpu * 0.4) + random.uniform(-3, 3)))
    mem_now = max(5, min(97, memory + wave(octet * 2, now, 3600, 4)))
    total_mem, total_disk = 32 * 2**30, 4 * 2**40
    rx = max(0, 2_000_000 + wave(octet, now, 600, 1_500_000) + random.uniform(-2e5, 2e5))
    lines = "\n".join(f"{label}|{state}|{'running' if state == 'active' else state}" for label, state in services)
    hot = ident == "gpu"  # the training box runs hot and throttles
    temperature = 91.5 + wave(octet, now, 120, 2) if hot else 38 + cpu_now / 3
    facts = [f"checked_at|{iso(now)}"]
    if hot:
        facts += [f"throttle|{int((now - 1.79e9) / 4)}|counter|{int((now - 1.79e9) * 40)}", "freq|3100|5200"]
    else:
        facts += ["throttle||none|", f"freq|{int(1800 + cpu_now * 20)}|4600"]
    if ident in {"vps", "nas"}:
        facts += [f"session|{'deploy' if ident == 'vps' else 'admin'}|192.0.2.50|2026-12-03 04:10|pts/0",
                  "login|deploy|192.0.2.50|Wed Dec  2 22:41 - 23:05  (00:24)", "login|admin|192.0.2.51|Tue Dec  1 08:02 - 08:30  (00:28)"]
    if ident == "vps":
        facts.append("failed|37")
    if hot:  # the GPU box's card, as nvidia-smi reports it
        busy = demo_gpu_percent(now)
        facts.append(f"gpu|nvidia0|NVIDIA GeForce RTX 4090|{busy}|{int(18.2 * 2**30)}|{24 * 2**30}|{round(55 + busy / 4, 1)}|{round(60 + busy * 3.4)}")
    amps = [{"name": "Services", "result": f"checked_at|{iso(now)}\n{lines}"}, {"name": "Facts", "result": "\n".join(facts) + "\n"},
            {"name": "Processes", "result": demo_processes(ident, cpu_now, now)}]
    if ident == "nas":  # pool, RAID and drive health from read_storage.py
        drives = [f"drive|sd{letter}|WDC WD120EFBX|passed|{34 + index}" for index, letter in enumerate("abcd")]
        amps.append({"name": "Storage", "result": "\n".join([f"checked_at|{iso(now)}", "pool|zfs|tank|ok|ONLINE",
                                                             "pool|md|md0|ok|raid1 [2/2] [UU]", *drives]) + "\n"})
    return {
        "cpu": {"total": round(cpu_now, 1), "cpucore": 8, "time_since_update": 5},
        "mem": {"used": total_mem * mem_now / 100, "total": total_mem, "percent": round(mem_now, 1)},
        "load": {"min1": round(cpu_now / 12, 2)},
        "uptime": f"{octet} days, 4:12:09",
        "fs": [{"mnt_point": "/", "used": total_disk * disk / 100, "size": total_disk, "percent": disk}] + EXTRA_DISKS.get(ident, []),
        "network": [{"interface_name": "eth0", "bytes_recv_rate_per_sec": rx, "bytes_sent_rate_per_sec": rx / 4, "time_since_update": 5}],
        "sensors": [{"label": "CPU", "unit": "C", "value": round(temperature, 1)}],
        "amps": amps,
    }


def demo_gpu_percent(now):
    return round(max(0, min(100, 70 + wave(3, now, 300, 25))))


def fetcher(url):
    octet = int(url.split("//")[1].split(":")[0].rsplit(".", 1)[1])
    node = next(n for n in NODES if n[2] == octet)
    return reading(node, time.time())


def prober(url, expect=None):
    if "media" in url and ":8096" not in url:
        return {"status": "down", "httpStatus": None, "latencyMs": None, "error": "timeout"}
    http = url.startswith("http")
    return {"status": "up", "httpStatus": 200 if http else None, "latencyMs": round(random.uniform(8, 40), 1), "error": None,
            **({"certificateDaysLeft": 61.0} if url.startswith(("https", "tls")) else {})}


def status_runner(argv, **kwargs):
    now = time.time()
    peers = {f"k{i}": {"HostName": n, "DNSName": f"{n}.{TAILNET}.", "OS": "linux", "Online": True, "UserID": 1,
                       "TailscaleIPs": [f"192.0.2.{octet}"], "KeyExpiry": iso(now + (9 if n == "pi" else 120) * 86400)}
             for i, (n, _, octet, *_r) in enumerate(NODES) if n not in SSH_NODES}
    peers["phone"] = {"HostName": "phone", "DNSName": f"phone.{TAILNET}.", "OS": "iOS", "Online": False, "UserID": 1,
                      "LastSeen": iso(now - 7200), "TailscaleIPs": ["192.0.2.40"], "KeyExpiry": iso(now + 150 * 86400)}
    peers["laptop"] = {"HostName": "laptop", "DNSName": f"laptop.{TAILNET}.", "OS": "macOS", "Online": True, "UserID": 1,
                       "TailscaleIPs": ["192.0.2.41"]}
    document = {"Self": {"HostName": "hub", "DNSName": f"hub.{TAILNET}.", "OS": "linux", "Online": True, "UserID": 1,
                         "TailscaleIPs": ["192.0.2.10"]}, "Peer": peers, "User": {"1": {"LoginName": VIEWER}}}
    return types.SimpleNamespace(returncode=0, stdout=json.dumps(document), stderr="")


def demo_spec():
    spec = default_spec()
    home = spec["pages"][0]["widgets"]
    # Two charts beside each other under the alerts, and the health checks under the node cards.
    home[4:4] = [{"type": "metric-chart", "title": "GPU box CPU, 7 days", "node": "gpu", "metric": "cpuPercent", "range": "7d", "width": "half"},
                 {"type": "metric-chart", "title": "NAS disk, 30 days", "node": "nas", "metric": "diskPercent", "range": "30d", "width": "half"}]
    home.insert(7, {"type": "http-check", "title": "Health checks", "checks": [
        {"label": "Jellyfin", "url": "http://media:8096/health"},
        {"label": "Downloader", "url": "http://media:8080/"},
        {"label": "Website", "url": "https://vps/"},
        {"label": "Postgres", "url": "tcp://vps:5432"}]})
    return spec


def age_history(app, now):
    """Make some things old, so the Quiet and Sunset tags and the service ages have something to show."""
    store, day = app.store, 86400
    with store.connection(True) as db:
        for name, days in (("Zigbee sensors", 120), ("Personal website", 40)):
            stamp = iso(now - days * day)
            for (ident, document) in db.execute("SELECT id, document FROM projects").fetchall():
                project = json.loads(document)
                if project["name"] != name:
                    continue
                db.execute("UPDATE projects SET document=? WHERE id=?", (json.dumps({**project, "createdAt": stamp, "updatedAt": stamp}), ident))
                db.execute("UPDATE activity SET created_at=? WHERE project_id=?", (stamp, ident))
                for (task_id, task_doc) in db.execute("SELECT id, document FROM tasks WHERE project_id=?", (ident,)).fetchall():
                    db.execute("UPDATE tasks SET document=? WHERE id=?", (json.dumps({**json.loads(task_doc), "createdAt": stamp, "updatedAt": stamp}), task_id))
    # What the hub "saw" before the demo started: services tracked for 35 days, a backup that last ran 100 days ago.
    first = now - 35 * day
    rows = []
    for node_id, *_rest, services in NODES:
        for label, state in services:
            running = state == "active"
            since = now - 2 * day if state == "failed" else first
            last_running = since if state == "failed" else (now - 100 * day if label == "Restic backup" else (first if running else None))
            rows.append(("service", node_id, label, state, now - 200 * day if label == "Restic backup" else first, since, last_running, now))
    with store.connection(True) as db:
        db.executemany("INSERT OR REPLACE INTO observed VALUES (?,?,?,?,?,?,?,?)", rows)
    for kind, node_id, name, state, first_seen, since, running, seen in rows:
        app.lifecycle.cache[(kind, node_id, name)] = {"state": state, "first": first_seen, "since": since, "running": running, "seen": seen}


def seed(app, now):
    store = app.store
    for fields, tasks in PROJECTS:
        project = store.create_project(fields, author=VIEWER)
        for title, status, priority in tasks:
            store.create_task({"projectId": project["id"], "title": title, "status": status, "priority": priority})
    first = store.projects()[0]["id"]
    store.add_note({"projectId": first, "text": "Restore of the 2023 album worked; 41 GB in 12 minutes."})
    store.add_note({"projectId": first, "kind": "handoff", "text": "Added the offsite copy to the nightly job; the first upload is running.\n"
                    "Works: local snapshots, retention dry run.\nUnverified: offsite restore.\nNext: restore one album from the offsite bucket."},
                   author="claude-code")
    # Coding agents in each state, as their hooks would report them (agent_sessions.py).
    projects = {p["name"]: p["id"] for p in store.projects()}
    agents = [
        ("needs-you", "claude", "gpu", "a1f3c9", "/home/demo/code/llm-lab", "Local LLM experiments",
         "Allow Bash: nvidia-smi --query-gpu=memory.used --format=csv?", 4 * 60),
        ("finished", "codex", "nas", "b72d10", "/home/demo/code/photo-backup", "Family photo backup",
         "The offsite copy now runs nightly; the restore test is the next step.", 12 * 60),
        ("working", "claude", "media", "c09e44", "/home/demo/code/media-stack", "Media server", "", 2 * 60),
        ("idle", "claude", "vps", "d5512a", "/home/demo/code/site", "Personal website", "", 40 * 60),
        ("working", "codex", "pi", "e88f02", "/home/demo/code/zigbee", None, "", 26 * 60),
        ("background", "claude", "gpu", "f31b7c", "/home/demo/code/llm-lab", "Local LLM experiments",
         "The 8-bit evaluation is running in the background; I'll compare it with the baseline when it ends.", 18 * 60),
    ]
    event = {"needs-you": "permission", "finished": "stop", "working": "prompt", "idle": "session_start", "background": "background"}
    stats = {
        "a1f3c9": {"model": "claude-opus-5-5", "effort": "high", "branch": "quantize-8bit", "changedFiles": 4, "contextTokens": 142000, "tools": 61, "lastTool": "Bash"},
        "b72d10": {"model": "gpt-6.2-sol", "branch": "main", "contextTokens": 118000, "contextWindow": 475000, "tokensUsed": 2400000, "tools": 88, "lastTool": "apply_patch"},
        "c09e44": {"model": "claude-sonnet-5-5", "branch": "jellyfin-hw", "changedFiles": 2, "contextTokens": 63000, "tools": 23, "lastTool": "Edit"},
        "d5512a": {"model": "claude-haiku-5-5", "branch": "main", "contextTokens": 9000, "tools": 3, "lastTool": "Read"},
        "f31b7c": {"model": "claude-opus-5-5", "effort": "medium", "branch": "eval-8bit", "contextTokens": 88000, "tools": 34, "lastTool": "Bash",
                   "backgroundTasks": 1},
        "e88f02": {"model": "gpt-6.1-sol", "branch": "pairing", "contextTokens": 301000, "contextWindow": 475000, "tools": 140, "lastTool": "shell"},
    }
    # Each session's last hour as (state, minutes ago it began), oldest first.
    history = {
        "a1f3c9": [("idle", 70), ("working", 52), ("finished", 38), ("working", 31), ("needs-you", 4)],
        "b72d10": [("working", 58), ("needs-you", 41), ("working", 39), ("finished", 12)],
        "c09e44": [("finished", 75), ("working", 2)],
        "d5512a": [("working", 64), ("finished", 47), ("idle", 40)],
        "e88f02": [("working", 50), ("needs-you", 35), ("working", 33)],
        "f31b7c": [("working", 29), ("background", 18)],
    }
    DEMO_TOOLS = {"a1f3c9": ["Bash", "Read", "Edit", "Grep"], "b72d10": ["shell", "apply_patch", "read_file"], "c09e44": ["Read", "Edit", "Bash"],
                  "d5512a": ["Read", "Edit", "Write"], "e88f02": ["shell", "apply_patch", "update_plan"],
                  "f31b7c": ["Read", "Edit", "Bash"]}
    EARLIER = {("a1f3c9", 2): "Quantized the 7B model to 8 bits; perplexity rose 0.3.", ("b72d10", 1): "Allow shell: rclone ls offsite:photos?",
               ("c09e44", 0): "Hardware transcoding is on; the test file plays at 4x.", ("d5512a", 1): "Updated the about page and the RSS feed.",
               ("e88f02", 1): "Allow shell: zigbee2mqtt restart?"}
    turns = {"a1f3c9": (6, 31 * 60), "b72d10": (9, 39 * 60), "c09e44": (3, 2 * 60), "d5512a": (2, None), "e88f02": (14, 33 * 60), "f31b7c": (1, 29 * 60)}
    for state, tool, host, session, cwd, project, detail, age in agents:
        ident = f"{host}:{tool}:{session}"
        app.agents.report(event[state], tool=tool, host=host, session=session, cwd=cwd, project_id=projects.get(project), detail=detail,
                          author=VIEWER, stats=stats[session])
        count, turn_age = turns[session]
        with store.connection(True) as db:
            db.execute("UPDATE agent_sessions SET state_since=?, updated_at=?, started_at=?, turns=?, turn_started=?, last_turn_seconds=? WHERE id=?",
                       (now - age, now - (age if state != "working" else 40), now - 80 * 60, count,
                        now - turn_age if turn_age else None, 14 * 60 + 5, ident))
            db.execute("DELETE FROM agent_events WHERE session_id=?", (ident,))
            marks, turn, tools = [], max(1, count - 3), max(0, stats[session]["tools"] - 30)
            for index, (s, m) in enumerate(history[session]):
                turn += s == "working" and index > 0 and history[session][index - 1][0] != "needs-you"
                names = DEMO_TOOLS[session][: 2 + index % 3] if s == "working" else None
                said = detail if index + 1 == len(history[session]) else EARLIER.get((session, index))
                marks.append((ident, s, now - m * 60, said if s in ("needs-you", "finished") else None, turn if s != "idle" else None,
                              tools, json.dumps(names) if names else None))
                tools += 9 if s == "working" else 0
            db.executemany("INSERT INTO agent_events (session_id, state, at, detail, turn, tools, tool_names) VALUES (?,?,?,?,?,?,?)", marks)
    # History: a day at poll resolution and 30 days of hourly averages, so every chart range has data.
    with store.connection(True) as db:
        for node in NODES:
            ident, _, octet, cpu, memory, disk = node[:6]
            for step in range(0, 86400, 60):
                at = now - 86400 + step
                r = reading(node, at)
                point = {"cpuPercent": r["cpu"]["total"], "memoryPercent": r["mem"]["percent"], "diskPercent": disk,
                         "temperatureC": r["sensors"][0]["value"], "throttleEvents": 15 if ident == "gpu" and step % 600 < 300 else 0,
                         "networkRxBytesPerSec": r["network"][0]["bytes_recv_rate_per_sec"],
                         "networkTxBytesPerSec": r["network"][0]["bytes_sent_rate_per_sec"], "at": iso(at)}
                if ident == "gpu":
                    point.update(gpuPercent=demo_gpu_percent(at), gpuTemperatureC=round(55 + demo_gpu_percent(at) / 4, 1), gpuMemoryPercent=75.8)
                db.execute("INSERT OR REPLACE INTO history VALUES (?,?,?)", (ident, at, json.dumps(point)))
            for hours in range(30 * 24, 0, -1):
                at = math.floor((now - hours * HOUR) / HOUR) * HOUR
                growth = disk - (hours / (30 * 24)) * 6 if ident == "nas" else disk
                point = {"cpuPercent": round(min(97, max(1, cpu + wave(octet, at, 40000, cpu * 0.3))), 1), "memoryPercent": memory,
                         "diskPercent": round(growth, 1), "networkRxBytesPerSec": 2_000_000, "networkTxBytesPerSec": 500_000, "at": iso(at)}
                db.execute("INSERT OR REPLACE INTO history_hourly VALUES (?,?,?)", (ident, at, json.dumps(point)))
    age_history(app, now)
    proposal = app.dashboard.propose(demo_spec(), note="Demo layout", author=VIEWER)
    app.dashboard.apply(proposal["id"])
    # The service catalog: three approved cards and one waiting for approval.
    projects = {p["name"]: p["id"] for p in store.projects()}
    places, hosts = [n[0] for n in NODES], app._check_hosts()
    for card, project, author in CATALOG:
        published = app.catalog.propose_publish({**card, "project": projects[project]}, note="Built it", author=author,
                                                places=places, check_hosts=hosts)
        app.catalog.approve(published["id"], approver=VIEWER)
    app.catalog.propose_publish({**PENDING_CARD, "project": projects["Personal website"]}, note="New deploy command",
                                author="claude-code", places=places, check_hosts=hosts)


def write_demo_config(state, registry_doc, port):
    """A real config file in the demo's folder, so the Settings page (and its saves) work."""
    (state / "nodes.json").write_text(json.dumps(registry_doc))
    key = state / "ssh" / "labmon_ed25519"
    key.parent.mkdir(mode=0o700, exist_ok=True)
    key.write_text("demo key: not a real private key\n")
    key.with_suffix(".pub").write_text(DEMO_HOST_KEY + "\n")
    config = state / "config.json"
    config.write_text(json.dumps({"tailnet_domain": TAILNET, "hub_node": "hub", "bind": "127.0.0.1", "port": port, "state_dir": str(state),
                                  "node_user": "labmon", "registry": "nodes.json", "poll_seconds": 5, "check_hosts": ["media", "vps"],
                                  "access": {"users": {VIEWER: "write"}}, "ssh_key": str(key)}, indent=2))
    config.chmod(0o600)
    return config


def main(argv=None):
    parser = argparse.ArgumentParser(prog="labmon demo", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--bind", default="127.0.0.1", help="address to listen on (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8190)
    parser.add_argument("--hostname", help="also accept this host name in the address bar")
    args = parser.parse_args(argv)
    random.seed(7)
    with tempfile.TemporaryDirectory(prefix="labmon-demo-") as state:
        doc = registry()
        node_config = build_node_config(doc, TAILNET, 61208)
        devices = TailnetDevices("tailscale", lambda: {f"192.0.2.{n[2]}" for n in NODES}, runner=status_runner)
        config = write_demo_config(Path(state), doc, args.port)
        server = make_server(args.bind, args.port, Path(state), fetcher=fetcher, node_config=node_config, hub_hostname=args.hostname,
                             hub_node="hub", poll_seconds=5, access=AccessPolicy(((VIEWER, "write"),)),
                             identify=lambda address: Identity(VIEWER, "Demo user", "laptop"),
                             tailnet_domain=TAILNET, check_hosts=("media", "vps"), prober=prober, tailnet=devices, ssh_reader=ssh_reader,
                             config_path=config)
        seed(server.app, time.time())
        host = args.hostname or args.bind
        print(f"LabMon demo on http://{host}:{server.server_address[1]}/  (made-up data; Ctrl-C to stop)", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.app.collector.stop()
            server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
