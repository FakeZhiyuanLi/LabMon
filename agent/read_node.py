#!/usr/bin/env python3
"""Report this machine's readings to a LabMon hub that connects over SSH.

The hub's key is installed in ``~/.ssh/authorized_keys`` with ``restrict``
and a forced command that runs this script, so the hub can run nothing
else here: no shell, no forwarding, no other command. It prints one JSON
document in the shape of Glances' ``/api/4/all`` (only the parts the hub
reads): CPU, memory, load, uptime, every file system that holds data,
network rates and temperature, plus the services, storage health and the containers and VMs listed in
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
    # The ZFS ARC is a cache the kernel counts as used, but it gives memory back under pressure down to c_min.
    # Count that part as available, as Glances does, so a ZFS host (Proxmox, TrueNAS) does not read as nearly full.
    available = min(total, available + zfs_arc_shrinkable(proc))
    used = max(0, total - available)
    return {"used": used, "total": total, "percent": round(used * 100 / total, 1) if total else None}


def zfs_arc_shrinkable(proc):
    """Bytes of the ZFS ARC above its minimum size (0 without ZFS), from /proc/spl/kstat/zfs/arcstats."""
    try:
        lines = (proc / "spl/kstat/zfs/arcstats").read_text().splitlines()[2:]  # a kstat header, then "name type data"
    except OSError:
        return 0
    stats = {}
    for line in lines:
        parts = line.split()
        if len(parts) == 3 and parts[2].isdigit():
            stats[parts[0]] = int(parts[2])
    return max(0, stats.get("size", 0) - stats.get("c_min", 0))


def uptime_text(proc):
    seconds = int(float((proc / "uptime").read_text().split()[0]))
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    return (f"{days} day{'s' if days != 1 else ''}, " if days else "") + f"{hours}:{minutes:02d}:{secs:02d}"


# File systems that hold data: local disks, ZFS, and the pooled file systems of NAS systems (mergerfs, Unraid's
# shfs). Network shares are left out: they belong to the machine that serves them, and a hung one would stall the reading.
DISK_TYPES = {"ext2", "ext3", "ext4", "xfs", "btrfs", "zfs", "bcachefs", "f2fs", "jfs", "reiserfs", "nilfs2", "vfat", "exfat",
              "ntfs", "ntfs3", "fuseblk", "hfsplus", "fuse.mergerfs", "fuse.shfs"}
MAC_DISK_TYPES = {"apfs", "hfs", "exfat", "msdos", "ntfs", "zfs"}
# Kernel, removable media and snap mounts; below the container folders, each container's own layers and volumes.
SYSTEM_PATHS = ("/proc", "/sys", "/dev", "/run", "/snap", "/var/snap")
CONTAINER_PATHS = ("/var/lib/docker/", "/var/lib/containers/", "/var/lib/kubelet/", "/var/lib/lxd/", "/var/lib/incus/",
                   "/var/lib/rancher/", "/var/lib/snapd/")
# An Incus or LXD storage pool is a file system of its own (often a loop file): when it fills, every container on it
# stops. Its root is watched; the containers' and volumes' mounts below it are not.
STORAGE_POOL = re.compile(r"^(/var/lib/(incus|lxd)|/var/snap/lxd/common/lxd)/storage-pools/[^/]+$")
MAX_DISKS = 256  # the hub adds up a ZFS pool's datasets, so it needs them all; it shows at most 32 file systems
ZFS_COMMANDS = ("/usr/sbin/zfs", "/sbin/zfs", "/usr/local/sbin/zfs", "/usr/bin/zfs")


def skipped(mount):
    """True for the kernel's, snap's and containers' own mounts, which never hold the owner's data."""
    if STORAGE_POOL.match(mount):
        return False
    return (any(mount == path or mount.startswith(path + "/") for path in SYSTEM_PATHS) or mount.startswith(CONTAINER_PATHS)
            or "/.zfs/" in mount)  # a ZFS snapshot, mounted while someone looks at it


def root_disk(path="/", device="", kind=""):
    stat = os.statvfs(path)
    size = stat.f_blocks * stat.f_frsize
    used = (stat.f_blocks - stat.f_bfree) * stat.f_frsize
    available = stat.f_bavail * stat.f_frsize
    percent = round(used * 100 / (used + available), 1) if used + available else None  # like df and Glances
    entry = {"mnt_point": path, "used": used, "size": size, "percent": percent}
    if device or kind:
        entry.update(device_name=device, fs_type=kind)
    return entry


def _unescape(path):
    """/proc/self/mounts writes a space as \\040."""
    return re.sub(r"\\([0-7]{3})", lambda found: chr(int(found[1], 8)), path)


def linux_mounts(text):
    """(mount point, device, type) of each file system in /proc/self/mounts that holds data.

    Read-only file systems other than "/" are left out: they cannot fill up, and an image or a backup mounted read-only
    is often full by design.
    """
    found = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 3 or parts[2] not in DISK_TYPES:
            continue
        mount = _unescape(parts[1])
        if skipped(mount) or (mount != "/" and len(parts) > 3 and "ro" in parts[3].split(",")):
            continue
        found.append((mount, _unescape(parts[0]), parts[2]))
    return found


def mac_mounts(text):
    """The same from macOS's ``mount``: the Data volume and local, writable volumes a user would see in Finder."""
    found = []
    for line in text.splitlines():
        match = re.match(r"^(.+?) on (.+) \(([^)]*)\)$", line)
        if not match:
            continue
        device, mount, flags = match[1], match[2], [flag.strip() for flag in match[3].split(",")]
        if flags[0] not in MAC_DISK_TYPES or "local" not in flags:
            continue
        # The Data volume is hidden from Finder (nobrowse) but holds everything; "/" is a sealed, read-only snapshot.
        if mount != "/System/Volumes/Data" and ("read-only" in flags or "nobrowse" in flags or mount.startswith("/System/")):
            continue
        found.append((mount, device, flags[0]))
    return found


def disks(mounts=()):
    """Each file system that holds data, once (bind mounts and btrfs subvolumes repeat one), "/" and the data volume
    first. Without a mount list: the root file system, plus the data volume where "/" is only the system."""
    if not mounts:
        mounts = [("/", "", "")] + [(mount, "", "") for mount in DATA_MOUNTS if _is_mount(mount)]
    ranked = sorted(mounts, key=lambda m: (m[0] not in ("/", *DATA_MOUNTS), len(m[0]), m[0]))
    found, seen = [], set()
    for mount, device, kind in ranked:
        try:
            stat = os.statvfs(mount)
        except OSError:
            continue
        if not stat.f_blocks:
            continue
        same = _identity(mount, device, kind, stat)
        if same in seen:
            continue
        seen.add(same)
        found.append(root_disk(mount, device, kind))
        if len(found) >= MAX_DISKS:
            break
    return found


def _identity(mount, device, kind, stat):
    """What makes two mounts one file system, from values that do not change while it is written to.

    The device names it (a bind mount and the btrfs subvolumes of one disk share it). A /dev device is one file
    system; other sources (mergerfs, shfs) can share a name, so their size is added. Without a device: the mount's
    st_dev, else the file system's size.
    """
    if device:
        return (device, kind) if device.startswith("/dev/") else (device, kind, stat.f_blocks, stat.f_frsize)
    try:
        return ("st_dev", os.stat(mount).st_dev)
    except OSError:
        return (stat.f_blocks, stat.f_frsize, stat.f_files)


def zfs_pools(text):
    """{pool: (used, available)} from ``zfs list -Hp -o name,used,avail -d 0``: everything the pool holds,
    snapshots, unmounted datasets and volumes included, in usable bytes."""
    pools = {}
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) == 3 and parts[1].isdigit() and parts[2].isdigit():
            pools[parts[0]] = (int(parts[1]), int(parts[2]))
    return pools


def with_zfs_pools(found, pools):
    """One entry per ZFS pool, at its shortest mount point, with the pool's real use; datasets of pools that
    ``zfs list`` did not report stay as they are (the hub adds them up)."""
    result, done = [], set()
    for entry in found:
        pool = entry.get("device_name", "").split("/")[0] if entry.get("fs_type") == "zfs" else ""
        if pool not in pools:
            result.append(entry)
            continue
        if pool in done:
            continue
        done.add(pool)
        used, available = pools[pool]
        total = used + available
        result.append({**entry, "device_name": pool, "used": used, "size": total,
                       "percent": round(used * 100 / total, 1) if total else None})
    return result


def _zfs_list():
    command = next((path for path in ZFS_COMMANDS if os.path.exists(path)), "zfs")
    return _run([command, "list", "-Hp", "-o", "name,used,avail", "-d", "0"])


def _is_mount(path):
    try:
        return os.path.ismount(path)
    except OSError:
        return False


def linux_disks(proc, zfs_list=None):
    try:
        text = (proc / "self/mounts").read_text()
    except OSError:
        text = ""
    mounts = linux_mounts(text)
    if mounts and "/" not in {mount for mount, _, _ in mounts}:
        mounts.append(("/", "", ""))  # a root of another type (overlay on a read-only Pi, ubifs) is still read as before
    found = disks(mounts)
    if any(entry.get("fs_type") == "zfs" for entry in found):
        found = with_zfs_pools(found, zfs_pools((zfs_list or _zfs_list)()))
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


# The hub gives an SSH read 10 seconds in all; storage commands (zpool, smartctl) get only what is left of this
# much after the readers before them, so a hung drive cannot make the whole node time out.
STARTED = time.monotonic()
STORAGE_DONE_BY = 7.0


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
        import read_storage
        left = STORAGE_DONE_BY - (time.monotonic() - STARTED)
        results.append(amp("Storage", read_storage.collect(config_path, budget=left)))
    except Exception as error:
        print(f"read_node: storage: {error}", file=sys.stderr)
    try:
        import read_environments
        document = json.loads(Path(config_path).expanduser().read_text(encoding="utf-8"))
        if isinstance(document, dict) and document.get("environments"):
            config = read_environments.parse_config(document)
            rows, failed = read_environments.gather(config)
            results.append(amp("Projects", read_environments.render(config, rows, failed=failed)))
    except FileNotFoundError:
        pass
    except ValueError as error:  # an invalid block (or file): tell the hub, rather than show no containers
        print(f"read_node: environments: {error}", file=sys.stderr)
        results.append(amp("Projects", read_environments.render_config_error()))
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
        "fs": linux_disks(proc),
        "network": network,
        "sensors": temperatures(sys_root),
        "amps": readers(config_path) if config_path else [],
        "_sourceMode": "ssh",
        "_readAt": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
    }


# ---- macOS --------------------------------------------------------------------------

def _run(argv):
    """The command's output, or "" when it is missing, fails to start or does not finish in COMMAND_TIMEOUT. A
    command still running then is killed and not waited for: one stuck on a hung pool (uninterruptible sleep)
    cannot be reaped, and subprocess.run would wait for it forever (Python 3.9)."""
    try:
        process = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                                   text=True)
    except OSError:
        return ""
    try:
        return process.communicate(timeout=COMMAND_TIMEOUT)[0]
    except subprocess.TimeoutExpired:
        process.kill()
        try:
            process.wait(timeout=0.5)  # reaped if it dies; left behind if it cannot
        except subprocess.TimeoutExpired:
            pass
        process.stdout.close()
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
        "fs": disks(mac_mounts(_run(["/sbin/mount"]))),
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
