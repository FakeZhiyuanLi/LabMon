"""Nodes the hub reaches over SSH: registry, pinned host keys, the reader, the collector and ssh-add."""
import ast
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
import unittest.mock

from support import TAILNET, node, registry

import alerts
from labmon_config import parse_config
from node_registry import RegistryError, check_tailscale, validate_registry
import node_enroll
import node_ssh
import read_node
import ssh_collector
from ssh_collector import HostKeyChanged, ReaderMissing, SshReader, SshUnreachable, known_hosts_text, ssh_argv
from tracker_backend import ClusterCollector, TrackerStore, build_node_config

HOST_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOmHbtRuAI0gqkZ7Ex8ZfX4cWm1zVhw8ExampleOnlyKey"
OTHER_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAnotherExampleKeyThatIsDifferentFromTheFirst0"


def ssh_node(ident="nas", target="admin@nas.lan", **extra):
    entry = {"id": ident, "hostname": ident, "role": "Storage", "transport": "ssh", "ssh_target": target,
             "ssh_host_key": HOST_KEY, "managed": True, "monitoring": {"enabled": True}}
    entry.update(extra)
    return entry


def completed(returncode=0, stdout=b"", stderr=b""):
    return types.SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


READING = {"cpu": {"total": 12.5, "cpucore": 4, "time_since_update": 1.0}, "mem": {"used": 2, "total": 8, "percent": 25},
           "load": {"min1": 0.4}, "uptime": "3 days, 1:02:03", "fs": [{"mnt_point": "/", "used": 40, "size": 100, "percent": 40}],
           "network": [{"interface_name": "eth0", "bytes_recv_rate_per_sec": 100, "bytes_sent_rate_per_sec": 50, "time_since_update": 1.0}],
           "sensors": [], "amps": [], "_sourceMode": "ssh"}


class RegistryTests(unittest.TestCase):
    def test_ssh_nodes_need_no_tailscale_identity_but_a_pinned_host_key(self):
        document = registry(node("alpha", 1), ssh_node())
        validate_registry(document)
        config = {n["id"]: n for n in build_node_config(document, TAILNET, 61208)}
        self.assertEqual((config["nas"]["transport"], config["nas"]["url"], config["nas"]["ssh_port"]), ("ssh", "ssh://admin@nas.lan", 22))
        self.assertNotIn("collector_url", config["nas"])
        self.assertEqual(build_node_config(registry(ssh_node(ssh_port=2222)), TAILNET, 61208)[0]["url"], "ssh://admin@nas.lan:2222")
        bad = [ssh_node(ssh_target="nas-alias"), ssh_node(ssh_host_key="not a key"), ssh_node(ssh_port=0), ssh_node(transport="carrier-pigeon")]
        for entry in bad:
            with self.subTest(entry=entry), self.assertRaises(RegistryError):
                validate_registry(registry(entry))
        with self.assertRaises(RegistryError):
            validate_registry(registry(ssh_node("nas"), ssh_node("nas2")))  # same target twice

    def test_tailscale_check_skips_ssh_nodes(self):
        result = check_tailscale(registry(ssh_node()), {"Peer": {}, "Self": {}}, TAILNET)
        self.assertEqual(result["nodes"], [{"id": "nas", "state": "ssh", "ssh_target": "admin@nas.lan"}])

    def test_config_has_a_default_key_path(self):
        config = parse_config({"tailnet_domain": TAILNET, "hub_node": "hub", "node_user": "ops"}, Path("/etc/labmon"))
        self.assertEqual(config.ssh_key, Path("/etc/labmon/ssh/labmon_ed25519"))


class ReaderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.nodes = build_node_config(registry(ssh_node(), ssh_node("pi", "pi@192.0.2.7", ssh_port=2222)), TAILNET, 61208)

    def test_host_keys_are_pinned_from_the_registry(self):
        self.assertEqual(known_hosts_text(self.nodes), f"nas.lan {HOST_KEY}\n[192.0.2.7]:2222 {HOST_KEY}\n")
        argv = ssh_argv("/k", "/known", "admin@nas.lan", 22)
        for option in ("StrictHostKeyChecking=yes", "UserKnownHostsFile=/known", "GlobalKnownHostsFile=/dev/null", "BatchMode=yes",
                       "IdentitiesOnly=yes", "ControlMaster=no", "ClearAllForwardings=yes"):
            self.assertIn(option, argv)
        self.assertEqual(argv[1:3], ["-F", "/dev/null"])  # the user's SSH config cannot redirect the hub

    def test_reader_maps_ssh_failures(self):
        outcomes = iter([completed(stdout=json.dumps(READING).encode()),
                         completed(255, stderr=b"@@@ WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED! @@@"),
                         completed(255, stderr=b"ssh: connect to host nas.lan port 22: Connection refused"),
                         completed(0, stdout=b'{"error": "Linux only"}')])
        reader = SshReader(self.temp.name, "/k", runner=lambda argv, **kw: next(outcomes))
        reader.update(self.nodes)
        self.assertEqual((Path(self.temp.name) / "ssh/known_hosts").stat().st_mode & 0o777, 0o600)
        self.assertEqual(reader(self.nodes[0])["cpu"]["total"], 12.5)
        with self.assertRaises(HostKeyChanged):
            reader(self.nodes[0])
        with self.assertRaises(SshUnreachable):
            reader(self.nodes[0])
        with self.assertRaises(ValueError):
            reader(self.nodes[0])

        def slow(argv, **kw):
            raise subprocess.TimeoutExpired(argv, 10)
        with self.assertRaises(TimeoutError):
            SshReader(self.temp.name, "/k", runner=slow)(self.nodes[0])

    def test_a_missing_reader_is_named_and_alerted_with_its_fix(self):
        outcomes = iter([
            completed(2, stderr=b"/usr/bin/python3: can't open file '/root/.local/share/labmon-agent/read_node.py': "
                                b"[Errno 2] No such file or directory"),
            completed(127, stderr=b"sh: /usr/bin/python3: not found"),
            completed(1, stderr=b"Traceback (most recent call last):\nValueError: x")])
        reader = SshReader(self.temp.name, "/k", runner=lambda argv, **kw: next(outcomes))
        reader.update(self.nodes)
        for _ in range(2):
            with self.assertRaises(ReaderMissing):
                reader(self.nodes[0])
        with self.assertRaises(ValueError) as caught:
            reader(self.nodes[0])
        self.assertNotIsInstance(caught.exception, ReaderMissing)  # a reader that ran and failed is not missing

        store = TrackerStore(self.temp.name, node_ids={"nas", "pi"})

        def missing(config):
            raise ReaderMissing("gone")
        collector = ClusterCollector(store, lambda url: self.fail("no HTTP"), node_config=self.nodes, ssh_reader=missing)
        collector.collect_once()
        samples = {n["id"]: n for n in collector.snapshot()}
        self.assertEqual(samples["nas"]["error"], "reader_missing")
        rules = {**alerts.DEFAULT_RULES, "node_offline_minutes": 5}
        found = alerts.conditions(rules, list(samples.values()), {}, [], 0)
        self.assertIn("reader is missing (rebooted?) - run ssh-add again", found["node:nas:down"]["text"])

    def test_collector_reads_ssh_nodes_through_the_reader(self):
        store = TrackerStore(self.temp.name, node_ids={"nas", "pi"})

        def reader(config):
            if config["id"] == "pi":
                raise HostKeyChanged("changed")
            return READING
        collector = ClusterCollector(store, lambda url: self.fail("no HTTP for SSH nodes"), node_config=self.nodes, ssh_reader=reader)
        collector.collect_once()
        samples = {n["id"]: n for n in collector.snapshot()}
        self.assertEqual((samples["nas"]["status"], samples["nas"]["transport"], samples["nas"]["metrics"]["diskPercent"]), ("online", "ssh", 40))
        self.assertEqual((samples["pi"]["status"], samples["pi"]["error"]), ("offline", "host_key_changed"))
        found = alerts.conditions(dict(alerts.DEFAULT_RULES), list(samples.values()), {}, [], 0)
        self.assertEqual(found["node:pi:hostkey"]["hold"], 0)
        self.assertNotIn("node:pi:down", found)


class NodeReaderTests(unittest.TestCase):
    def test_reads_proc_and_sys(self):
        with tempfile.TemporaryDirectory() as temp:
            proc, sys_root = Path(temp) / "proc", Path(temp) / "sys"
            (proc / "net").mkdir(parents=True)
            (proc / "meminfo").write_text("MemTotal:       8000000 kB\nMemFree:  1000000 kB\nMemAvailable:   6000000 kB\n")
            (proc / "loadavg").write_text("0.52 0.40 0.30 1/200 999\n")
            (proc / "uptime").write_text("90061.5 1000.0\n")
            stats = iter(["cpu  100 0 100 800 0 0 0 0 0 0\n", "cpu  150 0 150 850 0 0 0 0 0 0\n"])
            nets = iter(["h\nh\n  lo: 1 0 0 0 0 0 0 0 1 0\n eth0: 1000 0 0 0 0 0 0 0 500 0\n",
                         "h\nh\n  lo: 9 0 0 0 0 0 0 0 9 0\n eth0: 3000 0 0 0 0 0 0 0 900 0\n"])

            def tick(seconds):
                (proc / "stat").write_text(next(stats))
                (proc / "net/dev").write_text(next(nets))
            tick(0)
            zone = sys_root / "class/thermal/thermal_zone0"
            zone.mkdir(parents=True)
            (zone / "type").write_text("x86_pkg_temp\n")
            (zone / "temp").write_text("47000\n")
            reading = read_node.collect(None, proc=proc, sys_root=sys_root, sleep=tick, interval=1.0)
        self.assertEqual(reading["cpu"]["total"], 66.7)  # 100 busy of 150 jiffies
        self.assertEqual((reading["mem"]["used"], reading["mem"]["percent"]), (2000000 * 1024, 25.0))
        self.assertEqual(reading["uptime"], "1 day, 1:01:01")
        self.assertEqual([n["interface_name"] for n in reading["network"]], ["eth0"])
        self.assertEqual(reading["network"][0]["bytes_recv_rate_per_sec"], 2000.0)
        self.assertEqual(reading["sensors"], [{"label": "CPU", "unit": "C", "value": 47.0}])


class SshAddTests(unittest.TestCase):
    def test_known_host_key_prefers_ed25519_and_refuses_unknown_hosts(self):
        listing = f"# Host nas.lan found: line 3\nnas.lan ssh-rsa {'A' * 60}\n|1|hashed= {HOST_KEY}\n"
        runner = lambda argv, **kw: types.SimpleNamespace(returncode=0, stdout=listing)
        self.assertEqual(node_ssh.known_host_key("nas.lan", 22, runner), HOST_KEY)
        self.assertEqual(node_ssh.known_host_keys("nas.lan", 22, runner), [HOST_KEY, f"ssh-rsa {'A' * 60}"])
        with self.assertRaises(node_ssh.SshAddError):
            node_ssh.known_host_key("new.lan", 22, lambda argv, **kw: types.SimpleNamespace(returncode=1, stdout=""))
        with self.assertRaises(node_ssh.SshAddError):
            node_ssh.split_target("nas-alias")

    def test_installer_carries_the_readers_and_a_restricted_forced_command(self):
        script = node_ssh.installer_script("install", "ssh-ed25519 AAAAhub labmon-hub@hub")
        self.assertTrue(script.startswith("SCRIPT = "))
        self.assertIn('restrict,command="', script)
        self.assertIn("read_node.py", script)
        compile(script, "installer", "exec")

    def test_the_installer_checks_the_python_version_first_in_python_3_6_syntax(self):
        # Rocky and RHEL 8 have Python 3.6: what runs first must parse there and check before anything 3.7+ only.
        script = node_ssh.installer_script("install", "ssh-ed25519 AAAAhub labmon-hub@hub")
        ast.parse(script, feature_version=(3, 6))
        bootstrap = script.split("\n", 1)[1]
        self.assertNotIn("capture_output", bootstrap)
        self.assertNotIn("f\"", bootstrap)
        self.assertLess(bootstrap.index("sys.version_info"), bootstrap.index("exec("))

    def run_script(self, script, home, path=""):
        """Run an installer script the way ssh does (``python3 -``), with ``home`` as HOME."""
        result = subprocess.run([sys.executable, "-"], input=script, capture_output=True, text=True,
                                env={"HOME": str(home), "PATH": path}, timeout=60, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout.strip().splitlines()[-1])

    def test_an_old_python_gets_a_clear_error_naming_its_version(self):
        script = node_ssh.installer_script("install", "ssh-ed25519 AAAAhub labmon-hub@hub").replace("MINIMUM = (3, 9)", "MINIMUM = (3, 99)")
        with tempfile.TemporaryDirectory() as home:
            found = self.run_script(script, home, path=home)
            self.assertEqual(labmon_files(home), [])  # nothing installed
        self.assertFalse(found["ok"])
        self.assertIn(f"Python {sys.version.split()[0]} is too old", found["error"])
        self.assertIn("dnf install python3.12", found["error"])

    def test_an_old_python_hands_the_installer_to_a_newer_python3_x(self):
        too_new = "MINIMUM = (%d, %d)" % (sys.version_info[0], sys.version_info[1] + 1)
        script = node_ssh.installer_script("check", "").replace("MINIMUM = (3, 9)", too_new)
        with tempfile.TemporaryDirectory() as home:
            bin_dir = Path(home) / "bin"
            bin_dir.mkdir()
            newer = bin_dir / "python3.14"  # stands in for a newer Python: passes the version test, then runs this one
            newer.write_text(f'#!/bin/sh\nif [ "$1" = "-c" ]; then exit 0; fi\nexec "{sys.executable}" "$@"\n')
            newer.chmod(0o755)
            found = self.run_script(script, home, path=str(bin_dir))
        self.assertTrue(found["ok"])
        self.assertEqual(found["python"], sys.version.split()[0])

    def test_check_reads_the_machine_and_changes_nothing(self):
        with tempfile.TemporaryDirectory() as home:
            keys = Path(home) / ".ssh/authorized_keys"
            keys.parent.mkdir()
            keys.write_text("ssh-ed25519 AAAAother me@laptop\nrestrict ssh-ed25519 AAAAhub labmon-hub@hub\n")
            before = keys.read_text()
            found = self.run_script(node_ssh.installer_script("check", "ssh-ed25519 AAAAhub labmon-hub@hub"), home, path="/usr/bin:/bin")
            self.assertEqual(labmon_files(home), [str(keys)])
            self.assertEqual(keys.read_text(), before)
        self.assertTrue(found["ok"])
        self.assertEqual((found["servicesExists"], found["readersInstalled"], found["hubKeyPresent"]), (False, False, True))
        self.assertEqual(found["python"], sys.version.split()[0])

    def test_agent_dir_puts_readers_and_services_in_one_folder_that_survives_a_reboot(self):
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as flash:
            agent = Path(os.path.realpath(flash)) / "config/labmon"  # macOS: /var is a link to /private/var
            script = node_ssh.installer_script("install", "ssh-ed25519 AAAAhub labmon-hub@hub", agent_dir=str(agent) + "/")
            found = self.run_script(script, home, path="/usr/bin:/bin")
            self.assertTrue(found["ok"], found)
            self.assertEqual(found["agentDir"], str(agent))
            self.assertTrue((agent / "read_node.py").is_file())
            self.assertTrue((agent / "services.json").is_file())
            self.assertFalse((Path(home) / ".local/share/labmon-agent").exists())
            self.assertFalse((Path(home) / ".config/labmon-agent").exists())
            line = (Path(home) / ".ssh/authorized_keys").read_text()
            self.assertIn(f"-B {agent}/read_node.py --config {agent}/services.json\" ssh-ed25519 AAAAhub", line)
            checked = self.run_script(node_ssh.installer_script("check", "ssh-ed25519 AAAAhub labmon-hub@hub", str(agent)),
                                      home, path="/usr/bin:/bin")
            self.assertEqual((checked["readersInstalled"], checked["agentDir"]), (True, str(agent)))
            removed = self.run_script(node_ssh.installer_script("remove", "ssh-ed25519 AAAAhub labmon-hub@hub", str(agent)),
                                      home, path="/usr/bin:/bin")
            self.assertEqual(removed["keyLinesRemoved"], 1)
            self.assertFalse((agent / "read_node.py").exists())
            self.assertTrue((agent / "services.json").exists())  # an edited list stays

    def test_running_ssh_add_again_without_agent_dir_keeps_the_folder_in_the_key_line(self):
        # The dashboard says "run ssh-add again": without --agent-dir that must not move an Unraid node back to /root.
        hub = "ssh-ed25519 AAAAhub labmon-hub@hub"
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as flash:
            agent = Path(os.path.realpath(flash)) / "config/labmon"
            self.assertTrue(self.run_script(node_ssh.installer_script("install", hub, str(agent)), home, path="/usr/bin:/bin")["ok"])
            (agent / "services.json").write_text('{"services": [{"name": "edited"}]}\n')
            (agent / "read_node.py").unlink()  # what a reboot did
            again = self.run_script(node_ssh.installer_script("install", hub), home, path="/usr/bin:/bin")
            self.assertTrue(again["ok"], again)
            self.assertEqual((again["agentDir"], again["movedFrom"]), (str(agent), None))
            self.assertTrue((agent / "read_node.py").is_file())
            self.assertFalse((Path(home) / ".local/share/labmon-agent").exists())
            keys = (Path(home) / ".ssh/authorized_keys").read_text()
            self.assertEqual(keys.count("AAAAhub"), 1)
            self.assertIn(f"-B {agent}/read_node.py --config {agent}/services.json\" ssh-ed25519 AAAAhub", keys)
            self.assertEqual(self.run_script(node_ssh.installer_script("check", hub), home, path="/usr/bin:/bin")["agentDir"], str(agent))
            # an explicit --agent-dir still moves it, and says from where
            other = Path(os.path.realpath(flash)) / "labmon2"
            checked = self.run_script(node_ssh.installer_script("check", hub, str(other)), home, path="/usr/bin:/bin")
            self.assertEqual(checked["servicesCopyFrom"], str(agent / "services.json"))
            moved = self.run_script(node_ssh.installer_script("install", hub, str(other)), home, path="/usr/bin:/bin")
            self.assertEqual((moved["agentDir"], moved["movedFrom"]), (str(other), str(agent)))
            # the edited service list moves with the readers instead of a fresh suggestion
            self.assertEqual((moved["servicesCopiedFrom"], moved["servicesCreated"]), (str(agent / "services.json"), False))
            self.assertIn("edited", (other / "services.json").read_text())
            removed = self.run_script(node_ssh.installer_script("remove", hub), home, path="/usr/bin:/bin")
            self.assertEqual(removed["keyLinesRemoved"], 1)
            self.assertFalse((other / "read_node.py").exists())

    def test_agent_dir_that_other_users_can_write_is_refused(self):
        # The hub runs the readers there as the SSH user (root on Unraid) at every poll.
        hub = "ssh-ed25519 AAAAhub labmon-hub@hub"
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as disk:
            shared = Path(disk) / "shared"
            shared.mkdir()
            shared.chmod(0o777)
            group = Path(disk) / "group"
            group.mkdir()
            group.chmod(0o770)
            sticky = Path(disk) / "tmp"
            sticky.mkdir()
            sticky.chmod(0o1777)
            for action, folder, why in (("install", shared / "labmon", f"{shared} can be written by other users"),
                                        ("check", shared / "labmon", f"{shared} can be written by other users"),
                                        ("install", group, f"{group} can be written by other users")):
                with self.subTest(action=action, folder=folder):
                    found = self.run_script(node_ssh.installer_script(action, hub, str(folder)), home, path="/usr/bin:/bin")
                    self.assertFalse(found["ok"])
                    self.assertIn(why, found["error"])
                    self.assertFalse((folder / "read_node.py").exists())
                    self.assertFalse((Path(home) / ".ssh/authorized_keys").exists())
            found = self.run_script(node_ssh.installer_script("install", hub, str(sticky / "labmon")), home, path="/usr/bin:/bin")
            self.assertTrue(found["ok"], found)  # like /tmp: no one else can rename our folder there
            self.assertEqual((sticky / "labmon").stat().st_mode & 0o777, 0o700)

    def test_agent_dir_through_a_symbolic_link_names_the_real_folder(self):
        # Anyone who can write shared/ could later point the link at their own readers: the key line must not use it.
        hub = "ssh-ed25519 AAAAhub labmon-hub@hub"
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as disk:
            disk = Path(os.path.realpath(disk))
            real = disk / "safe/real"
            real.mkdir(parents=True)
            real.chmod(0o700)
            shared = disk / "shared"
            shared.mkdir()
            shared.chmod(0o777)
            (shared / "labmon").symlink_to(real)
            found = self.run_script(node_ssh.installer_script("install", hub, str(shared / "labmon")), home, path="/usr/bin:/bin")
            self.assertTrue(found["ok"], found)
            self.assertEqual(found["agentDir"], str(real))
            line = (Path(home) / ".ssh/authorized_keys").read_text()
            self.assertIn(f"-B {real}/read_node.py --config {real}/services.json\" ssh-ed25519 AAAAhub", line)
            self.assertNotIn(str(shared), line)
            # a link to a folder that others can write is refused like the folder itself
            (shared / "open").mkdir()
            (shared / "open").chmod(0o777)
            (disk / "link").symlink_to(shared / "open")
            found = self.run_script(node_ssh.installer_script("install", hub, str(disk / "link")), home, path="/usr/bin:/bin")
            self.assertFalse(found["ok"])
            self.assertIn(f"{shared / 'open'} can be written by other users", found["error"])

    @unittest.skipIf(os.getuid() == 0, "root can search any folder")
    def test_a_folder_whose_permissions_cannot_be_read_is_refused_with_a_message(self):
        hub = "ssh-ed25519 AAAAhub labmon-hub@hub"
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as disk:
            locked = Path(os.path.realpath(disk)) / "locked"
            (locked / "inner").mkdir(parents=True)
            locked.chmod(0o000)
            try:
                found = self.run_script(node_ssh.installer_script("install", hub, str(locked / "inner/labmon")), home, path="/usr/bin:/bin")
            finally:
                locked.chmod(0o700)
            self.assertFalse(found["ok"])
            self.assertIn(f"{locked / 'inner/labmon'} cannot be checked", found["error"])

    def test_installer_finishes_where_the_file_system_refuses_chmod(self):
        # Unraid's flash drive is FAT; recent releases keep root's ~/.ssh there too.
        no_chmod = ("import pathlib\n"
                    "def refuse(self, *args, **kwargs):\n"
                    "    raise PermissionError(1, 'Operation not permitted')\n"
                    "pathlib.Path.chmod = refuse\n")
        with tempfile.TemporaryDirectory() as home:
            script = no_chmod + node_ssh.installer_script("install", "ssh-ed25519 AAAAhub labmon-hub@hub")
            found = self.run_script(script, home, path="/usr/bin:/bin")
            self.assertTrue(found["ok"], found)
            self.assertIn("AAAAhub", (Path(home) / ".ssh/authorized_keys").read_text())

    def test_agent_dir_must_be_a_plain_absolute_path(self):
        for bad in ("boot/labmon", "/boot/my labmon", "/boot/../root", "/boot/x;rm", '/boot/"x', "/"):
            with self.subTest(agent_dir=bad), self.assertRaises(node_ssh.SshAddError):
                node_ssh.installer_script("install", "ssh-ed25519 AAAAhub labmon-hub@hub", agent_dir=bad)
        self.assertEqual(node_ssh.check_agent_dir("/boot/config/labmon/"), "/boot/config/labmon")
        args = node_enroll.parser().parse_args(["ssh-add", "nas", "--target", "a@nas.lan", "--agent-dir", "/boot/config/labmon"])
        self.assertEqual((args.agent_dir, args.role), ("/boot/config/labmon", None))
        args = node_enroll.parser().parse_args(["ssh-remove", "--target", "a@nas.lan", "--agent-dir", "/mnt/pool/labmon"])
        self.assertEqual(args.agent_dir, "/mnt/pool/labmon")

    def test_ssh_add_again_reinstalls_a_registered_node_and_keeps_its_record(self):
        with tempfile.TemporaryDirectory() as temp:
            config = types.SimpleNamespace(registry=Path(temp) / "nodes.json", ssh_key=Path(temp) / "key", hub_node="hub", state_dir=Path(temp))
            Path(temp, "key").write_text("private")
            Path(temp, "key.pub").write_text("ssh-ed25519 AAAAhub labmon-hub@hub\n")
            payloads, known = [], [HOST_KEY]

            def runner(argv, **kw):
                if argv[:2] == ["ssh-keygen", "-F"]:
                    return types.SimpleNamespace(returncode=0, stdout=f"nas.lan {known[0]}\n")
                if argv[:2] == ["ssh-keygen", "-lf"]:
                    return types.SimpleNamespace(returncode=0, stdout="256 SHA256:abc nas (ED25519)\n")
                payloads.append(json.loads(__import__("base64").b64decode(payload_of(kw["input"]))))
                return completed(stdout=json.dumps({"ok": True, "python": "3.12", "system": "Linux", "hostname": "nas",
                                                    "servicesFile": "/boot/config/labmon/services.json",
                                                    "agentDir": "/boot/config/labmon", "services": 1}).encode())

            class FakeReader:
                def __init__(self, state_dir, key):
                    pass

                def update(self, nodes):
                    pass

                def __call__(self, node):
                    return READING

            def write(path, doc):
                raise AssertionError("reinstalling leaves the registry alone")
            registered = {"schema": 1, "nodes": [ssh_node()]}
            ops = (lambda path: registered, None, write)
            result = node_ssh.ssh_add("nas", config=config, target="admin@nas.lan", role=None, agent_dir="/boot/config/labmon",
                                      confirm=lambda n, t: self.fail("nothing to approve"), runner=runner,
                                      reader_factory=FakeReader, registry_ops=ops)
            self.assertTrue(result["ok"] and result["reinstalled"])
            self.assertEqual((payloads[-1]["action"], payloads[-1]["agent_dir"]), ("install", "/boot/config/labmon"))
            self.assertIn("readers:   /boot/config/labmon", "\n".join(result["summary"]))
            checked = node_ssh.ssh_add("nas", config=config, target="admin@nas.lan", role=None, agent_dir="/boot/config/labmon",
                                       runner=runner, registry_ops=ops, check_only=True)
            self.assertIn("Would reinstall", checked["summary"][0])
            self.assertIn("ssh-add nas --target admin@nas.lan --agent-dir /boot/config/labmon --yes", checked["next"])
            # another target, a retired node or a host key the hub does not pin: refused, nothing sent
            for nodes, target in (([ssh_node()], "root@nas.lan"), ([ssh_node(retired_at="2026-01-01T00:00:00+00:00", managed=False)], "admin@nas.lan"),
                                  ([node("nas", 5)], "admin@nas.lan")):
                with self.subTest(target=target, nodes=nodes), self.assertRaises(node_ssh.SshAddError) as caught:
                    node_ssh.ssh_add("nas", config=config, target=target, role="r", runner=runner,
                                     registry_ops=(lambda path: {"schema": 1, "nodes": nodes}, None, write))
                self.assertIn("already in the registry", str(caught.exception))
            known[0] = OTHER_KEY
            sent = len(payloads)
            with self.assertRaises(node_ssh.SshAddError) as caught:
                node_ssh.ssh_add("nas", config=config, target="admin@nas.lan", role=None, runner=runner, registry_ops=ops)
            self.assertIn("not the one the hub pins", str(caught.exception))
            self.assertEqual(len(payloads), sent)
            with self.assertRaises(node_ssh.SshAddError) as caught:
                node_ssh.ssh_add("new", config=config, target="admin@other.lan", role=None, runner=runner, registry_ops=ops)
            self.assertIn("--role is required", str(caught.exception))

    def test_ssh_add_again_finds_the_pinned_key_among_all_known_keys(self):
        ecdsa = "ecdsa-sha2-nistp256 " + "E" * 60
        with tempfile.TemporaryDirectory() as temp:
            config = types.SimpleNamespace(registry=Path(temp) / "nodes.json", ssh_key=Path(temp) / "key", hub_node="hub", state_dir=Path(temp))
            Path(temp, "key").write_text("private")
            Path(temp, "key.pub").write_text("ssh-ed25519 AAAAhub labmon-hub@hub\n")
            trusted = []

            def runner(argv, **kw):
                if argv[:2] == ["ssh-keygen", "-F"]:  # the operator later also accepted the node's ed25519 key
                    return types.SimpleNamespace(returncode=0, stdout=f"nas.lan {ecdsa}\nnas.lan {OTHER_KEY}\n")
                if argv[:2] == ["ssh-keygen", "-lf"]:
                    return types.SimpleNamespace(returncode=0, stdout="256 SHA256:abc nas (ECDSA)\n")
                return completed(stdout=json.dumps({"ok": True, "agentDir": "/root/.local/share/labmon-agent"}).encode())

            class FakeReader:
                def __init__(self, state_dir, key):
                    pass

                def update(self, nodes):
                    trusted.extend(n["ssh_host_key"] for n in nodes)

                def __call__(self, node):
                    return READING

            def write(path, doc):
                raise AssertionError("reinstalling leaves the registry alone")
            pinned = ssh_node(ssh_host_key=ecdsa.replace(" ", "  ") + " root@nas")
            result = node_ssh.ssh_add("nas", config=config, target="admin@nas.lan", role="New role", name="New name", runner=runner,
                                      reader_factory=FakeReader, registry_ops=(lambda path: {"schema": 1, "nodes": [pinned]}, None, write))
            self.assertTrue(result["reinstalled"])
            self.assertEqual(trusted, [ecdsa])  # the pinned key, not the stronger one
            self.assertIn("--name and --role not applied: a reinstall keeps the registry record", "\n".join(result["summary"]))

    def test_operator_ssh_blames_ssh_only_when_ssh_failed(self):
        def failing(code, stderr):
            return lambda argv, **kw: completed(code, b"", stderr.encode())
        cases = [
            (255, "admin@nas.lan: Permission denied (publickey).", "without a password prompt"),
            (255, "ssh: connect to host nas.lan port 22: Connection refused", "Connection refused"),
            (255, "Host key verification failed.", "known_hosts"),
            (127, "bash: python3: command not found", "has no python3"),
            (1, "Traceback (most recent call last):\n  File ...\nAttributeError: 'PosixPath' object has no attribute 'x'",
             "AttributeError: 'PosixPath' object has no attribute 'x'"),
            # the installer could not write a root-owned authorized_keys: not an SSH login problem
            (1, "Traceback (most recent call last):\n  File ...\n"
                "PermissionError: [Errno 13] Permission denied: '/home/a/.ssh/authorized_keys'",
             "The installer failed on admin@nas.lan (exit 1): PermissionError: [Errno 13] Permission denied"),
        ]
        for code, stderr, expected in cases:
            with self.subTest(code=code, expected=expected):
                with self.assertRaises(node_ssh.SshAddError) as caught:
                    node_ssh.operator_ssh("admin@nas.lan", 22, "print(1)", failing(code, stderr))
                self.assertIn(expected, str(caught.exception))
                if code not in (255,):
                    self.assertNotIn("password prompt", str(caught.exception))

    def test_ssh_add_registers_only_after_approval(self):
        with tempfile.TemporaryDirectory() as temp:
            config = types.SimpleNamespace(registry=Path(temp) / "nodes.json", ssh_key=Path(temp) / "key", hub_node="hub", state_dir=Path(temp))
            written, seen_payloads = [], []

            def runner(argv, **kw):
                if argv[:2] == ["ssh-keygen", "-F"]:
                    return types.SimpleNamespace(returncode=0, stdout=f"nas.lan {HOST_KEY}\n")
                if argv[:2] == ["ssh-keygen", "-lf"]:
                    return types.SimpleNamespace(returncode=0, stdout="256 SHA256:abc nas (ED25519)\n")
                if argv[0] == "ssh-keygen":  # create the hub key
                    Path(argv[-1]).write_text("private")
                    Path(argv[-1] + ".pub").write_text("ssh-ed25519 AAAAhub labmon-hub@hub\n")
                    return types.SimpleNamespace(returncode=0, stderr="")
                self.assertIn("StrictHostKeyChecking=yes", argv)  # the operator's own SSH, host verified
                seen_payloads.append(payload_of(kw["input"]))
                result = {"ok": True, "python": "3.12", "system": "Linux", "hostname": "nas", "servicesFile": "s.json",
                          "servicesCreated": True, "services": 2, "environmentSources": ["docker"]}
                return completed(stdout=json.dumps(result).encode())

            class FakeReader:
                def __init__(self, state_dir, key):
                    pass

                def update(self, nodes):
                    self.pinned = nodes[0]["ssh_host_key"]

                def __call__(self, node):
                    assert self.pinned == HOST_KEY
                    return READING
            ops = (lambda path: {"schema": 1, "nodes": []}, lambda reg, entry: {**reg, "nodes": reg["nodes"] + [entry]},
                   lambda path, doc: written.append(doc))
            refused = node_ssh.ssh_add("nas", config=config, target="admin@nas.lan", role="Storage", confirm=lambda n, t: False,
                                       runner=runner, reader_factory=FakeReader, registry_ops=ops)
            self.assertEqual((refused["ok"], written), (False, []))
            added = node_ssh.ssh_add("nas", config=config, target="admin@nas.lan", role="Storage", confirm=lambda n, t: True,
                                     runner=runner, reader_factory=FakeReader, registry_ops=ops)
        self.assertTrue(added["ok"])
        self.assertEqual(json.loads(__import__("base64").b64decode(seen_payloads[-1]))["action"], "install")
        entry = written[0]["nodes"][0]
        self.assertEqual((entry["transport"], entry["ssh_target"], entry["ssh_host_key"]), ("ssh", "admin@nas.lan", HOST_KEY))
        validate_registry(written[0])

    def test_check_only_reads_the_machine_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as temp:
            config = types.SimpleNamespace(registry=Path(temp) / "nodes.json", ssh_key=Path(temp) / "key", hub_node="hub", state_dir=Path(temp))
            actions, ssh_argvs = [], []

            def runner(argv, **kw):
                if argv[:2] == ["ssh-keygen", "-F"]:
                    return types.SimpleNamespace(returncode=0, stdout=f"nas.lan {HOST_KEY}\n")
                if argv[:2] == ["ssh-keygen", "-lf"]:
                    return types.SimpleNamespace(returncode=0, stdout="256 SHA256:abc nas (ED25519)\n")
                if argv[0] == "ssh-keygen":
                    raise AssertionError("--check must not create the hub key")
                ssh_argvs.append(argv)
                payload = json.loads(__import__("base64").b64decode(payload_of(kw["input"])))
                actions.append(payload["action"])
                self.assertEqual(payload["files"], {})  # nothing to install
                found = {"ok": True, "python": "3.12.4", "system": "Linux 6.1 x86_64", "hostname": "nas", "servicesFile": "/home/a/s.json",
                         "servicesExists": False, "services": 0, "environmentSources": ["docker"], "readersInstalled": False,
                         "hubKeyPresent": False}
                return completed(stdout=json.dumps(found).encode())

            class NoReader:
                def __init__(self, *args):
                    raise AssertionError("--check reads nothing through the hub's key")

            def write(path, doc):
                raise AssertionError("--check must not write the registry")
            ops = (lambda path: {"schema": 1, "nodes": []}, lambda reg, entry: reg, write)
            result = node_ssh.ssh_add("nas", config=config, target="admin@nas.lan", role="Storage and backups", port=2222,
                                      confirm=lambda n, t: self.fail("must not ask"), runner=runner, reader_factory=NoReader,
                                      registry_ops=ops, check_only=True)
            self.assertEqual(sorted(p.name for p in Path(temp).iterdir()), [])
        self.assertEqual(actions, ["check"])
        # OpenSSH 8.5+ would otherwise add the node's other host keys to known_hosts: --check changes nothing.
        self.assertEqual(len(ssh_argvs), 1)
        self.assertIn("UpdateHostKeys=no", ssh_argvs[0])
        self.assertEqual(ssh_argvs[0][ssh_argvs[0].index("UpdateHostKeys=no") - 1], "-o")
        self.assertIn("StrictHostKeyChecking=yes", ssh_argvs[0])
        self.assertTrue(result["ok"] and result["checked"])
        self.assertEqual(result["hostKey"], "SHA256:abc")
        text = "\n".join(result["summary"])
        for words in ("Would add SSH node nas", "SHA256:abc", "port 2222", "Python 3.12.4", "docker", "(created first)", "Nothing has been changed"):
            self.assertIn(words, text)
        self.assertIn("ssh-add nas --target admin@nas.lan --role 'Storage and backups' --port 2222 --yes", result["next"])
        self.assertNotIn("--config", result["next"])

    def test_check_keeps_the_config_in_the_next_command_and_writes_no_receipt(self):
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp) / "state"
            config = types.SimpleNamespace(registry=Path(temp) / "nodes.json", ssh_key=Path(temp) / "key", hub_node="hub",
                                           state_dir=state)
            seen = {}

            def fake_ssh_add(node_id, **kw):
                seen.update(kw)
                return {"ok": True, "node": node_id, "checked": True, "summary": [],
                        "next": node_ssh.add_command(node_id, kw["target"], kw["port"], kw["role"], kw["name"], kw["config_file"])}
            with unittest.mock.patch.object(node_enroll, "load_config", return_value=config), \
                 unittest.mock.patch.object(node_ssh, "ssh_add", fake_ssh_add), \
                 unittest.mock.patch("builtins.print"):
                code = node_enroll.main(["--config", "/srv/my labmon.json", "ssh-add", "nas", "--target", "admin@nas.lan",
                                         "--role", "r", "--check"])
            self.assertTrue(seen["check_only"])
            self.assertFalse(state.exists() and any(state.rglob("*")))  # no receipt, nothing written
        self.assertEqual(code, 0)
        self.assertIn("node_enroll.py --config '/srv/my labmon.json' ssh-add nas", fake_ssh_add("nas", **seen)["next"])

    def test_check_shows_the_node_error_and_the_command_line_has_the_flag(self):
        with tempfile.TemporaryDirectory() as temp:
            config = types.SimpleNamespace(registry=Path(temp) / "nodes.json", ssh_key=Path(temp) / "key", hub_node="hub", state_dir=Path(temp))

            def runner(argv, **kw):
                if argv[:2] == ["ssh-keygen", "-F"]:
                    return types.SimpleNamespace(returncode=0, stdout=f"nas.lan {HOST_KEY}\n")
                return completed(stdout=json.dumps({"ok": False, "error": "Python 3.6.8 is too old"}).encode())
            ops = (lambda path: {"schema": 1, "nodes": []}, None, None)
            with self.assertRaises(node_ssh.SshAddError) as caught:
                node_ssh.ssh_add("nas", config=config, target="admin@nas.lan", role="r", runner=runner, registry_ops=ops, check_only=True)
        self.assertIn("3.6.8 is too old", str(caught.exception))
        args = node_enroll.parser().parse_args(["ssh-add", "nas", "--target", "admin@nas.lan", "--role", "r", "--check"])
        self.assertTrue(args.check)


def labmon_files(home):
    """What an installer could have written under ``home`` (macOS's own Python may add ~/Library caches)."""
    return sorted(str(p) for folder in (".config", ".local", ".ssh") for p in (Path(home) / folder).rglob("*") if p.is_file())


def payload_of(script_bytes):
    """The base64 payload inside an installer script sent to the node."""
    script = ast.literal_eval(script_bytes.decode().split("\n", 1)[0].split(" = ", 1)[1])
    return ast.literal_eval(script.split("\n", 1)[0].split(" = ", 1)[1])


if __name__ == "__main__":
    unittest.main()
