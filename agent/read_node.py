#!/usr/bin/env python3
"""Report this machine's readings to a LabMon hub that connects over SSH.

The hub's key is installed in ``~/.ssh/authorized_keys`` with ``restrict``
and a forced command that runs this script, so the hub can run nothing
else here: no shell, no forwarding, no other command. It prints one JSON
document in the shape of Glances' ``/api/4/all`` (only the parts the hub
reads): CPU, memory, load, uptime, root disk, network rates and
temperature, plus the services and the containers and VMs listed in
``services.json`` (the same readers that Glances runs on Tailscale nodes).

Linux (from /proc and /sys, BusyBox systems included) and macOS (from
``top``, ``vm_stat``, ``netstat``, ``sysctl`` and the sensors in
macos_sensors.py). Python 3.9+ standard library only, read-only, and it
never starts or stops anything. Running it in the SSH
login session also lets it see rootless Podman, which a sandboxed
collector cannot.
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
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
SAMPLE_SECONDS = 1.0
SKIP_INTERFACES = ("lo", "veth", "docker", "br-", "virbr", "incusbr", "lxdbr", "cni", "flannel", "podman", "vnet", "tap",
                   "utun", "awdl", "llw", "anpi", "ap1", "gif", "stf", "bridge")
# Volumes that hold the owner's data when "/" is only the system (macOS, Synology, QNAP, Unraid); the hub prefers them.
DATA_MOUNTS = ("/System/Volumes/Data", "/volume1", "/share/CACHEDEV1_DATA", "/mnt/user")
COMMAND_TIMEOUT = 8


def cpu_times(proc):
    fields = (proc / "stat").read_text().splitlines()[0].split()[1:]
    values = [int(v) for v in fields]
    idle = values[3] + (values[4] if len(values) > 4 else 0)  # idle + iowait
    return sum(values[:8]), idle


def net_counters(proc):
    counters = {}
    for line in (proc / "net/dev").read_text().splitlines()[2:]:
        name, _, rest = line.partition(":")
        name, values = name.strip(), rest.split()
        if len(values) >= 9:
            counters[name] = (int(values[0]), int(values[8]))
    return counters


def memory(proc):
    info = {}
    for line in (proc / "meminfo").read_text().splitlines():
        key, _, value = line.partition(":")
        parts = value.split()
        if parts:
            info[key] = int(parts[0]) * 1024
    total = info.get("MemTotal", 0)
    available = info.get("MemAvailable", info.get("MemFree", 0))
    used = max(0, total - available)
    return {"used": used, "total": total, "percent": round(used * 100 / total, 1) if total else None}


def uptime_text(proc):
    seconds = int(float((proc / "uptime").read_text().split()[0]))
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    return (f"{days} day{'s' if days != 1 else ''}, " if days else "") + f"{hours}:{minutes:02d}:{secs:02d}"


def root_disk(path="/"):
    stat = os.statvfs(path)
    size = stat.f_blocks * stat.f_frsize
    used = (stat.f_blocks - stat.f_bfree) * stat.f_frsize
    available = stat.f_bavail * stat.f_frsize
    percent = round(used * 100 / (used + available), 1) if used + available else None  # like df and Glances
    return {"mnt_point": path, "used": used, "size": size, "percent": percent}


def disks():
    """The root file system, plus the data volume where "/" is only the system."""
    found = [root_disk("/")]
    for mount in DATA_MOUNTS:
        try:
            if os.path.ismount(mount):
                found.append(root_disk(mount))
        except OSError:
            continue
    return found


def temperatures(sys_root):
    found = []
    for zone in sorted((sys_root / "class/thermal").glob("thermal_zone*")):
        try:
            kind = (zone / "type").read_text().strip()
            value = int((zone / "temp").read_text().strip()) / 1000
        except (OSError, ValueError):
            continue
        if 0 < value < 150:
            label = "CPU" if kind in {"x86_pkg_temp", "cpu-thermal", "cpu_thermal", "soc_thermal", "k10temp"} else kind
            found.append({"label": label[:80], "unit": "C", "value": round(value, 1)})
    # CPU sensors that only hwmon exposes (Intel coretemp, AMD k10temp): the hub prefers "Package id 0" and "Tctl".
    for chip in sorted((sys_root / "class/hwmon").glob("hwmon*")):
        try:
            name = (chip / "name").read_text().strip()
        except OSError:
            continue
        if name not in {"coretemp", "k10temp", "zenpower", "cpu_thermal"}:
            continue
        for sensor in sorted(chip.glob("temp*_input")):
            try:
                value = int(sensor.read_text().strip()) / 1000
                label_file = sensor.with_name(sensor.name.replace("_input", "_label"))
                label = label_file.read_text().strip() if label_file.exists() else name
            except (OSError, ValueError):
                continue
            if 0 < value < 150:
                found.append({"label": label[:80], "unit": "C", "value": round(value, 1)})
    return found


def amp(name, text):
    return {"name": name, "result": text}


def readers(config_path):
    """The Services and Projects AMP texts, from the same readers Glances uses."""
    results = []
    try:
        import read_services
        config = read_services.load_config(config_path)
        results.append(amp("Services", read_services.render(read_services.collect(config))))
    except Exception as error:  # a broken list must not hide the metrics
        print(f"read_node: services: {error}", file=sys.stderr)
    try:
        import read_facts
        results.append(amp("Facts", read_facts.collect(config_path)))
    except Exception as error:
        print(f"read_node: facts: {error}", file=sys.stderr)
    try:
        import read_processes
        results.append(amp("Processes", read_processes.collect()))
    except Exception as error:
        print(f"read_node: processes: {error}", file=sys.stderr)
    try:
        import read_environments
        document = json.loads(Path(config_path).expanduser().read_text(encoding="utf-8"))
        if isinstance(document, dict) and document.get("environments"):
            config = read_environments.parse_config(document)
            rows, failed = read_environments.gather(config)
            results.append(amp("Projects", read_environments.render(config, rows, failed=failed)))
    except FileNotFoundError:
        pass
    except Exception as error:
        print(f"read_node: environments: {error}", file=sys.stderr)
    return results


def collect(config_path, proc=Path("/proc"), sys_root=Path("/sys"), sleep=time.sleep, interval=SAMPLE_SECONDS):
    total_a, idle_a = cpu_times(proc)
    net_a = net_counters(proc)
    sleep(interval)
    total_b, idle_b = cpu_times(proc)
    net_b = net_counters(proc)
    busy = (total_b - total_a) - (idle_b - idle_a)
    cpu = round(busy * 100 / (total_b - total_a), 1) if total_b > total_a else 0.0
    network = []
    for name, (rx_b, tx_b) in sorted(net_b.items()):
        if name.startswith(SKIP_INTERFACES) or name not in net_a:
            continue
        rx_a, tx_a = net_a[name]
        network.append({"interface_name": name, "bytes_recv_rate_per_sec": max(0, rx_b - rx_a) / interval,
                        "bytes_sent_rate_per_sec": max(0, tx_b - tx_a) / interval, "time_since_update": interval})
    load = (proc / "loadavg").read_text().split()
    return {
        "cpu": {"total": cpu, "cpucore": os.cpu_count(), "time_since_update": interval},
        "mem": memory(proc),
        "load": {"min1": float(load[0])},
        "uptime": uptime_text(proc),
        "fs": disks(),
        "network": network,
        "sensors": temperatures(sys_root),
        "amps": readers(config_path) if config_path else [],
        "_sourceMode": "ssh",
        "_readAt": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
    }


# ---- macOS --------------------------------------------------------------------------

def _run(argv):
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=COMMAND_TIMEOUT, check=False).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def mac_cpu_percent(top_output):
    """Busy CPU from the last "CPU usage: 3.1% user, 2.8% sys, 94.1% idle" line of ``top -l 2`` (the first is since boot)."""
    found = re.findall(r"CPU usage:.*?([\d.]+)% idle", top_output)
    return round(100 - float(found[-1]), 1) if found else None


def mac_memory(vm_stat_output, total):
    """Used memory as Activity Monitor counts it: app (active), wired and compressed pages."""
    page = re.search(r"page size of (\d+) bytes", vm_stat_output)
    size = int(page[1]) if page else 4096

    def pages(label):
        found = re.search(rf"{label}:\s+(\d+)", vm_stat_output)
        return int(found[1]) if found else 0
    used = (pages("Pages active") + pages("Pages wired down") + pages("Pages occupied by compressor")) * size
    return {"used": used, "total": total, "percent": round(used * 100 / total, 1) if total else None}


def mac_net_counters(netstat_output):
    """{interface: (received bytes, sent bytes)} from the <Link#> rows of ``netstat -ibn``."""
    counters = {}
    for line in netstat_output.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 10 and parts[2].startswith("<Link#") and parts[0] not in counters:
            try:
                # Name Mtu Network [Address] Ipkts Ierrs Ibytes Opkts Oerrs Obytes Coll: the address may be missing.
                numbers = [int(p) for p in parts[-7:]]
            except ValueError:
                continue
            counters[parts[0]] = (numbers[2], numbers[5])
    return counters


def mac_uptime_text(boottime_output, now):
    found = re.search(r"sec = (\d+)", boottime_output)
    seconds = max(0, int(now - int(found[1]))) if found else 0
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    return (f"{days} day{'s' if days != 1 else ''}, " if days else "") + f"{hours}:{minutes:02d}:{secs:02d}"


def collect_macos(config_path, interval=SAMPLE_SECONDS):
    net_a = mac_net_counters(_run(["/usr/sbin/netstat", "-ibn"]))
    top = _run(["/usr/bin/top", "-l", "2", "-n", "0", "-s", str(max(1, round(interval)))])  # also the sampling pause
    net_b = mac_net_counters(_run(["/usr/sbin/netstat", "-ibn"]))
    total = int(_run(["/usr/sbin/sysctl", "-n", "hw.memsize"]).strip() or 0)
    network = [{"interface_name": name, "bytes_recv_rate_per_sec": max(0, rx - net_a[name][0]) / interval,
                "bytes_sent_rate_per_sec": max(0, tx - net_a[name][1]) / interval, "time_since_update": interval}
               for name, (rx, tx) in sorted(net_b.items()) if name in net_a and not name.startswith(SKIP_INTERFACES)]
    sensors = []
    try:
        import macos_sensors
        found = macos_sensors.cpu_temperature()
        if found:
            sensors.append({"label": "CPU", "unit": "C", "value": found[0]})
    except Exception as error:  # temperature is optional
        print(f"read_node: sensors: {error}", file=sys.stderr)
    return {
        "cpu": {"total": mac_cpu_percent(top), "cpucore": os.cpu_count(), "time_since_update": interval},
        "mem": mac_memory(_run(["/usr/bin/vm_stat"]), total),
        "load": {"min1": round(os.getloadavg()[0], 2)},
        "uptime": mac_uptime_text(_run(["/usr/sbin/sysctl", "-n", "kern.boottime"]), time.time()),
        "fs": disks(),
        "network": network,
        "sensors": sensors,
        "amps": readers(config_path) if config_path else [],
        "_sourceMode": "ssh",
        "_readAt": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", default=str(Path("~/.config/labmon-agent/services.json").expanduser()),
                        help="services.json with the services (and optional environments) to report")
    args = parser.parse_args(argv)
    if platform.system() == "Darwin":
        print(json.dumps(collect_macos(args.config), separators=(",", ":")))
        return 0
    if not Path("/proc/stat").exists():
        print(json.dumps({"error": "read_node.py supports Linux and macOS"}))
        return 1
    print(json.dumps(collect(args.config), separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
