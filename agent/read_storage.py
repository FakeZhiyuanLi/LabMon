#!/usr/bin/env python3
"""Report storage health for the LabMon hub: ZFS pools, Linux RAID arrays, drive temperatures and (opt-in) SMART.

Glances runs this as its ``[amp_storage]`` command (SSH nodes run it inside
``read_node.py``). It prints the hub's "Storage" lines::

    checked_at|2026-01-01T00:00:00+00:00
    pool|zfs|<name>|<health>|<state>          (from ``zpool list`` and ``zpool status -x``, else
                                               /proc/spl/kstat/zfs/<pool>/state)
    pool|md|<name>|<health>|<level and state>  (from /proc/mdstat)
    drive|<device>|<model>|<smart>|<celsius>   (a drive with a temperature sensor, or every drive with SMART on)

``health`` is ok, degraded, failed or unknown. ``smart`` is passed, failed,
unknown (smartctl could not tell, for example without root or while the
drive sleeps) or empty (not checked). Drive temperatures come from the
kernel's ``drivetemp`` (SATA) and ``nvme`` hwmon sensors.

SMART needs root on most systems and asks the drive itself, so it is checked
only when the node's services.json says so::

    "storage": {"smart": true}

``smartctl -n standby`` never wakes a sleeping drive. Read-only: it reads
/proc and /sys and runs ``zpool list``, ``zpool status -x`` and ``smartctl -H``
with fixed arguments, never through a shell. A tool that is missing or
refused gives no line or "unknown", never an error. All commands together
get a few seconds (``BUDGET_SECONDS``, or less on an SSH node when the other
readers took long); a drive not checked in time shows as unknown, and a
command stuck on a hung drive or pool is left behind, not waited for. Such a
command is remembered (a pid file in a private folder in ~/.cache, else in the
temp folder; not in $XDG_RUNTIME_DIR, which goes when an SSH session ends),
and is not started again while the stuck one is still there: a suspended pool
leaves one stuck ``zpool``, not one per refresh, so the collector does not run
out of processes. Python 3.9+ standard library only.
"""
import argparse
import datetime as dt
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from read_services import CONFIG_ENV, DEFAULT_CONFIG, find_command  # noqa: E402

MAX_POOLS = 32
MAX_DRIVES = 32
COMMAND_TIMEOUT = 3
# Every command together (zpool, and smartctl once per drive): the SSH reader has 10 seconds for everything.
BUDGET_SECONDS = 5
FIELD = re.compile(r"[|\r\n]")
ZPOOL_COMMANDS = ("/usr/sbin/zpool", "/sbin/zpool", "/usr/local/sbin/zpool", "/usr/bin/zpool")
# Physical drives: SATA/SAS/USB (sd), NVMe namespaces. Virtual disks (vd, xvd), loop, RAM and device-mapper
# devices have no health of their own.
DRIVE = re.compile(r"^(sd[a-z]{1,3}|nvme\d+n\d+)$")
ZFS_HEALTH = {"ONLINE": "ok", "DEGRADED": "degraded", "OFFLINE": "degraded", "REMOVED": "degraded",
              "FAULTED": "failed", "UNAVAIL": "failed", "SUSPENDED": "failed"}


def clean(value, limit=120):
    return FIELD.sub(" ", str(value)).strip()[:limit]


def bounded_run(argv, timeout=None, check=False, **kwargs):
    """subprocess.run, except that a command still running at its timeout is killed and not waited for: one stuck
    on a hung drive or a suspended pool (uninterruptible sleep) cannot be reaped, and waiting would hang the reader."""
    process = subprocess.Popen(argv, **kwargs)
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as error:
        process.kill()
        try:
            process.wait(timeout=0.5)  # reaped if it dies; left behind if it cannot
        except subprocess.TimeoutExpired:
            error.stuck_pid = process.pid  # run() remembers it, so the next run does not start another
        for pipe in (process.stdout, process.stderr):
            if pipe:
                pipe.close()
        raise
    return subprocess.CompletedProcess(argv, process.returncode, stdout, stderr)


def _cache_home():
    try:
        return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    except (KeyError, RuntimeError):  # no home
        return None


def _private_folder(folder, uid, parents=False):
    """``folder``, made if needed, when it is this user's own and private; else None."""
    try:
        if parents:
            folder.parent.mkdir(parents=True, exist_ok=True)
        folder.mkdir(mode=0o700, exist_ok=True)
        info = os.lstat(folder)
    except OSError:
        return None
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or info.st_mode & 0o077:
        return None  # someone else's, or a link: do not read or write pid files there
    return folder


def stuck_dir():
    """Where stuck commands are remembered: a private folder of this user's that outlives an SSH session (so not
    $XDG_RUNTIME_DIR, removed when the last session ends without linger), or None when there is none to trust."""
    getuid = getattr(os, "getuid", None)
    if getuid is None:
        return None
    uid, cache = getuid(), _cache_home()
    if cache is not None and cache.is_absolute():
        folder = _private_folder(cache / "labmon-storage", uid, parents=True)
        if folder is not None or (cache / "labmon-storage").exists():
            return folder  # a folder there that is not private is refused, not passed over
    return _private_folder(Path(tempfile.gettempdir()) / f"labmon-storage-{uid}", uid)


def _alive(pid, name):
    """Whether the process is still there and is still the command that got stuck (not a reused pid)."""
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError, OverflowError):
        return False
    try:
        return name.encode() in Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return True  # no /proc (BSD, macOS): the pid alone


def still_stuck(key):
    """True while the command remembered under ``key`` (see remember_stuck) has not ended."""
    folder = stuck_dir()
    path = folder / f"{key}.pid" if folder else None
    try:
        pid, name = path.read_text().split("|", 1) if path else ("", "")
        pid = int(pid)
    except (OSError, ValueError):
        return False
    if _alive(pid, name.strip()):
        return True
    try:
        path.unlink()
    except OSError:
        pass
    return False


def remember_stuck(key, pid, command):
    folder = stuck_dir()
    if folder:
        try:
            (folder / f"{key}.pid").write_text(f"{pid}|{Path(command).name}\n")
        except OSError:
            pass


def run(argv, runner, deadline=None, key=None):
    """The command's result, or None when it is missing, fails to start, or does not finish in time. With ``key``,
    a run whose command is still stuck from an earlier time is skipped (None) instead of starting another one."""
    timeout = COMMAND_TIMEOUT if deadline is None else min(COMMAND_TIMEOUT, deadline - time.monotonic())
    if timeout < 0.5:
        return None
    if key and still_stuck(key):
        return None
    try:
        return runner(argv, text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                      timeout=timeout, check=False)
    except subprocess.TimeoutExpired as error:
        if key and getattr(error, "stuck_pid", None):
            remember_stuck(key, error.stuck_pid, argv[0])
        return None
    except OSError:
        return None


def options(config_path):
    try:
        document = json.loads(Path(config_path).expanduser().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    storage = document.get("storage") if isinstance(document, dict) else None
    return {"smart": storage.get("smart") is True} if isinstance(storage, dict) else {}


def zfs_pools(runner=bounded_run, proc=Path("/proc"), deadline=None):
    """[(name, health, state)] from ``zpool list``, else from the kernel's per-pool state files; [] without ZFS.

    An online pool with errors (data corruption, or a device with read, write or checksum errors) is degraded:
    ``zpool status -x`` lists it, and its errors are shown with its state.
    """
    zpool = next((path for path in ZPOOL_COMMANDS if os.access(path, os.X_OK)), None) or find_command("zpool")
    result = run([zpool, "list", "-H", "-o", "name,health"], runner, deadline, "zpool-list") if zpool else None
    if result is None or result.returncode != 0:
        return kstat_pools(proc)
    found = []
    for line in result.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) == 2 and parts[0]:
            state = parts[1].strip().upper()
            found.append((parts[0], ZFS_HEALTH.get(state, "unknown"), state))
    if any(health == "ok" for _, health, _ in found):
        status = run([zpool, "status", "-x"], runner, deadline, "zpool-status")
        errors = pool_errors(status.stdout if status is not None and status.returncode == 0 else "")
        found = [(name, "degraded", f"{state}, {errors[name]}") if health == "ok" and name in errors else (name, health, state)
                 for name, health, state in found]
    return found


def pool_errors(text):
    """{pool: its errors} for each pool ``zpool status -x`` lists with read, write, checksum or data errors.

    Other reasons it lists a pool (a non-native block size, say) are not errors and are left out.
    """
    pools, name = {}, None
    for line in text.splitlines():
        field = re.match(r"^\s*(pool|status|errors):\s*(.*)$", line)
        if not field:
            continue
        if field[1] == "pool":
            name = field[2].strip()
            pools[name] = {"status": "", "errors": ""}
        elif name:
            pools[name][field[1]] = field[2].strip()
    found = {}
    for name, fields in pools.items():
        if fields["errors"] and not fields["errors"].startswith("No known data errors"):
            found[name] = fields["errors"][:100]
        elif "error" in fields["status"].lower():
            found[name] = re.split(r"(?<=\.)\s", fields["status"], 1)[0][:100]  # its first sentence
    return found


def kstat_pools(proc=Path("/proc")):
    """The same from /proc/spl/kstat/zfs/<pool>/state (OpenZFS 0.8+ on Linux), for when ``zpool`` is missing or refused."""
    found = []
    try:
        folders = sorted((proc / "spl/kstat/zfs").iterdir(), key=lambda path: path.name)
    except OSError:
        return []
    for folder in folders:
        try:
            state = (folder / "state").read_text().strip().upper()
        except OSError:
            continue  # arcstats and the other module-wide statistics are files, not pools
        found.append((folder.name, ZFS_HEALTH.get(state, "unknown"), state or "?"))
    return found


def md_arrays(text):
    """[(name, health, detail)] for each Linux software RAID array in /proc/mdstat.

    An array with a missing or failed member ("[U_]", "(F)") is degraded, also while it rebuilds. An inactive array
    is often only a leftover spare's metadata, so it is reported as unknown rather than failed.
    """
    found, current = [], None
    for line in text.splitlines():
        head = re.match(r"^(md[\w-]+)\s*:\s*(\w+)\s*(.*)$", line)
        if head:
            words = [w for w in head[3].split() if not w.startswith("(")]
            level = words[0] if words and not re.search(r"\[\d+\]", words[0]) else ""
            current = {"name": head[1], "active": head[2] == "active", "level": level,
                       "failed": "(F)" in head[3], "members": "", "progress": ""}
            found.append(current)
            continue
        if current is None:
            continue
        members = re.search(r"\[(\d+)/(\d+)\]\s*\[([U_]+)\]", line)
        if members:
            current["members"] = f"[{members[1]}/{members[2]}] [{members[3]}]"
            current["missing"] = "_" in members[3]
        progress = re.search(r"\b(recovery|resync|reshape|check|repair)\s*=\s*([\d.]+%)", line)
        if progress:
            current["progress"] = f"{'rebuilding' if progress[1] == 'recovery' else progress[1]} {progress[2]}"
    rows = []
    for array in found:
        if not array["active"]:
            health = "unknown"
        elif array["failed"] or array.get("missing"):
            health = "degraded"
        else:
            health = "ok"
        detail = " ".join(part for part in (array["level"], array["members"], array["progress"],
                                            "" if array["active"] else "inactive") if part)
        rows.append((array["name"], health, detail))
    return rows


def drive_temperature(device):
    """Celsius from the drive's hwmon sensor (drivetemp for SATA, nvme for NVMe), or None."""
    patterns = ("hwmon/hwmon*/temp1_input", "hwmon[0-9]*/temp1_input", "device/hwmon/hwmon*/temp1_input")
    for pattern in patterns:
        for sensor in sorted(device.glob(pattern)):
            try:
                if (sensor.parent / "name").read_text().strip() not in {"drivetemp", "nvme"}:
                    continue
                value = int(sensor.read_text().strip()) / 1000
            except (OSError, ValueError):
                continue
            if -20 < value < 150:
                return round(value, 1)
    return None


def smart_health(name, runner=bounded_run, smartctl=None, deadline=None):
    """passed, failed or unknown from ``smartctl -H -j -n standby /dev/<name>``."""
    smartctl = smartctl or find_command("smartctl")
    result = run([smartctl, "-H", "-j", "-n", "standby", "/dev/" + name], runner, deadline, "smartctl-" + name) if smartctl else None
    try:
        document = json.loads(result.stdout) if result is not None else None
    except ValueError:
        document = None
    status = document.get("smart_status") if isinstance(document, dict) else None
    passed = status.get("passed") if isinstance(status, dict) else None
    return "passed" if passed is True else "failed" if passed is False else "unknown"


def drives(sys_root=Path("/sys"), smart=False, runner=bounded_run, deadline=None):
    """[(device, model, smart, celsius)] for the physical drives that have something to report."""
    found = []
    try:
        blocks = sorted((sys_root / "block").iterdir(), key=lambda path: path.name)
    except OSError:
        return []
    smartctl = find_command("smartctl") if smart else None
    for block in blocks:
        device = block / "device"
        if not DRIVE.match(block.name) or not device.exists():
            continue
        try:
            model = (device / "model").read_text().strip()
        except OSError:
            model = ""
        temperature = drive_temperature(device)
        health = smart_health(block.name, runner, smartctl, deadline) if smart else ""  # unknown once out of time
        if temperature is None and not smart:
            continue
        found.append((block.name, model, health, temperature))
        if len(found) >= MAX_DRIVES:
            break
    return found


def collect(config_path, runner=None, proc=Path("/proc"), sys_root=Path("/sys"), budget=None):
    """The Storage lines. ``budget``: seconds left for commands, when less than BUDGET_SECONDS (an SSH node's reader
    has one deadline for everything)."""
    runner = runner or bounded_run
    deadline = time.monotonic() + (BUDGET_SECONDS if budget is None else max(0.0, min(BUDGET_SECONDS, budget)))
    opts = options(config_path)
    lines = [f"checked_at|{dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')}"]
    pools = [("zfs", *pool) for pool in zfs_pools(runner, proc, deadline)]
    try:
        pools += [("md", *array) for array in md_arrays((proc / "mdstat").read_text())]
    except OSError:
        pass
    lines += [f"pool|{kind}|{clean(name, 80)}|{health}|{clean(detail)}" for kind, name, health, detail in pools[:MAX_POOLS]]
    for name, model, health, temperature in drives(sys_root, opts.get("smart", False), runner, deadline):
        lines.append(f"drive|{name}|{clean(model, 60)}|{health}|{'' if temperature is None else temperature}")
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", default=os.environ.get(CONFIG_ENV, str(DEFAULT_CONFIG)))
    args = parser.parse_args(argv)
    sys.stdout.write(collect(args.config))
    return 0


if __name__ == "__main__":
    sys.exit(main())
