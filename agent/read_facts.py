#!/usr/bin/env python3
"""Report thermal throttling, CPU clocks, GPUs and (if you opt in) logins for the LabMon hub.

Glances runs this as its ``[amp_facts]`` command (SSH nodes run it inside
``read_node.py``). It prints the hub's "Facts" lines::

    checked_at|2026-01-01T00:00:00+00:00
    throttle|<cumulative throttle events>|<source>|<cumulative throttled milliseconds>
    freq|<current MHz>|<maximum MHz>
    speedlimit|<percent>                         (macOS: the CPU speed limit)
    temp|<celsius>|<label>                        (macOS on Apple Silicon: the hottest CPU die sensor)
    pi|<get_throttled bits>                      (Raspberry Pi: under-voltage and throttling, now and since boot)
    gpu|<id>|<name>|<busy %>|<memory used bytes>|<memory total bytes>|<celsius>|<watts>   (one per GPU; a value
                                                  the GPU does not report is empty)
    sessions|<count>                              (only with "sessions": true)
    session|<user>|<from>|<since>|<terminal>      (one per session)
    login|<user>|<from>|<when>                    (only with "logins": true; last 10)
    failed|<failed SSH logins in 24 hours>        (only with "failed_logins": true)

Throttling, clocks and GPUs are always reported. Who is logged in is personal, so
it is reported only when the node's services.json says so::

    "facts": {"sessions": true, "logins": true, "failed_logins": true}

Read-only: it reads /sys, asks macOS for its sensor readings, and runs
``who``, ``last``, ``loginctl``, ``wtmpdb``, ``journalctl``, ``pmset``,
``vcgencmd``, ``nvidia-smi`` and ``ioreg`` with fixed arguments, never
through a shell. Python 3.9+ standard library only.
"""
import argparse
import datetime as dt
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from read_services import CONFIG_ENV, DEFAULT_CONFIG, find_command, run  # noqa: E402

MAX_LOGINS = 10
MAX_GPUS = 8
# PCI vendors of GPUs whose load the kernel reports in sysfs (amdgpu) or through hwmon; NVIDIA's comes from nvidia-smi.
GPU_VENDORS = {"0x1002": "AMD", "0x8086": "Intel", "0x10de": "NVIDIA"}
FIELD = re.compile(r"[|\r\n]")


def clean(value, limit=120):
    return FIELD.sub(" ", str(value)).strip()[:limit]


def options(config_path):
    try:
        document = json.loads(Path(config_path).expanduser().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    facts = document.get("facts") if isinstance(document, dict) else None
    return {key: facts.get(key) is True for key in ("sessions", "logins", "failed_logins")} if isinstance(facts, dict) else {}


def linux_throttle(cpu_root):
    """(events, milliseconds) of package throttling across physical CPUs; Intel exposes these, AMD does not."""
    packages = {}
    for cpu in cpu_root.glob("cpu[0-9]*"):
        folder = cpu / "thermal_throttle"
        if not (folder / "package_throttle_count").exists():
            continue
        try:
            package = (cpu / "topology/physical_package_id").read_text().strip()
            count = int((folder / "package_throttle_count").read_text().strip())
            total = folder / "package_throttle_total_time_ms"
            packages[package] = (count, int(total.read_text().strip()) if total.exists() else None)
        except (OSError, ValueError):
            continue
    if not packages:
        return None
    times = [ms for _, ms in packages.values()]
    return sum(c for c, _ in packages.values()), (sum(times) if all(ms is not None for ms in times) else None)


def linux_freq(cpu_root):
    current, maximum = [], []
    for cpu in cpu_root.glob("cpu[0-9]*"):
        try:
            current.append(int((cpu / "cpufreq/scaling_cur_freq").read_text()))
            maximum.append(int((cpu / "cpufreq/cpuinfo_max_freq").read_text()))
        except (OSError, ValueError):
            continue
    if not current or not maximum:
        return None
    return round(sum(current) / len(current) / 1000), round(max(maximum) / 1000)


def macos_speed_limit(runner=subprocess.run):
    pmset = find_command("pmset")
    result = run([pmset, "-g", "therm"], runner) if pmset else None
    found = re.search(r"CPU_Speed_Limit\s*=\s*(\d+)", result.stdout if result else "")
    return int(found[1]) if found else None


def pi_throttled(runner=subprocess.run):
    """Raspberry Pi firmware flags from ``vcgencmd get_throttled`` (e.g. 0x50005), or None elsewhere."""
    vcgencmd = find_command("vcgencmd")
    result = run([vcgencmd, "get_throttled"], runner) if vcgencmd else None
    found = re.search(r"throttled=(0x[0-9a-fA-F]+)", result.stdout if result else "")
    return int(found[1], 16) if found else None


def macos_temperature():
    try:
        import macos_sensors
        return macos_sensors.cpu_temperature()
    except Exception:  # a sensor problem must never break the other facts
        return None


def sessions(runner=subprocess.run):
    """Who is logged in now (user, from, since, terminal), from `who`, else from systemd-logind.

    Distributions that dropped utmp (Arch, openSUSE Tumbleweed) leave `who` empty or without it; logind still
    knows every session there.
    """
    who = find_command("who")
    result = run([who], runner) if who else None
    rows = []
    for line in (result.stdout if result else "").splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        origin = re.search(r"\(([^)]*)\)\s*$", line)
        since = line[len(parts[0]):].split(None, 1)[1] if len(line.split(None, 2)) > 2 else ""
        since = re.sub(r"\s*\([^)]*\)\s*$", "", since).strip()
        rows.append((parts[0], origin[1] if origin else "local", since, parts[1]))
    return (rows or logind_sessions(runner))[:50]


def logind_sessions(runner=subprocess.run):
    """The same from `loginctl`: its session list, then each session's details in one call."""
    loginctl = find_command("loginctl")
    listed = run([loginctl, "list-sessions", "--no-legend", "--no-pager"], runner) if loginctl else None
    ids = [line.split()[0] for line in (listed.stdout if listed else "").splitlines() if line.split()]
    ids = [ident for ident in ids if re.fullmatch(r"[A-Za-z0-9_-]{1,32}", ident)][:50]
    if not ids:
        return []
    shown = run([loginctl, "show-session", "--no-pager", "-p", "Name", "-p", "Timestamp", "-p", "TTY", "-p", "Remote",
                 "-p", "RemoteHost", "-p", "Class", "-p", "Service", *ids], runner)
    rows = []
    for block in re.split(r"\n\s*\n", shown.stdout if shown else ""):
        props = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        # Only people's sessions: not the login screen, the lock screen or a user's service manager.
        if not props.get("Name") or not props.get("Class", "user").startswith("user"):
            continue
        stamp = re.search(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", props.get("Timestamp", ""))
        origin = props.get("RemoteHost") if props.get("Remote") == "yes" and props.get("RemoteHost") else "local"
        rows.append((props["Name"], origin, stamp[0] if stamp else props.get("Timestamp", ""),
                     props.get("TTY") or props.get("Service") or ""))
    return rows


def logins(runner=subprocess.run):
    """The last few logins (user, from, when), from `last`, else from `wtmpdb last` where wtmp was replaced
    by wtmpdb (openSUSE Tumbleweed and others) and `last` is missing or finds nothing."""
    last = find_command("last")
    result = run([last, "-n", str(MAX_LOGINS * 2)] if platform.system() == "Linux" else [last, "-" + str(MAX_LOGINS * 2)], runner) if last else None
    rows = parse_last(result.stdout if result else "")
    if not rows and platform.system() == "Linux":
        wtmpdb = find_command("wtmpdb")
        result = run([wtmpdb, "last", "-n", str(MAX_LOGINS * 2)], runner) if wtmpdb else None
        rows = parse_last(result.stdout if result else "")
    return rows


def parse_last(text):
    """(user, from, when) rows from the output of `last` or `wtmpdb last`, newest first."""
    rows = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 4 or parts[0] in {"reboot", "shutdown", "wtmp", "wtmpdb"} or line.startswith(("wtmp", "wtmpdb")):
            continue
        # user tty [from] weekday month day time ...: "from" is absent for local consoles
        has_from = not re.fullmatch(r"(Mon|Tue|Wed|Thu|Fri|Sat|Sun)", parts[2])
        origin = parts[2] if has_from else "local"
        when = " ".join(parts[3 if has_from else 2:])
        rows.append((parts[0], origin, when))
        if len(rows) == MAX_LOGINS:
            break
    return rows


def _gpu_number(text, scale=1):
    """A value from nvidia-smi or sysfs; "[N/A]", "[Not Supported]" and other text are None."""
    try:
        value = float(str(text).strip())
    except ValueError:
        return None
    return round(value * scale, 1) if value >= 0 else None


def _read(path):
    try:
        return path.read_text().strip()
    except (OSError, ValueError):
        return ""


def nvidia_gpus(runner=subprocess.run):
    """[(id, name, busy %, memory used, memory total, celsius, watts)] from nvidia-smi; [] without it."""
    smi = find_command("nvidia-smi")
    result = run([smi, "--query-gpu=index,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw,name",
                  "--format=csv,noheader,nounits"], runner) if smi else None
    if result is None or result.returncode != 0:
        return []
    found = []
    for line in result.stdout.splitlines():
        parts = [part.strip() for part in line.split(",", 6)]  # the name goes last, so a comma in it is harmless
        if len(parts) != 7 or not parts[0].isdigit():
            continue
        mib = 1024 * 1024
        found.append(("nvidia" + parts[0], parts[6] or "NVIDIA GPU", _gpu_number(parts[1]), _gpu_number(parts[2], mib),
                      _gpu_number(parts[3], mib), _gpu_number(parts[4]), _gpu_number(parts[5])))
    return found


def sysfs_gpus(drm_root=Path("/sys/class/drm")):
    """The same for AMD (and Intel cards with hwmon) from /sys/class/drm: amdgpu's busy percent and VRAM, and the
    card's hwmon temperature (edge) and power. NVIDIA cards are left to nvidia-smi; a card that reports nothing
    (most Intel integrated GPUs, a Raspberry Pi's) is left out."""
    found = []
    for card in sorted(drm_root.glob("card[0-9]*"), key=lambda path: path.name):
        if not re.fullmatch(r"card\d+", card.name):
            continue  # card0-HDMI-A-1 and the like are the card's outputs
        device = card / "device"
        vendor = _read(device / "vendor")
        if vendor not in GPU_VENDORS or vendor == "0x10de":
            continue
        hwmon = next(iter(sorted(device.glob("hwmon/hwmon*"))), None)
        temperature = power = None
        if hwmon is not None:
            temperature = _gpu_number(_read(hwmon / "temp1_input"), 0.001)  # edge, the sensor GPU tools show
            power = _gpu_number(_read(hwmon / "power1_average") or _read(hwmon / "power1_input"), 0.000001)
        busy = _gpu_number(_read(device / "gpu_busy_percent"))
        used = _gpu_number(_read(device / "mem_info_vram_used"))
        total = _gpu_number(_read(device / "mem_info_vram_total"))
        if all(value is None for value in (busy, used, temperature, power)):
            continue
        name = _read(device / "product_name") or f"{GPU_VENDORS[vendor]} GPU ({card.name})"
        found.append((card.name, name, busy, used, total, temperature, power))
    return found


def apple_gpus(runner=subprocess.run):
    """Apple's GPU from ``ioreg``: its busy percent and the memory it uses (shared with the CPU, so no total).
    macOS reports no GPU temperature without root."""
    ioreg = find_command("ioreg")
    result = run([ioreg, "-r", "-d", "1", "-w", "0", "-c", "IOAccelerator"], runner) if ioreg else None
    found = []
    for index, block in enumerate(re.split(r"^\+-o ", result.stdout if result else "", flags=re.M)[1:]):
        busy = re.search(r'"Device Utilization %"=(\d+)', block)
        used = re.search(r'"(?:In use system memory|vramUsedBytes)"=(\d+)', block)
        if not busy and not used:
            continue
        model = re.search(r'"model" = "([^"]*)"', block)
        found.append((f"gpu{index}", model[1] if model else "GPU", _gpu_number(busy[1]) if busy else None,
                      _gpu_number(used[1]) if used else None, None, None, None))
    return found


def gpus(runner=subprocess.run, drm_root=Path("/sys/class/drm")):
    if platform.system() == "Darwin":
        return apple_gpus(runner)[:MAX_GPUS]
    return (nvidia_gpus(runner) + sysfs_gpus(drm_root))[:MAX_GPUS]


def failed_logins(runner=subprocess.run):
    """Failed SSH logins in the last day, from the journal (needs read access to it)."""
    journalctl = find_command("journalctl")
    if not journalctl:
        return None
    # Without read access the system journal looks empty, which would read as "no failed logins":
    # a readable system journal always has at least one entry, so check that first.
    probe = run([journalctl, "--system", "-n", "1", "-q", "--no-pager", "-o", "cat"], runner)
    if probe is None or not probe.stdout.strip():
        return None
    result = run([journalctl, "-q", "--no-pager", "-o", "cat", "--since", "-24h", "-u", "sshd", "-u", "ssh",
                  "-g", "Failed password|Invalid user|authentication failure|Failed publickey"], runner)
    if result is None or result.returncode not in (0, 1):
        return None
    return len([line for line in result.stdout.splitlines() if line.strip()])


def collect(config_path, runner=None, cpu_root=Path("/sys/devices/system/cpu"), drm_root=Path("/sys/class/drm")):
    runner = runner or subprocess.run
    opts = options(config_path)
    lines = [f"checked_at|{dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')}"]
    if platform.system() == "Linux":
        throttle = linux_throttle(cpu_root)
        if throttle:
            lines.append(f"throttle|{throttle[0]}|counter|{'' if throttle[1] is None else throttle[1]}")
        else:
            lines.append("throttle||none|")
        freq = linux_freq(cpu_root)
        if freq:
            lines.append(f"freq|{freq[0]}|{freq[1]}")
        flags = pi_throttled(runner)
        if flags is not None:
            lines.append(f"pi|{flags}")
    elif platform.system() == "Darwin":
        limit = macos_speed_limit(runner)
        if limit is not None:
            lines.append(f"speedlimit|{limit}")
        found = macos_temperature()
        if found:
            lines.append(f"temp|{found[0]}|{clean(found[1], 40)}")
    try:
        for row in gpus(runner, drm_root):
            values = ["" if value is None else (int(value) if float(value).is_integer() else value) for value in row[2:]]
            lines.append("|".join(["gpu", clean(row[0], 20), clean(row[1], 80), *map(str, values)]))
    except Exception:  # a GPU driver problem must never break the other facts
        pass
    if opts.get("sessions"):
        found = sessions(runner)
        lines.append(f"sessions|{len(found)}")  # says "shared, nobody logged in" when the list is empty
        lines += [f"session|{clean(u, 64)}|{clean(o)}|{clean(s, 40)}|{clean(t, 32)}" for u, o, s, t in found]
    if opts.get("logins"):
        lines += [f"login|{clean(u, 64)}|{clean(o)}|{clean(w, 60)}" for u, o, w in logins(runner)]
    if opts.get("failed_logins"):
        count = failed_logins(runner)
        if count is not None:
            lines.append(f"failed|{count}")
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", default=os.environ.get(CONFIG_ENV, str(DEFAULT_CONFIG)))
    args = parser.parse_args(argv)
    sys.stdout.write(collect(args.config))
    return 0


if __name__ == "__main__":
    sys.exit(main())
