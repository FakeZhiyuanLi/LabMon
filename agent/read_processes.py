#!/usr/bin/env python3
"""Report what uses this machine's CPU and memory, for the LabMon hub's process view.

Glances runs this as its ``[amp_processes]`` command (SSH nodes run it inside
``read_node.py``). It prints::

    checked_at|2026-01-01T00:00:00+00:00
    total|<number of processes>
    proc|<pid>|<name>|<user>|<cpu %>|<memory %>|<resident bytes>|<threads>|<state>

for the busiest processes by CPU and by memory. CPU is per core, as in top
and htop (200% is two full cores). Only the program name is reported, never
its arguments: command lines often hold passwords and tokens. Linux reads
/proc (BusyBox systems included); macOS runs ``ps`` with fixed arguments.
Read-only, Python 3.9+ standard library only.
"""
import argparse
import datetime as dt
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import time

TOP = 60  # by CPU and by memory; together at most 2 * TOP rows
SAMPLE_SECONDS = 0.5
FIELD = re.compile(r"[|\r\n]")


def clean(value, limit=64):
    return FIELD.sub(" ", str(value)).strip()[:limit]


def program(name):
    """The program's name only. Servers often rewrite it to show status ("postgres: user db 10.0.0.5 idle",
    "sshd-session: alice [priv]"); everything after the first ": " is dropped, and so are any arguments."""
    return without_arguments(name.split(": ", 1)[0].strip())

# A program that rewrites its title (setproctitle, Node's process.title, Chromium, nginx, sshd) puts its whole command
# line in argv[0]: "nginx -g daemon on;", "sync.py --token=...". Everything from the first word that looks like an
# argument is dropped: an option (-x, --x), anything with "=", a URL or user@host, or a path. Plain words stay, so
# macOS names such as "Brave Browser Helper (Renderer)" are kept whole.
ARGUMENT = re.compile(r"^(?:-|\S*=|\S*://|\S*@|/)")


def without_arguments(name):
    words = str(name).split()
    for index, word in enumerate(words[1:], 1):
        if ARGUMENT.match(word):
            return " ".join(words[:index])
    return " ".join(words)



def _users():
    names = {}

    def name(uid):
        if uid not in names:
            try:
                import pwd
                names[uid] = pwd.getpwuid(uid).pw_name
            except (KeyError, ImportError):
                names[uid] = str(uid)
        return names[uid]
    return name


def _linux_snapshot(proc):
    """{pid: (ticks, name, uid, rss pages, threads, state)} from /proc."""
    found = {}
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            stat = (entry / "stat").read_text()
            # "pid (comm) state ..." where comm may contain spaces and parentheses
            comm = stat[stat.index("(") + 1:stat.rindex(")")]
            fields = stat[stat.rindex(")") + 2:].split()
            ticks = int(fields[11]) + int(fields[12])  # utime + stime
            threads, rss = int(fields[17]), int(fields[21])
            uid = entry.stat().st_uid
            argv0 = (entry / "cmdline").read_bytes().split(b"\0", 1)[0].decode("utf-8", "replace")
            # A rewritten title holds the whole command line in argv[0]: keep only its first word, unless that
            # is a real path with a space in it.
            if " " in argv0 and not os.path.exists(argv0):
                argv0 = argv0.split(": ", 1)[0].split(None, 1)[0].rstrip(":")
            # The program, not its arguments: the base name of argv[0], or the kernel's name for kernel threads.
            name = os.path.basename(argv0) if argv0 and not argv0.startswith("-") else comm
            found[int(entry.name)] = (ticks, name or comm, uid, rss, threads, fields[0])
        except (OSError, ValueError, IndexError):
            continue  # the process ended while we looked
    return found


def linux_processes(proc=Path("/proc"), sleep=time.sleep, interval=SAMPLE_SECONDS):
    hz = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
    page = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096
    total_kb = next((int(line.split()[1]) for line in (proc / "meminfo").read_text().splitlines() if line.startswith("MemTotal:")), 0)
    before, started = _linux_snapshot(proc), time.monotonic()
    sleep(interval)
    after, elapsed = _linux_snapshot(proc), max(time.monotonic() - started, 0.01)
    user = _users()
    rows = []
    for pid, (ticks, name, uid, rss, threads, state) in after.items():
        cpu = max(0, ticks - before[pid][0]) * 100 / hz / elapsed if pid in before else 0.0
        memory = rss * page
        rows.append((pid, name, user(uid), round(cpu, 1), round(memory * 100 / (total_kb * 1024), 2) if total_kb else 0, memory, threads, state))
    return rows


def macos_processes(runner=subprocess.run):
    """``ps`` on macOS: %cpu there is a short decaying average, close to what Activity Monitor shows."""
    try:
        result = runner(["/bin/ps", "-axo", "pid=,user=,pcpu=,pmem=,rss=,state=,comm="], capture_output=True, text=True, timeout=8, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return []
    rows = []
    for line in result.stdout.splitlines():
        parts = line.split(None, 6)
        if len(parts) < 7:
            continue
        try:
            pid, cpu, mem, rss = int(parts[0]), float(parts[2]), float(parts[3]), int(parts[4]) * 1024
        except ValueError:
            continue
        # comm is the executable path on macOS; keep only its name.
        rows.append((pid, os.path.basename(parts[6].strip()) or parts[6].strip(), parts[1], cpu, mem, rss, 0, parts[5][:1]))
    return rows


def busiest(rows, top=TOP):
    by_cpu = sorted(rows, key=lambda r: -r[3])[:top]
    by_memory = sorted(rows, key=lambda r: -r[5])[:top]
    seen, picked = set(), []
    for row in by_cpu + by_memory:
        if row[0] not in seen:
            seen.add(row[0])
            picked.append(row)
    return picked


def collect(runner=subprocess.run, proc=Path("/proc"), sleep=time.sleep):
    rows = macos_processes(runner) if platform.system() == "Darwin" else linux_processes(proc, sleep) if (proc / "stat").exists() else []
    lines = [f"checked_at|{dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')}", f"total|{len(rows)}"]
    lines += [f"proc|{pid}|{clean(program(name))}|{clean(user, 32)}|{cpu}|{mem}|{rss}|{threads}|{clean(state, 4)}"
              for pid, name, user, cpu, mem, rss, threads, state in busiest(rows)]
    return "\n".join(lines) + "\n"


def main(argv=None):
    argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter).parse_args(argv)
    sys.stdout.write(collect())
    return 0


if __name__ == "__main__":
    sys.exit(main())
