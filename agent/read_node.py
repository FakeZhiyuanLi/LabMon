#!/usr/bin/env python3
"""Report this machine's readings to a LabMon hub that connects over SSH.

The hub's key is installed in ``~/.ssh/authorized_keys`` with ``restrict``
and a forced command that runs this script, so the hub can run nothing
else here: no shell, no forwarding, no other command. It prints one JSON
document in the shape of Glances' ``/api/4/all`` (only the parts the hub
reads): CPU, memory, load, uptime, root disk, network rates and
temperature, plus the services and the containers and VMs listed in
``services.json`` (the same readers that Glances runs on Tailscale nodes).

Linux only (it reads /proc and /sys). Python 3.9+ standard library only,
read-only, and it never starts or stops anything. Running it in the SSH
login session also lets it see rootless Podman, which a sandboxed
collector cannot.
"""
import argparse
import datetime as dt
import json
import os
from pathlib import Path
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
SAMPLE_SECONDS = 1.0
SKIP_INTERFACES = ("lo", "veth", "docker", "br-", "virbr", "incusbr", "lxdbr", "cni", "flannel", "podman", "vnet", "tap")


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
    return {"mnt_point": "/", "used": used, "size": size, "percent": percent}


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
        import read_environments
        document = json.loads(Path(config_path).expanduser().read_text(encoding="utf-8"))
        if isinstance(document, dict) and document.get("environments"):
            config = read_environments.parse_config(document)
            results.append(amp("Projects", read_environments.render(config, read_environments.collect(config))))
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
        "fs": [root_disk()],
        "network": network,
        "sensors": temperatures(sys_root),
        "amps": readers(config_path) if config_path else [],
        "_sourceMode": "ssh",
        "_readAt": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", default=str(Path("~/.config/labmon-agent/services.json").expanduser()),
                        help="services.json with the services (and optional environments) to report")
    args = parser.parse_args(argv)
    if not Path("/proc/stat").exists():
        print(json.dumps({"error": "read_node.py supports Linux only"}))
        return 1
    print(json.dumps(collect(args.config), separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
