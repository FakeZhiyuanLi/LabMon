"""Nodes the hub reaches over SSH: registry, pinned host keys, the reader, the collector and ssh-add."""
import json
from pathlib import Path
import subprocess
import tempfile
import types
import unittest

from support import TAILNET, node, registry

import alerts
from labmon_config import parse_config
from node_registry import RegistryError, check_tailscale, validate_registry
import node_ssh
import read_node
import ssh_collector
from ssh_collector import HostKeyChanged, SshReader, SshUnreachable, known_hosts_text, ssh_argv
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
        with self.assertRaises(node_ssh.SshAddError):
            node_ssh.known_host_key("new.lan", 22, lambda argv, **kw: types.SimpleNamespace(returncode=1, stdout=""))
        with self.assertRaises(node_ssh.SshAddError):
            node_ssh.split_target("nas-alias")

    def test_installer_carries_the_readers_and_a_restricted_forced_command(self):
        script = node_ssh.installer_script("install", "ssh-ed25519 AAAAhub labmon-hub@hub")
        self.assertTrue(script.startswith("PAYLOAD = "))
        self.assertIn('restrict,command="', script)
        self.assertIn("read_node.py", script)
        compile(script, "installer", "exec")

    def test_ssh_add_registers_only_after_approval(self):
        with tempfile.TemporaryDirectory() as temp:
            config = types.SimpleNamespace(registry=Path(temp) / "nodes.json", ssh_key=Path(temp) / "key", hub_node="hub", state_dir=Path(temp))
            written = []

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
        entry = written[0]["nodes"][0]
        self.assertEqual((entry["transport"], entry["ssh_target"], entry["ssh_host_key"]), ("ssh", "admin@nas.lan", HOST_KEY))
        validate_registry(written[0])


if __name__ == "__main__":
    unittest.main()
