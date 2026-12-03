"""Other platforms: launchd, Homebrew, OpenRC, runit and SysV services; macOS readings; Raspberry Pi flags; data volumes."""
import subprocess
import unittest
from unittest.mock import patch

import support  # noqa: F401  (import paths)

import alerts
from hub_settings import schema
import macos_sensors
import read_facts
import read_node
import read_services
from tracker_backend import main_disk, parse_facts, pi_flags

ISO = "2026-12-03T00:00:00+00:00"


def runner_for(outputs):
    """A fake subprocess.run: the first word after the command picks the output; (stdout, returncode)."""
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        for key, (stdout, code) in outputs.items():
            if key in " ".join(argv):
                return subprocess.CompletedProcess(argv, code, stdout, "")
        return subprocess.CompletedProcess(argv, 1, "", "")
    run.calls = calls
    return run


LAUNCHD_RUNNING = "gui/501/com.example.web = {\n\tactive count = 1\n\tstate = running\n\tpid = 42\n\tlast exit code = 0\n\tendpoints = {\n\t\tstate = active\n\t}\n}\n"
LAUNCHD_FAILED = "system/com.example.job = {\n\tstate = not running\n\tlast exit code = 78: EX_CONFIG\n}\n"


class ServiceSourceTests(unittest.TestCase):
    def config(self, *entries):
        return read_services.parse_config({"services": list(entries)})

    def test_config_accepts_the_new_types_and_scopes(self):
        config = self.config({"type": "launchd", "job": "com.example.web", "scope": "user"}, {"type": "brew", "formula": "postgresql@16"},
                             {"type": "openrc", "service": "nginx"}, {"type": "runit", "service": "sshd"}, {"type": "sysv", "service": "smbd"})
        self.assertEqual([e["type"] for e in config["services"]], ["launchd", "brew", "openrc", "runit", "sysv"])
        for bad in ({"type": "openrc", "service": "nginx", "scope": "user"}, {"type": "brew", "formula": "-rf"}, {"type": "launchd", "job": "a b"}):
            with self.subTest(bad=bad), self.assertRaises(read_services.ServicesConfigError):
                self.config(bad)

    def test_launchd(self):
        self.assertEqual(read_services.launchd_state(LAUNCHD_RUNNING), ("active", "running"))
        self.assertEqual(read_services.launchd_state(LAUNCHD_FAILED), ("failed", "exited 78: EX_CONFIG"))
        self.assertEqual(read_services.launchd_state("\tstate = not running\n\tlast exit code = (never exited)\n"), ("inactive", "not running"))
        self.assertEqual(read_services.launchd_state("Could not find service"), ("not-found", "no job"))
        run = runner_for({"gui/": (LAUNCHD_RUNNING, 0), "system/": ("", 113)})
        with patch.object(read_services, "find_command", return_value="/bin/launchctl"):
            rows = read_services.collect(self.config({"type": "launchd", "job": "com.example.web", "scope": "user", "label": "Web"},
                                                     {"type": "launchd", "job": "com.example.gone", "label": "Gone"}), run)
        self.assertEqual(rows, [("Web", "active", "running"), ("Gone", "not-found", "no job")])

    def test_brew(self):
        listing = '[{"name":"postgresql@16","status":"started"},{"name":"redis","status":"error","exit_code":1},{"name":"nginx","status":"none"}]'
        with patch.object(read_services, "find_command", return_value="/opt/homebrew/bin/brew"):
            rows = read_services.collect(self.config(*({"type": "brew", "formula": n} for n in ("postgresql@16", "redis", "nginx", "mysql"))),
                                         runner_for({"services list": (listing, 0)}))
        self.assertEqual([r[1:] for r in rows], [("active", "started"), ("failed", "exited 1"), ("inactive", "not loaded"), ("not-found", "no such service")])

    def test_openrc_runit_and_sysv(self):
        run = runner_for({"nginx status": (" * status: started\n", 0), "redis status": (" * status: crashed\n", 32),
                          "sv status sshd": ("run: sshd: (pid 120) 4021s\n", 0), "sv status cron": ("down: cron: 12s, normally up\n", 0),
                          "sv status web": ("warning: web: unable to open supervise/ok: access denied\n", 1),
                          "smbd status": ("", 0), "nmbd status": ("", 3)})
        entries = [{"type": "openrc", "service": "nginx"}, {"type": "openrc", "service": "redis"}, {"type": "runit", "service": "sshd"},
                   {"type": "runit", "service": "cron"}, {"type": "runit", "service": "web"}, {"type": "sysv", "service": "smbd"},
                   {"type": "sysv", "service": "nmbd"}]
        with patch.object(read_services, "find_command", side_effect=lambda name: "/sbin/" + name):
            rows = read_services.collect(self.config(*entries), run)
        self.assertEqual([r[1] for r in rows], ["active", "failed", "active", "failed", "unavailable", "active", "inactive"])
        self.assertEqual(rows[4][2], "permission denied")

    def test_suggestions_skip_the_base_system(self):
        launchctl = "PID\tStatus\tLabel\n42\t0\tcom.example.web\n-\t0\tcom.apple.mdworker\n99\t0\tcom.example.homelab.glances\n"
        rc_status = " nginx            [  started  ]\n sshd             [  started  ]\n redis            [  stopped  ]\n"
        with patch.object(read_services, "find_command", side_effect=lambda name: "/bin/" + name if name in {"launchctl", "rc-status"} else None):
            found = read_services.suggest(runner_for({"launchctl list": (launchctl, 0), "--servicelist": (rc_status, 0)}))["services"]
        self.assertEqual([(e["type"], e.get("job") or e.get("service")) for e in found], [("launchd", "com.example.web"), ("openrc", "nginx")])


TOP = "Processes: 1\nCPU usage: 10.0% user, 5.0% sys, 85.0% idle \nProcesses: 1\nCPU usage: 3.33% user, 6.66% sys, 90.01% idle \n"
VM_STAT = ("Mach Virtual Memory Statistics: (page size of 16384 bytes)\nPages free: 100.\nPages active: 1000.\n"
           "Pages wired down: 500.\nPages occupied by compressor: 250.\n")
NETSTAT = ("Name       Mtu   Network       Address            Ipkts Ierrs     Ibytes    Opkts Oerrs     Obytes  Coll\n"
           "lo0        16384 <Link#1>                       10     0  1000  10     0  1000     0\n"
           "en0        1500  <Link#11>   aa:bb:cc:dd:ee:ff  5     0  7000  4     0  3000     0\n"
           "en0        1500  192.168.1     192.168.1.2      5     -  7000  4     -  3000     -\n")


class MacTests(unittest.TestCase):
    def test_parsers(self):
        self.assertEqual(read_node.mac_cpu_percent(TOP), 10.0)  # the second sample, not the since-boot one
        memory = read_node.mac_memory(VM_STAT, 1750 * 16384 * 2)
        self.assertEqual((memory["used"], memory["percent"]), (1750 * 16384, 50.0))
        self.assertEqual(read_node.mac_net_counters(NETSTAT), {"lo0": (1000, 1000), "en0": (7000, 3000)})
        self.assertEqual(read_node.mac_uptime_text("{ sec = 1000, usec = 0 } Thu", 1000 + 90061), "1 day, 1:01:01")

    def test_cpu_temperature_prefers_die_sensors(self):
        readings = [("PMU tdie1", 41.0), ("PMU tdie3", 55.5), ("NAND CH0 temp", 37.0), ("PMU tdev1", 30.0)]
        self.assertEqual(macos_sensors.cpu_temperature(readings), (55.5, "CPU die (hottest)"))
        self.assertEqual(macos_sensors.cpu_temperature([("PMU tdev2", 33.0), ("NAND", 37.0)]), (33.0, "CPU"))
        self.assertIsNone(macos_sensors.cpu_temperature([("NAND CH0 temp", 37.0)]))
        with patch.object(macos_sensors.platform, "system", return_value="Linux"):
            self.assertEqual(macos_sensors.read_sensors(), [])

    def test_facts_lines(self):
        with patch.object(read_facts.platform, "system", return_value="Darwin"), \
             patch.object(read_facts, "macos_temperature", return_value=(48.2, "CPU die (hottest)")), \
             patch.object(read_facts, "macos_speed_limit", return_value=100):
            text = read_facts.collect("/nonexistent.json")
        self.assertIn("temp|48.2|CPU die (hottest)", text)
        with patch.object(read_facts.platform, "system", return_value="Linux"), \
             patch.object(read_facts, "find_command", side_effect=lambda name: "/usr/bin/vcgencmd" if name == "vcgencmd" else None):
            text = read_facts.collect("/nonexistent.json", runner_for({"get_throttled": ("throttled=0x50005\n", 0)}))
        self.assertIn(f"pi|{0x50005}", text)


class HubTests(unittest.TestCase):
    def facts(self, *lines):
        raw = {"amps": [{"name": "Facts", "result": "\n".join([f"checked_at|{ISO}", *lines])}]}
        return parse_facts(raw, 1796256000.0)["metrics"]

    def test_temperature_and_pi_flags(self):
        self.assertEqual(self.facts("temp|48.2|CPU die (hottest)")["temperatureC"], 48.2)
        self.assertEqual(pi_flags(0x50005), {"undervoltageNow": True, "undervoltageSinceBoot": True, "throttledNow": True, "throttledSinceBoot": True})
        self.assertEqual(pi_flags(0x50000), {"undervoltageNow": False, "undervoltageSinceBoot": True, "throttledNow": False, "throttledSinceBoot": True})
        self.assertEqual(self.facts("pi|0")["undervoltageNow"], False)

    def test_the_data_volume_wins_over_a_system_root(self):
        mac = [{"mnt_point": "/", "percent": 33}, {"mnt_point": "/System/Volumes/VM", "percent": 10}, {"mnt_point": "/System/Volumes/Data", "percent": 94}]
        self.assertEqual(main_disk(mac)["percent"], 94)
        self.assertEqual(main_disk([{"mnt_point": "/", "percent": 40}, {"mnt_point": "/volume1", "percent": 71}])["percent"], 71)
        self.assertEqual(main_disk([{"mnt_point": "/", "percent": 40}])["percent"], 40)
        self.assertEqual(main_disk([]), {})

    def test_undervoltage_and_firmware_throttling_alert(self):
        node = {"id": "pi", "name": "pi", "status": "online", "metrics": {"undervoltageNow": True, "throttledNow": True}, "services": []}
        found = alerts.conditions(alerts.DEFAULT_RULES, [node], {}, [], 0)
        self.assertEqual(found["node:pi:undervoltage"]["severity"], "problem")
        self.assertIn("firmware", found["node:pi:throttle"]["text"])
        self.assertNotIn("node:pi:undervoltage", alerts.conditions({**alerts.DEFAULT_RULES, "undervoltage": False}, [node], {}, [], 0))
        self.assertIn("undervoltage", {r["name"] for r in schema()["rules"]})


class InstallerTests(unittest.TestCase):
    def test_ssh_installer_accepts_macos_and_ships_the_sensor_module(self):
        import node_ssh
        self.assertIn('sys.platform != "darwin"', node_ssh.INSTALLER)
        self.assertIn("macos_sensors.py", node_ssh.READERS)


if __name__ == "__main__":
    unittest.main()
