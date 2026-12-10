"""Hub configuration loading and bind-address resolution."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from support import ROOT, TAILNET, make_config

import labmon_config
from labmon_config import ConfigError, load_config, parse_config, resolve_bind


class ConfigTests(unittest.TestCase):
    def test_example_config_in_the_repo_is_valid(self):
        config = load_config(ROOT / "config/labmon.example.json")
        self.assertEqual((config.bind, config.port, config.hub_node), ("tailscale", 8187, "hub"))
        self.assertEqual(config.registry, ROOT / "config/nodes.json")  # relative to the config file
        self.assertEqual(config.hub_hostname, "hub.example-tailnet.ts.net")

    def test_defaults_and_home_expansion(self):
        config = parse_config({"tailnet_domain": TAILNET + ".", "hub_node": "hub", "node_user": "ops"}, Path("/srv/labmon"))
        self.assertEqual(config.tailnet_domain, TAILNET)
        self.assertEqual((config.bind, config.port, config.collector_port, config.poll_seconds), ("tailscale", 8187, 61208, 15))
        self.assertEqual(config.registry, Path("/srv/labmon/nodes.json"))
        self.assertEqual(config.state_dir, Path("~/.local/state/labmon").expanduser())

    def test_invalid_values_are_rejected(self):
        base = {"tailnet_domain": TAILNET, "hub_node": "hub", "node_user": "ops"}
        for change in ({"tailnet_domain": "bad domain"}, {"hub_node": "Hub!"}, {"node_user": "Root User"},
                       {"bind": "0.0.0.0.0"}, {"bind": "0.0.0.0"}, {"bind": "::"}, {"port": 70000}, {"port": "8187"}, {"poll_seconds": 1}, {"surprise": 1}):
            with self.subTest(change=change), self.assertRaises(ConfigError):
                parse_config({**base, **change}, Path("/tmp"))

    def test_missing_config_names_the_example(self):
        with tempfile.TemporaryDirectory() as temp, self.assertRaises(ConfigError) as caught:
            load_config(Path(temp) / "config.json")
        self.assertIn("labmon.example.json", str(caught.exception))

    def test_explicit_bind_address_is_used_as_is(self):
        with tempfile.TemporaryDirectory() as temp:
            self.assertEqual(resolve_bind(make_config(Path(temp))), "127.0.0.1")

    def test_tailscale_bind_reads_the_ipv4_and_fails_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            config = make_config(Path(temp), bind="tailscale")

        def runner(output, code=0):
            return lambda argv, **kwargs: subprocess.CompletedProcess(argv, code, output, "")
        with patch.object(labmon_config, "tailscale_binary", return_value="/usr/bin/tailscale"):
            self.assertEqual(resolve_bind(config, runner("192.0.2.5\n")), "192.0.2.5")
            for bad in (runner("", 1), runner("not-an-ip\n"), runner("fd7a::1\n")):
                with self.assertRaises(ConfigError):
                    resolve_bind(config, bad)
        with patch.object(labmon_config, "tailscale_binary", return_value=None), self.assertRaises(ConfigError):
            resolve_bind(config)

    def test_access_policy_is_optional_and_strict(self):
        base = {"tailnet_domain": TAILNET, "hub_node": "hub", "node_user": "ops"}
        self.assertFalse(parse_config(base, Path("/tmp")).access.enabled)
        access = parse_config({**base, "access": {"users": {"alice@example.com": "write", "*": "read", "local": "propose"}}}, Path("/tmp")).access
        self.assertEqual(dict(access.users), {"alice@example.com": "write", "*": "read", "local": "propose"})
        for bad in ({"users": {}}, {"users": {"tagged-devices": "write"}}, {"users": {"a@b.c": "admin"}}, {"users": {"a@b.c": "read"}, "extra": 1}, ["a@b.c"]):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                parse_config({**base, "access": bad}, Path("/tmp"))

    def test_access_policies_that_cannot_match_without_tailscale_are_reported(self):
        def problems(bind, users):
            with tempfile.TemporaryDirectory() as temp:
                config = make_config(Path(temp), bind=bind, **({"access": {"users": users}} if users else {}))
            return labmon_config.access_problems(config)
        # On Tailscale (by name or by a Tailscale address) every entry can match; without a policy nothing is locked.
        for bind in ("tailscale", "100.101.102.103", "fd7a:115c:a1e0::1"):
            with self.subTest(bind=bind):
                self.assertTrue(labmon_config.identifies_callers(bind))
                self.assertEqual(problems(bind, {"alice@example.com": "write", "*": "read"}), [])
        self.assertFalse(labmon_config.identifies_callers("192.168.1.10"))
        self.assertEqual(problems("192.168.1.10", None), [])
        # The installer's no-Tailscale default works: loopback with "local".
        self.assertEqual(problems("127.0.0.1", {"local": "write"}), [])
        # A LAN bind with any policy locks everyone out, "local" included.
        found = problems("192.168.1.10", {"local": "write"})
        self.assertEqual(len(found), 1)
        self.assertIn("nobody can open the dashboard", found[0][0])
        self.assertIn("127.0.0.1", found[0][1])
        self.assertIn("#without-tailscale", found[0][1])
        # Logins and "*" never match off Tailscale; with "local" on loopback the hub machine still gets in.
        found = problems("127.0.0.1", {"local": "write", "*": "read", "alice@example.com": "write"})
        self.assertEqual(len(found), 1)
        self.assertIn('"*", "alice@example.com"', found[0][0])
        self.assertNotIn("nobody", found[0][0])
        found = problems("127.0.0.1", {"alice@example.com": "write"})
        self.assertIn("nobody can open the dashboard", found[0][0])
        self.assertEqual(len(problems("10.0.0.5", {"*": "read"})), 2)

    def test_config_file_round_trip(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "config.json"
            path.write_text(json.dumps({"tailnet_domain": TAILNET, "hub_node": "hub", "node_user": "ops", "registry": "reg/nodes.json"}))
            self.assertEqual(load_config(path).registry, Path(temp).resolve() / "reg/nodes.json")


if __name__ == "__main__":
    unittest.main()
