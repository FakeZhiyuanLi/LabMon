"""GPUs, storage health, ZFS ARC memory and logins on distributions without utmp."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import types
import unittest
from unittest.mock import patch

import support  # noqa: F401  (import paths)

import alerts
import node_enroll
import node_ssh
import prepare_node
import read_facts
import read_node
import read_storage
from hub_settings import schema
from tracker_backend import HISTORY_KEYS, iso, parse_facts, parse_storage, sanitize_glances

NOW = 1796256000.0
MIB = 1024 * 1024


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def result(stdout="", returncode=0):
    return types.SimpleNamespace(returncode=returncode, stdout=stdout)


def raw(facts=(), storage=None, now=NOW):
    document = {"cpu": {"total": 10, "cpucore": 8, "time_since_update": 5}, "mem": {"used": 1, "total": 4, "percent": 25},
                "load": {"min1": 1}, "uptime": "1:00:00", "fs": [{"mnt_point": "/", "used": 1, "size": 4, "percent": 25}],
                "network": [], "sensors": [],
                "amps": [{"name": "Facts", "result": f"checked_at|{iso(now)}\n" + "\n".join(facts)}]}
    if storage is not None:
        document["amps"].append({"name": "Storage", "result": f"checked_at|{iso(now)}\n" + "\n".join(storage)})
    return document


class ZfsMemoryTests(unittest.TestCase):
    MEMINFO = "MemTotal:       16000000 kB\nMemFree:          500000 kB\nMemAvailable:    2000000 kB\n"
    ARCSTATS = ("13 1 0x01 123 33456 1234 5678\nname                            type data\nhits                            4    99\n"
                f"size                            4    {8000000 * 1024}\nc_min                           4    {1000000 * 1024}\n")

    def test_shrinkable_arc_counts_as_available_like_glances(self):
        with tempfile.TemporaryDirectory() as temp:
            proc = Path(temp)
            write(proc / "meminfo", self.MEMINFO)
            self.assertEqual(read_node.memory(proc)["percent"], 87.5)  # without ZFS: as before
            write(proc / "spl/kstat/zfs/arcstats", self.ARCSTATS)
            mem = read_node.memory(proc)
        # 2 GB available plus 7 GB of ARC above c_min: 9 of 16 GB available.
        self.assertEqual((mem["used"], mem["percent"]), (7000000 * 1024, 43.8))

    def test_arc_never_makes_available_exceed_total(self):
        with tempfile.TemporaryDirectory() as temp:
            proc = Path(temp)
            write(proc / "meminfo", self.MEMINFO)
            write(proc / "spl/kstat/zfs/arcstats", "x\nname type data\nsize 4 99999999999999\nc_min 4 0\nbroken line\n")
            self.assertEqual(read_node.memory(proc)["used"], 0)
            write(proc / "spl/kstat/zfs/arcstats", "x\nname type data\nsize 4 10\nc_min 4 50\n")  # ARC below its minimum
            self.assertEqual(read_node.memory(proc)["percent"], 87.5)


class BoundedCommandTests(unittest.TestCase):
    def test_a_command_that_cannot_be_killed_does_not_hang_the_ssh_reader(self):
        # `zfs list` stuck on a suspended pool sleeps uninterruptibly: SIGKILL does not end it, and on Python 3.9
        # subprocess.run waits for it forever after its timeout. Here kill() does nothing, to act the same.
        left = []
        self.addCleanup(lambda: [(process.terminate(), process.wait()) for process in left])
        with patch.object(read_node, "COMMAND_TIMEOUT", 0.3), \
                patch.object(subprocess.Popen, "kill", lambda process: left.append(process)):
            started = time.monotonic()
            self.assertEqual(read_node._run(["/bin/sleep", "8"]), "")
            self.assertLess(time.monotonic() - started, 3)
        self.assertEqual(len(left), 1)  # it was asked to end
        self.assertEqual(read_node._run(["/bin/echo", "tank\t1\t2"]), "tank\t1\t2\n")
        self.assertEqual(read_node._run(["/nonexistent/zfs"]), "")


class LoginFallbackTests(unittest.TestCase):
    LIST = ("     2 1000 alice seat0 tty2\n     5 1000 alice\n     7  967 gdm   seat0 tty1\n     8 1000 alice\n"
            "     9 1001 labmon\n    11 1000 alice\n")
    SESSIONS = {
        "2": "Id=2\nName=alice\nTimestamp=Sat 2026-12-12 09:58:01 CET\nTTY=tty2\nSeat=seat0\nType=wayland\nRemote=no\n"
             "RemoteHost=\nClass=user\nService=gdm-password\n",
        "5": "Id=5\nName=alice\nTimestamp=Sat 2026-12-12 10:04:44 CET\nTTY=pts/1\nSeat=\nType=tty\nRemote=yes\n"
             "RemoteHost=192.0.2.9\nClass=user\nService=sshd\n",
        "7": "Id=7\nName=gdm\nTimestamp=Sat 2026-12-12 09:57:00 CET\nTTY=tty1\nSeat=seat0\nType=wayland\nRemote=no\n"
             "Class=greeter\nService=gdm-launch-environment\n",
        # An SSH command without a terminal (a script, the hub's reading of an SSH node): sshd sets Type=tty, no TTY.
        "8": "Id=8\nName=alice\nTimestamp=Sat 2026-12-12 10:30:12 CET\nTTY=\nSeat=\nType=tty\nRemote=yes\n"
             "RemoteHost=100.64.0.1\nClass=user\nService=sshd\n",
        "9": "Id=9\nName=labmon\nTimestamp=Sat 2026-12-12 10:31:00 CET\nTTY=pts/4\nSeat=\nType=tty\nRemote=yes\n"
             "RemoteHost=100.64.0.1\nClass=user\nService=sshd\n",
        "11": "Id=11\nName=alice\nTimestamp=Sat 2026-12-12 11:00:00 CET\nTTY=\nSeat=\nType=x11\nRemote=yes\n"
              "RemoteHost=192.0.2.10\nClass=user\nService=xrdp-sesman\n",
    }
    WTMPDB = ("alice    pts/1        192.0.2.9        Sat Dec 12 10:04 - still logged in\n"
              "alice    ssh          100.64.0.1       Sat Dec 12 10:03 - 10:03  (00:00)\n"
              "reboot   system boot  6.12.4-1-default Sat Dec 12 09:56 - still running\n\nwtmpdb begins Mon Dec  1 08:00:00 2026\n")

    def loginctl(self, calls, gone=()):
        def runner(argv, **kwargs):
            calls.append(argv)
            if Path(argv[0]).name != "loginctl":
                return result("")
            if argv[1] == "list-sessions":
                return result(self.LIST)
            asked = [arg for arg in argv[2:] if not arg.startswith("-")]
            # Like systemd: a session that has ended stops the output there, with an error.
            shown = []
            for ident in asked:
                if ident in gone:
                    return result("\n".join(shown), 1)
                shown.append(self.SESSIONS[ident])
            return result("\n".join(shown))
        return runner

    def test_sessions_come_from_logind_without_utmp(self):
        calls = []
        with patch("read_facts.find_command", side_effect=lambda name: "/usr/bin/" + name), \
                patch("platform.system", return_value="Linux"), patch("read_facts.own_session", return_value="9"):
            rows = read_facts.sessions(self.loginctl(calls), utmp=False)
        # The desktop, the SSH login with a terminal and a remote desktop; not the greeter, an SSH command without
        # a terminal, or the reader's own session (9).
        self.assertEqual(rows, [("alice", "local", "2026-12-12 09:58", "tty2"), ("alice", "192.0.2.9", "2026-12-12 10:04", "pts/1"),
                                ("alice", "192.0.2.10", "2026-12-12 11:00", "xrdp-sesman")])
        self.assertEqual([argv[1] for argv in calls], ["list-sessions", "show-session"])  # one call for every session's details
        self.assertNotIn("9", calls[-1])
        with patch("read_facts.find_command", side_effect=lambda name: None if name == "loginctl" else "/usr/bin/" + name), \
                patch("platform.system", return_value="Linux"):
            self.assertEqual(read_facts.sessions(self.loginctl([]), utmp=False), [])  # neither: nobody, as before

    def test_a_session_that_ends_meanwhile_does_not_hide_the_others(self):
        calls = []
        with patch("read_facts.find_command", side_effect=lambda name: "/usr/bin/" + name):
            rows = read_facts.logind_sessions(self.loginctl(calls, gone={"5"}), own="")
        self.assertEqual([row[3] for row in rows], ["tty2", "pts/4", "xrdp-sesman"])
        self.assertEqual([arg for arg in calls[-1][2:] if not arg.startswith("-")], ["7", "8", "9", "11"])  # asked again after 5

    def test_who_is_the_answer_where_utmp_exists(self):
        def runner(argv, **kwargs):
            if Path(argv[0]).name == "loginctl":
                raise AssertionError("loginctl should not run")
            return result("bob      tty2         2026-10-06 22:16\n")
        with patch("read_facts.find_command", side_effect=lambda name: "/usr/bin/" + name), \
                patch("platform.system", return_value="Linux"):
            self.assertEqual(read_facts.sessions(runner, utmp=True), [("bob", "local", "2026-10-06 22:16", "tty2")])
            # Nobody at a terminal: logind's sessions (SSH commands, the hub's own reading) are not asked for.
            self.assertEqual(read_facts.sessions(lambda argv, **kw: runner(argv) if "loginctl" in argv[0] else result(""), utmp=True), [])
        with patch("read_facts.find_command", side_effect=lambda name: "/usr/bin/" + name), \
                patch("platform.system", return_value="Darwin"):
            self.assertEqual(read_facts.sessions(runner, utmp=False), [("bob", "local", "2026-10-06 22:16", "tty2")])

    def test_own_session(self):
        with patch.dict("os.environ", {"XDG_SESSION_ID": "c42"}):
            self.assertEqual(read_facts.own_session(), "c42")
        with patch.dict("os.environ", {"XDG_SESSION_ID": ""}), patch.object(Path, "read_text", return_value="4294967295\n"):
            self.assertEqual(read_facts.own_session(), "")  # not in a session (Glances, run by systemd)

    def test_logins_come_from_wtmpdb_without_last(self):
        def runner(argv, **kwargs):
            self.assertEqual(argv[:2], ["/usr/bin/wtmpdb", "last"])
            return result(self.WTMPDB)
        with patch("read_facts.find_command", side_effect=lambda name: None if name == "last" else "/usr/bin/" + name), \
                patch("platform.system", return_value="Linux"):
            # The SSH command without a terminal ("ssh") is not a login.
            self.assertEqual(read_facts.logins(runner), [("alice", "192.0.2.9", "Sat Dec 12 10:04 - still logged in")])


class GpuReaderTests(unittest.TestCase):
    SMI = "0, 87, 18210, 24564, 71, 312.45, NVIDIA GeForce RTX 4090\n1, [N/A], 0, 8192, [N/A], [Not Supported], Tesla, P4\n"
    IOREG = ('+-o AGXAcceleratorG17X  <class AGXAcceleratorG17X, id 0x1000005a0, registered>\n    {\n'
             '      "PerformanceStatistics" = {"Alloc system memory"=1786609664,"Device Utilization %"=23,"In use system memory"=742916096}\n'
             '      "model" = "Apple M5 Max"\n    }\n')

    def test_nvidia_smi_values_and_missing_ones(self):
        with patch("read_facts.find_command", return_value="/usr/bin/nvidia-smi"):
            found = read_facts.nvidia_gpus(lambda argv, **kw: result(self.SMI))
        self.assertEqual(found[0], ("nvidia0", "NVIDIA GeForce RTX 4090", 87.0, 18210 * MIB, 24564 * MIB, 71.0, 312.4))
        self.assertEqual(found[1], ("nvidia1", "Tesla, P4", None, 0.0, 8192 * MIB, None, None))
        with patch("read_facts.find_command", return_value=None):
            self.assertEqual(read_facts.nvidia_gpus(lambda argv, **kw: result(self.SMI)), [])
        with patch("read_facts.find_command", return_value="/usr/bin/nvidia-smi"):  # no driver loaded
            self.assertEqual(read_facts.nvidia_gpus(lambda argv, **kw: result("NVIDIA-SMI has failed", 9)), [])

    def test_amd_from_sysfs_and_cards_without_data_left_out(self):
        with tempfile.TemporaryDirectory() as temp:
            drm = Path(temp)
            amd = drm / "card1/device"
            write(amd / "vendor", "0x1002\n")
            write(amd / "gpu_busy_percent", "42\n")
            write(amd / "mem_info_vram_used", str(2 * 2**30))
            write(amd / "mem_info_vram_total", str(16 * 2**30))
            write(amd / "hwmon/hwmon4/temp1_input", "61000\n")
            write(amd / "hwmon/hwmon4/power1_average", "143000000\n")
            write(drm / "card1-DP-1/status", "connected\n")  # an output, not a card
            write(drm / "card0/device/vendor", "0x8086\n")  # an Intel iGPU with nothing to say
            write(drm / "card2/device/vendor", "0x10de\n")  # NVIDIA: nvidia-smi's job
            write(drm / "card2/device/gpu_busy_percent", "5\n")
            found = read_facts.sysfs_gpus(drm)
        self.assertEqual(found, [("card1", "AMD GPU (card1)", 42.0, 2.0 * 2**30, 16.0 * 2**30, 61.0, 143.0)])

    def test_a_sleeping_gpu_is_not_woken(self):
        with tempfile.TemporaryDirectory() as temp:
            pci = Path(temp) / "pci"
            write(pci / "0000:00:02.0/vendor", "0x8086\n")
            write(pci / "0000:00:02.0/class", "0x030000\n")
            write(pci / "0000:01:00.0/vendor", "0x10de\n")
            write(pci / "0000:01:00.0/class", "0x030200\n")
            write(pci / "0000:01:00.0/power/runtime_status", "suspended\n")
            write(pci / "0000:01:00.1/vendor", "0x10de\n")  # the card's audio function
            write(pci / "0000:01:00.1/class", "0x040300\n")
            with patch("read_facts.find_command", return_value="/usr/bin/nvidia-smi"):
                asleep = read_facts.nvidia_gpus(lambda argv, **kw: self.fail("nvidia-smi wakes the GPU"), pci)
                self.assertEqual(asleep, [("nvidia0", "NVIDIA GPU (asleep)", 0.0, None, None, None, None)])
                write(pci / "0000:01:00.0/power/runtime_status", "active\n")
                self.assertEqual(read_facts.nvidia_gpus(lambda argv, **kw: result(self.SMI), pci)[0][1], "NVIDIA GeForce RTX 4090")
            drm = Path(temp) / "drm"
            amd = drm / "card1/device"
            write(amd / "vendor", "0x1002\n")
            write(amd / "power/runtime_status", "suspended\n")
            write(amd / "gpu_busy_percent", "")  # reading it would wake the card
            write(amd / "product_name", "Radeon RX 7600S\n")
            with patch.object(read_facts, "_read", wraps=read_facts._read) as reads:
                found = read_facts.sysfs_gpus(drm)
            self.assertEqual(found, [("card1", "Radeon RX 7600S (asleep)", 0.0, None, None, None, None)])
            self.assertFalse(any(call.args[0].name in {"gpu_busy_percent", "mem_info_vram_used"} for call in reads.call_args_list))

    def test_apple_gpu_from_ioreg(self):
        with patch("read_facts.find_command", return_value="/usr/sbin/ioreg"):
            self.assertEqual(read_facts.apple_gpus(lambda argv, **kw: result(self.IOREG)),
                             [("gpu0", "Apple M5 Max", 23.0, 742916096.0, None, None, None)])

    def test_collect_writes_one_line_per_gpu(self):
        with tempfile.TemporaryDirectory() as temp, patch("read_facts.find_command", side_effect=lambda name: "/usr/bin/" + name), \
                patch("platform.system", return_value="Linux"):
            runner = lambda argv, **kw: result(self.SMI if Path(argv[0]).name == "nvidia-smi" else "")
            text = read_facts.collect(str(Path(temp) / "none.json"), runner=runner, cpu_root=Path(temp), drm_root=Path(temp))
        self.assertIn(f"gpu|nvidia0|NVIDIA GeForce RTX 4090|87|{18210 * MIB}|{24564 * MIB}|71|312.4\n", text)
        self.assertIn(f"gpu|nvidia1|Tesla, P4||0|{8192 * MIB}||\n", text)


class GpuHubTests(unittest.TestCase):
    def test_gpu_lines_become_a_list_and_node_metrics(self):
        facts = parse_facts(raw([f"gpu|nvidia0|RTX 4090|87|{18 * 2**30}|{24 * 2**30}|71|312.4",
                                 f"gpu|card1|AMD GPU (card1)|12|{2 * 2**30}|{8 * 2**30}|84|40", "gpu|bad|row"]), NOW)
        self.assertEqual(facts["gpus"][0], {"id": "nvidia0", "name": "RTX 4090", "percent": 87, "memoryUsedBytes": 18 * 2**30,
                                            "memoryTotalBytes": 24 * 2**30, "temperatureC": 71, "powerWatts": 312.4})
        self.assertEqual(len(facts["gpus"]), 2)
        self.assertEqual(facts["metrics"], {"gpuPercent": 87, "gpuTemperatureC": 84, "gpuPowerWatts": 352.4, "gpuMemoryPercent": 62.5})
        apple = parse_facts(raw(["gpu|gpu0|Apple M5 Max|23|742916096|||"]), NOW)
        self.assertEqual((apple["metrics"]["gpuPercent"], apple["metrics"]["gpuMemoryPercent"], apple["gpus"][0]["memoryTotalBytes"]),
                         (23, None, None))
        self.assertIsNone(parse_facts(raw(["freq|1|2"]), NOW)["gpus"])  # no GPU: no list, so the page shows none

    def test_gpu_figures_are_kept_in_history(self):
        self.assertTrue({"gpuPercent", "gpuMemoryPercent", "gpuTemperatureC"} <= set(HISTORY_KEYS))
        sample = sanitize_glances(raw(["gpu|nvidia0|RTX|50|1|2|60|100"]), NOW)
        self.assertEqual((sample["metrics"]["gpuPercent"], sample["metrics"]["gpuTemperatureC"]), (50, 60))


MDSTAT = """Personalities : [raid1] [raid6] [raid5] [raid4] [raid0]
md0 : active raid1 sdb1[1] sda1[0]
      976630464 blocks super 1.2 [2/2] [UU]
      bitmap: 0/8 pages [0KB], 65536KB chunk

md1 : active raid5 sde1[3] sdd1[1] sdc1[0]
      1953260544 blocks super 1.2 level 5, 512k chunk, algorithm 2 [3/2] [UU_]
      [=>...................]  recovery =  8.5% (83046400/976630272) finish=95.1min speed=156588K/sec

md2 : active raid1 sdg1[1](F) sdf1[0]
      976630464 blocks super 1.2 [2/1] [U_]

md3 : active (auto-read-only) raid0 sdh1[1] sdi1[0]
      1953260544 blocks super 1.2 512k chunks

md4 : active raid6 sdj1[0] sdk1[1] sdl1[2] sdm1[3]
      2930276352 blocks super 1.2 level 6, 512k chunk, algorithm 2 [4/4] [UUUU]
      [==>..................]  check = 12.0% (117211136/976758784) finish=80.1min speed=178000K/sec

md127 : inactive sdn[0](S)
      976630488 blocks super 1.2

unused devices: <none>
"""


class StorageReaderTests(unittest.TestCase):
    def test_zpool_health(self):
        with patch("read_storage.os.access", return_value=False), patch("read_storage.find_command", return_value="/usr/sbin/zpool"):
            pools = read_storage.zfs_pools(lambda argv, **kw: result("tank\tDEGRADED\nfast\tONLINE\nold\tFAULTED\nodd\tWEIRD\n"))
            self.assertEqual(pools, [("tank", "degraded", "DEGRADED"), ("fast", "ok", "ONLINE"), ("old", "failed", "FAULTED"),
                                     ("odd", "unknown", "WEIRD")])
            self.assertEqual(read_storage.zfs_pools(lambda argv, **kw: result("", 1)), [])  # module not loaded, no permission
        with patch("read_storage.os.access", return_value=False), patch("read_storage.find_command", return_value=None):
            self.assertEqual(read_storage.zfs_pools(lambda argv, **kw: self.fail("no zpool to run"), Path("/nonexistent")), [])

    STATUS_X = """  pool: tank
 state: ONLINE
status: One or more devices has experienced an error resulting in data
        corruption.  Applications may be affected.
action: Restore the file in question if possible.
config:

        NAME        STATE     READ WRITE CKSUM
        tank        ONLINE       0     0     0
          sda       ONLINE       0     0     4

errors: 2 data errors, use '-v' for a list

  pool: fast
 state: ONLINE
status: One or more devices has experienced an unrecoverable error.  An
        attempt was made to correct the error.  Applications are unaffected.
config:

errors: No known data errors

  pool: wide
 state: ONLINE
status: One or more devices are configured to use a non-native block size.
        Expect reduced performance.
errors: No known data errors
"""

    def test_online_pools_with_errors_are_degraded(self):
        def runner(argv, **kwargs):
            return result(self.STATUS_X if argv[1] == "status" else "tank\tONLINE\nfast\tONLINE\nwide\tONLINE\nok\tONLINE\n")
        with patch("read_storage.os.access", return_value=False), patch("read_storage.find_command", return_value="/usr/sbin/zpool"):
            pools = read_storage.zfs_pools(runner)
            self.assertEqual(pools, [("tank", "degraded", "ONLINE, 2 data errors, use '-v' for a list"),
                                     ("fast", "degraded", "ONLINE, One or more devices has experienced an unrecoverable error."),
                                     ("wide", "ok", "ONLINE"), ("ok", "ok", "ONLINE")])
            healthy = lambda argv, **kw: result("all pools are healthy\n" if argv[1] == "status" else "tank\tONLINE\n")
            self.assertEqual(read_storage.zfs_pools(healthy), [("tank", "ok", "ONLINE")])

    def test_slow_drives_cannot_make_the_node_late(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.make_sys(root)
            calls = []

            def runner(argv, **kwargs):
                calls.append(kwargs["timeout"])
                return result(json.dumps({"smart_status": {"passed": True}}))
            clock = iter([104.0, 104.8, 106.0])
            with patch("read_storage.find_command", return_value="/usr/sbin/smartctl"), \
                    patch("read_storage.time.monotonic", side_effect=lambda: next(clock)):
                found = read_storage.drives(root, smart=True, runner=runner, deadline=105.0)
        self.assertEqual([row[2] for row in found], ["passed", "unknown", "unknown"])  # out of time: not asked
        self.assertEqual(calls, [1.0])  # a command gets only what is left of the budget
        started = __import__("time").monotonic()
        self.assertIsNone(read_storage.run(["/bin/sleep", "5"], read_storage.bounded_run, started + 0.8))
        self.assertLess(__import__("time").monotonic() - started, 3)
        self.assertEqual(read_storage.run(["/bin/echo", "hi"], read_storage.bounded_run).stdout, "hi\n")

    def test_a_stuck_command_is_not_started_again_while_it_is_still_there(self):
        # zpool stuck on a suspended pool cannot be killed (D state): each refresh must not leave another one behind.
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / "stuck"
            folder.mkdir(mode=0o700)
            stuck = subprocess.Popen(["/bin/sleep", "30"])
            self.addCleanup(lambda: (stuck.kill(), stuck.wait()))
            started = []

            def hangs(argv, **kwargs):
                started.append(argv)
                error = subprocess.TimeoutExpired(argv, kwargs["timeout"])
                error.stuck_pid = stuck.pid
                raise error
            with patch("read_storage.stuck_dir", return_value=folder), patch("read_storage.os.access", return_value=False), \
                    patch("read_storage.find_command", return_value="/bin/sleep"):
                self.assertEqual(read_storage.zfs_pools(hangs, Path(temp)), [])
                self.assertEqual(read_storage.zfs_pools(hangs, Path(temp)), [])  # skipped: kstat only
                self.assertEqual(read_storage.smart_health("sda", hangs, "/bin/sleep"), "unknown")
                self.assertEqual(read_storage.smart_health("sda", hangs, "/bin/sleep"), "unknown")
                self.assertEqual(len(started), 2)  # one zpool list, one smartctl: never a second of each
                stuck.kill()
                stuck.wait()
                answered = lambda argv, **kw: result("tank\tONLINE\n")
                self.assertEqual(read_storage.zfs_pools(answered, Path(temp)), [("tank", "ok", "ONLINE")])  # it ended: run again
            self.assertEqual(sorted(p.name for p in folder.iterdir()), ["smartctl-sda.pid"])

    def test_the_stuck_folder_must_be_private(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict("os.environ", {"XDG_CACHE_HOME": temp}), \
                patch("read_storage.tempfile.gettempdir", return_value=temp + "/missing"):
            folder = read_storage.stuck_dir()
            self.assertEqual(folder, Path(temp) / "labmon-storage")
            self.assertEqual(os.stat(folder).st_mode & 0o777, 0o700)
            os.chmod(folder, 0o777)
            self.assertIsNone(read_storage.stuck_dir())

    def test_the_stuck_folder_outlives_the_ssh_session(self):
        # Without linger, /run/user/<uid> ($XDG_RUNTIME_DIR) goes when an SSH session ends, between two reads: the
        # pid files must not be kept there.
        with tempfile.TemporaryDirectory() as runtime, tempfile.TemporaryDirectory() as cache, \
                patch.dict("os.environ", {"XDG_RUNTIME_DIR": runtime, "XDG_CACHE_HOME": cache}):
            self.assertEqual(read_storage.stuck_dir(), Path(cache) / "labmon-storage")
        # No usable home cache (a service user without a home): a private folder in the temp folder.
        with tempfile.TemporaryDirectory() as temp:
            write(Path(temp) / "file", "")
            with patch.dict("os.environ", {"XDG_CACHE_HOME": str(Path(temp) / "file")}), \
                    patch("read_storage.tempfile.gettempdir", return_value=temp):
                folder = read_storage.stuck_dir()
            self.assertEqual(folder, Path(temp) / f"labmon-storage-{os.getuid()}")
            self.assertEqual(os.stat(folder).st_mode & 0o777, 0o700)

    def test_storage_on_an_ssh_node_gets_what_is_left_of_the_deadline(self):
        seen = []
        with tempfile.TemporaryDirectory() as temp, patch.object(read_storage, "collect", side_effect=lambda path, budget=None: seen.append(budget) or "checked_at|x\n"), \
                patch.object(read_facts, "collect", return_value=""), patch("read_processes.collect", return_value=""), \
                patch("read_services.collect", return_value=[]), patch.object(read_node, "STARTED", time.monotonic() - 5):
            write(Path(temp) / "services.json", '{"services": []}')
            read_node.readers(str(Path(temp) / "services.json"))
        self.assertTrue(1 < seen[0] <= read_node.STORAGE_DONE_BY - 5, seen)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            write(root / "mdstat", MDSTAT)
            with patch("read_storage.os.access", return_value=False), patch("read_storage.find_command", return_value="/usr/sbin/zpool"):
                text = read_storage.collect(str(root / "none.json"), runner=lambda *a, **k: self.fail("no time left"), proc=root,
                                            sys_root=root, budget=0)
        self.assertIn("pool|md|md1|degraded", text)  # what needs no command is still read

    def test_pool_state_files_when_zpool_is_missing_or_refused(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            write(root / "spl/kstat/zfs/arcstats", "13 1 0x01\nname type data\n")
            write(root / "spl/kstat/zfs/tank/state", "DEGRADED\n")
            write(root / "spl/kstat/zfs/tank/iostats", "")
            write(root / "spl/kstat/zfs/fast/state", "ONLINE\n")
            with patch("read_storage.os.access", return_value=False), patch("read_storage.find_command", return_value=None):
                self.assertEqual(read_storage.zfs_pools(proc=root), [("fast", "ok", "ONLINE"), ("tank", "degraded", "DEGRADED")])
            with patch("read_storage.os.access", return_value=False), patch("read_storage.find_command", return_value="/usr/sbin/zpool"):
                self.assertEqual(read_storage.zfs_pools(lambda argv, **kw: result("", 1), root)[1], ("tank", "degraded", "DEGRADED"))

    def test_mdstat_arrays(self):
        self.assertEqual(read_storage.md_arrays(MDSTAT), [
            ("md0", "ok", "raid1 [2/2] [UU]"),
            ("md1", "degraded", "raid5 [3/2] [UU_] rebuilding 8.5%"),
            ("md2", "degraded", "raid1 [2/1] [U_]"),
            ("md3", "ok", "raid0"),
            ("md4", "ok", "raid6 [4/4] [UUUU] check 12.0%"),
            ("md127", "unknown", "inactive"),
        ])
        self.assertEqual(read_storage.md_arrays("Personalities : \nunused devices: <none>\n"), [])

    def make_sys(self, root):
        write(root / "block/sda/device/model", "WDC WD120EFBX\n")
        write(root / "block/sda/device/hwmon/hwmon3/name", "drivetemp\n")
        write(root / "block/sda/device/hwmon/hwmon3/temp1_input", "36000\n")
        write(root / "block/sdb/device/model", "ST8000VN004\n")  # drivetemp not loaded
        write(root / "block/nvme0n1/device/model", "Samsung SSD 990 PRO\n")
        write(root / "block/nvme0n1/device/hwmon2/name", "nvme\n")
        write(root / "block/nvme0n1/device/hwmon2/temp1_input", "47850\n")
        write(root / "block/vda/device/model", "virtio\n")
        write(root / "block/loop0/size", "0\n")
        write(root / "block/md0/size", "0\n")

    def test_drives_with_temperatures_and_opt_in_smart(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.make_sys(root)
            self.assertEqual(read_storage.drives(root), [("nvme0n1", "Samsung SSD 990 PRO", "", 47.9), ("sda", "WDC WD120EFBX", "", 36.0)])
            answers = {"/dev/sda": json.dumps({"smart_status": {"passed": True}}),
                       "/dev/sdb": json.dumps({"smart_status": {"passed": False}}),
                       "/dev/nvme0n1": json.dumps({"smartctl": {"messages": [{"string": "Permission denied"}]}})}
            calls = []

            def runner(argv, **kwargs):
                calls.append(argv)
                return result(answers[argv[-1]], 4)
            with patch("read_storage.find_command", return_value="/usr/sbin/smartctl"):
                found = read_storage.drives(root, smart=True, runner=runner)
        self.assertEqual(found, [("nvme0n1", "Samsung SSD 990 PRO", "unknown", 47.9), ("sda", "WDC WD120EFBX", "passed", 36.0),
                                 ("sdb", "ST8000VN004", "failed", None)])
        self.assertTrue(all(argv[1:5] == ["-H", "-j", "-n", "standby"] for argv in calls))  # never wakes a sleeping drive
        self.assertEqual(read_storage.smart_health("sda", lambda argv, **kw: result("not json"), "/usr/sbin/smartctl"), "unknown")
        with patch("read_storage.find_command", return_value=None):
            self.assertEqual(read_storage.smart_health("sda"), "unknown")

    def test_collect_lines_and_opt_in(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.make_sys(root)
            write(root / "mdstat", MDSTAT)
            config = root / "services.json"
            config.write_text(json.dumps({"services": [], "storage": {"smart": True}}))
            runner = lambda argv, **kw: result("tank\tONLINE\n" if Path(argv[0]).name == "zpool" else json.dumps({"smart_status": {"passed": True}}))
            with patch("read_storage.os.access", return_value=False), patch("read_storage.find_command", side_effect=lambda n: "/usr/sbin/" + n):
                text = read_storage.collect(str(config), runner=runner, proc=root, sys_root=root)
                plain = read_storage.collect(str(root / "none.json"), runner=runner, proc=root, sys_root=root)
        self.assertTrue(text.startswith("checked_at|"))
        self.assertIn("pool|zfs|tank|ok|ONLINE\n", text)
        self.assertIn("pool|md|md1|degraded|raid5 [3/2] [UU_] rebuilding 8.5%\n", text)
        self.assertIn("drive|sdb|ST8000VN004|passed|\n", text)
        self.assertIn("drive|sda|WDC WD120EFBX||36.0\n", plain)  # SMART not checked unless turned on
        self.assertNotIn("drive|sdb", plain)

    def test_nothing_to_report_is_not_an_error(self):
        with tempfile.TemporaryDirectory() as temp, patch("read_storage.os.access", return_value=False), \
                patch("read_storage.find_command", return_value=None):
            text = read_storage.collect(str(Path(temp) / "none.json"), runner=lambda *a, **k: self.fail("nothing to run"),
                                        proc=Path(temp), sys_root=Path(temp))
        self.assertEqual(text.count("\n"), 1)


class StorageHubTests(unittest.TestCase):
    LINES = ["pool|zfs|tank|degraded|DEGRADED", "pool|md|md0|ok|raid1 [2/2] [UU]", "pool|zfs|x|bogus|?", "pool|lvm|vg|ok|",
             "drive|sda|WDC WD120EFBX|failed|36", "drive|nvme0n1|Samsung|weird|", "drive|sdb|ST8000||999"]

    def test_storage_lines_are_checked(self):
        storage = parse_storage(raw(storage=self.LINES), NOW)
        self.assertEqual(storage["pools"], [{"kind": "zfs", "name": "tank", "health": "degraded", "detail": "DEGRADED"},
                                            {"kind": "md", "name": "md0", "health": "ok", "detail": "raid1 [2/2] [UU]"},
                                            {"kind": "zfs", "name": "x", "health": "unknown", "detail": "?"}])
        self.assertEqual(storage["drives"], [{"device": "sda", "model": "WDC WD120EFBX", "smart": "failed", "temperatureC": 36},
                                             {"device": "nvme0n1", "model": "Samsung", "smart": None, "temperatureC": None},
                                             {"device": "sdb", "model": "ST8000", "smart": None, "temperatureC": None}])
        self.assertFalse(storage["stale"])
        self.assertIsNone(sanitize_glances(raw(), NOW)["storage"])  # a node without the storage reader
        self.assertTrue(sanitize_glances(raw(storage=self.LINES, now=NOW - 3600), NOW)["storage"]["stale"])


class HardwareAlertTests(unittest.TestCase):
    def node(self, **extra):
        return {"id": "nas", "name": "nas", "status": "online", "services": [], "metrics": {}, **extra}

    def test_gpu_temperature(self):
        hot = self.node(metrics={"gpuTemperatureC": 93})
        found = alerts.conditions(dict(alerts.DEFAULT_RULES), [hot], {}, [], 0)
        self.assertEqual(found["node:nas:gpu-hot"], {"severity": "warn", "text": "GPU of nas is at 93 °C", "hold": alerts.HOT_HOLD_SECONDS,
                                                     "resolved": "GPU of nas is back below 90 °C"})
        # The alerts group's clear margin applies to the GPU too: once fired, it clears only 3 °C below the limit.
        warm = [self.node(metrics={"gpuTemperatureC": 88})]
        self.assertEqual(alerts.conditions(dict(alerts.DEFAULT_RULES), warm, {}, [], 0), {})
        self.assertIn("node:nas:gpu-hot", alerts.conditions(dict(alerts.DEFAULT_RULES), warm, {}, [], 0, active={"node:nas:gpu-hot"}))
        cool = [self.node(metrics={"gpuTemperatureC": 86})]
        self.assertEqual(alerts.conditions(dict(alerts.DEFAULT_RULES), cool, {}, [], 0, active={"node:nas:gpu-hot"}), {})
        self.assertEqual(alerts.conditions({**alerts.DEFAULT_RULES, "gpu_temperature_c": None}, [hot], {}, [], 0), {})
        self.assertEqual(alerts.conditions(dict(alerts.DEFAULT_RULES), [self.node(metrics={"gpuTemperatureC": 70})], {}, [], 0), {})
        self.assertEqual(alerts.conditions(dict(alerts.DEFAULT_RULES), [self.node()], {}, [], 0), {})  # no GPU, no alert

    def test_degraded_pools_and_failed_smart(self):
        storage = {"stale": False, "pools": [{"kind": "zfs", "name": "tank", "health": "degraded", "detail": "DEGRADED"},
                                             {"kind": "md", "name": "md0", "health": "failed", "detail": ""},
                                             {"kind": "md", "name": "md1", "health": "ok", "detail": ""},
                                             {"kind": "md", "name": "md127", "health": "unknown", "detail": "inactive"}],
                   "drives": [{"device": "sda", "model": "WDC", "smart": "failed"}, {"device": "sdb", "model": "", "smart": "unknown"}]}
        found = alerts.conditions(dict(alerts.DEFAULT_RULES), [self.node(storage=storage)], {}, [], 0)
        self.assertEqual(sorted(found), ["node:nas:pool:md0", "node:nas:pool:tank", "node:nas:smart:sda"])
        self.assertEqual(found["node:nas:pool:tank"]["text"], "ZFS pool tank on nas is degraded (DEGRADED)")
        self.assertEqual(found["node:nas:pool:md0"]["text"], "RAID array md0 on nas is failed")
        self.assertEqual(found["node:nas:smart:sda"]["text"], "Drive sda (WDC) on nas failed its SMART health check")
        self.assertEqual(found["node:nas:pool:tank"]["severity"], "problem")
        self.assertEqual(found["node:nas:pool:tank"]["resolved"], "ZFS pool tank on nas is healthy again")
        self.assertEqual(found["node:nas:smart:sda"]["resolved"], "Drive sda (WDC) on nas passes its SMART health check again")
        off = {**alerts.DEFAULT_RULES, "pool_degraded": False, "smart_failed": False}
        self.assertEqual(alerts.conditions(off, [self.node(storage=storage)], {}, [], 0), {})

    def test_a_stale_storage_reading_holds_its_alerts(self):
        prefixes, _ = alerts.unknown([self.node(storage={"stale": True, "pools": [], "drives": []})])
        self.assertIn("node:nas:pool:", prefixes)
        self.assertIn("node:nas:smart:", prefixes)
        self.assertNotIn("node:nas:pool:", alerts.unknown([self.node(storage={"stale": False})])[0])

    def test_a_missing_storage_reading_holds_its_alerts(self):
        # A partial Glances poll without the amps, a Glances restart, or a storage reader error on an SSH node.
        node = self.node(storage=sanitize_glances({**raw(), "_missingSources": ["amps"]}, NOW)["storage"])
        held = alerts.unknown([node])
        self.assertTrue(alerts._held("node:nas:pool:tank", held))
        self.assertTrue(alerts._held("node:nas:smart:sda", held))

    def test_a_pool_or_drive_that_cannot_be_read_holds_only_its_alert(self):
        storage = {"stale": False, "pools": [{"kind": "zfs", "name": "tank", "health": "unknown"}, {"kind": "md", "name": "md0", "health": "ok"}],
                   "drives": [{"device": "sda", "smart": "unknown"}, {"device": "sdb", "smart": "passed"}, {"device": "sdc", "smart": None}]}
        held = alerts.unknown([self.node(storage=storage)])
        self.assertEqual([key for key in ("node:nas:pool:tank", "node:nas:pool:md0", "node:nas:smart:sda", "node:nas:smart:sdb",
                                          "node:nas:smart:sdc") if alerts._held(key, held)], ["node:nas:pool:tank", "node:nas:smart:sda"])

    def test_a_stale_gpu_reading_holds_its_alert(self):
        storage = {"stale": False, "pools": [], "drives": []}
        self.assertTrue(alerts._held("node:nas:gpu-hot", alerts.unknown([self.node(factsStale=True, storage=storage)])))
        self.assertFalse(alerts._held("node:nas:gpu-hot", alerts.unknown([self.node(factsStale=False, storage=storage)])))

    def test_new_rules_are_validated_and_shown_in_settings(self):
        rules = alerts.parse_alerts({"rules": {"gpu_temperature_c": 85, "pool_degraded": False, "smart_failed": None}}).rules
        self.assertEqual((rules["gpu_temperature_c"], rules["pool_degraded"], rules["smart_failed"]), (85, False, False))
        self.assertEqual(alerts.parse_alerts(None).rules["gpu_temperature_c"], 90)
        for bad in ({"gpu_temperature_c": 500}, {"pool_degraded": "yes"}):
            with self.assertRaises(alerts.AlertConfigError):
                alerts.parse_alerts({"rules": bad})
        shown = {rule["name"]: rule for rule in schema()["rules"]}
        self.assertEqual((shown["gpu_temperature_c"]["unit"], shown["pool_degraded"]["type"]), ("°C", "bool"))
        self.assertNotEqual(shown["smart_failed"]["text"], "smart_failed")


class InstallTests(unittest.TestCase):
    def test_the_storage_reader_is_installed_everywhere_the_others_are(self):
        self.assertIn("read_storage.py", node_ssh.READERS)
        self.assertIn("read_storage.py", node_enroll.payload_files())
        conf = prepare_node.glances_conf()
        self.assertIn("[amp_storage]\nenable=true\n", conf)
        self.assertIn(f"read_storage.py --config {prepare_node.SERVICES_CONFIG}\n", conf)

    def test_ssh_reader_reports_storage(self):
        quiet = {"return_value": "checked_at|x\n"}
        with tempfile.TemporaryDirectory() as temp, patch.object(read_storage, "collect", **quiet), \
                patch.object(read_facts, "collect", **quiet), patch("read_processes.collect", **quiet), \
                patch("read_services.collect", return_value=[]):
            write(Path(temp) / "services.json", '{"services": []}')
            names = [amp["name"] for amp in read_node.readers(str(Path(temp) / "services.json"))]
        self.assertIn("Storage", names)


if __name__ == "__main__":
    unittest.main()
