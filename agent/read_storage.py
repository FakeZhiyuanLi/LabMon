#!/usr/bin/env python3
"""Report storage health for the LabMon hub: ZFS pools, Linux RAID arrays, drive temperatures and (opt-in) SMART.

Glances runs this as its ``[amp_storage]`` command (SSH nodes run it inside
``read_node.py``). It prints the hub's "Storage" lines::

    checked_at|2026-01-01T00:00:00+00:00
    pool|zfs|<name>|<health>|<state>          (from ``zpool list``, else /proc/spl/kstat/zfs/<pool>/state)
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
/proc and /sys and runs ``zpool list`` and ``smartctl -H`` with fixed
arguments, never through a shell. A tool that is missing or refused gives
no line or "unknown", never an error. Python 3.9+ standard library only.
"""
import argparse
import datetime as dt
import json
import os
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from read_services import CONFIG_ENV, DEFAULT_CONFIG, find_command, run  # noqa: E402

MAX_POOLS = 32
MAX_DRIVES = 32
FIELD = re.compile(r"[|\r\n]")
ZPOOL_COMMANDS = ("/usr/sbin/zpool", "/sbin/zpool", "/usr/local/sbin/zpool", "/usr/bin/zpool")
# Physical drives: SATA/SAS/USB (sd), NVMe namespaces. Virtual disks (vd, xvd), loop, RAM and device-mapper
# devices have no health of their own.
DRIVE = re.compile(r"^(sd[a-z]{1,3}|nvme\d+n\d+)$")
ZFS_HEALTH = {"ONLINE": "ok", "DEGRADED": "degraded", "OFFLINE": "degraded", "REMOVED": "degraded",
              "FAULTED": "failed", "UNAVAIL": "failed", "SUSPENDED": "failed"}


def clean(value, limit=120):
    return FIELD.sub(" ", str(value)).strip()[:limit]


def options(config_path):
    try:
        document = json.loads(Path(config_path).expanduser().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    storage = document.get("storage") if isinstance(document, dict) else None
    return {"smart": storage.get("smart") is True} if isinstance(storage, dict) else {}


def zfs_pools(runner=subprocess.run, proc=Path("/proc")):
    """[(name, health, state)] from ``zpool list``, else from the kernel's per-pool state files; [] without ZFS."""
    zpool = next((path for path in ZPOOL_COMMANDS if os.access(path, os.X_OK)), None) or find_command("zpool")
    result = run([zpool, "list", "-H", "-o", "name,health"], runner) if zpool else None
    if result is None or result.returncode != 0:
        return kstat_pools(proc)
    found = []
    for line in result.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) == 2 and parts[0]:
            state = parts[1].strip().upper()
            found.append((parts[0], ZFS_HEALTH.get(state, "unknown"), state))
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


def smart_health(name, runner=subprocess.run, smartctl=None):
    """passed, failed or unknown from ``smartctl -H -j -n standby /dev/<name>``."""
    smartctl = smartctl or find_command("smartctl")
    result = run([smartctl, "-H", "-j", "-n", "standby", "/dev/" + name], runner) if smartctl else None
    try:
        document = json.loads(result.stdout) if result is not None else None
    except ValueError:
        document = None
    status = document.get("smart_status") if isinstance(document, dict) else None
    passed = status.get("passed") if isinstance(status, dict) else None
    return "passed" if passed is True else "failed" if passed is False else "unknown"


def drives(sys_root=Path("/sys"), smart=False, runner=subprocess.run):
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
        health = smart_health(block.name, runner, smartctl) if smart else ""
        if temperature is None and not smart:
            continue
        found.append((block.name, model, health, temperature))
        if len(found) >= MAX_DRIVES:
            break
    return found


def collect(config_path, runner=None, proc=Path("/proc"), sys_root=Path("/sys")):
    runner = runner or subprocess.run
    opts = options(config_path)
    lines = [f"checked_at|{dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')}"]
    pools = [("zfs", *pool) for pool in zfs_pools(runner, proc)]
    try:
        pools += [("md", *array) for array in md_arrays((proc / "mdstat").read_text())]
    except OSError:
        pass
    lines += [f"pool|{kind}|{clean(name, 80)}|{health}|{clean(detail)}" for kind, name, health, detail in pools[:MAX_POOLS]]
    for name, model, health, temperature in drives(sys_root, opts.get("smart", False), runner):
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
