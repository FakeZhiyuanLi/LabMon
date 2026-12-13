"""Registry validation, Tailscale comparison and retire tests (no network)."""
import json
from pathlib import Path
import tempfile
import unittest

from support import TAILNET, make_config, node, nodekey, registry

from node_registry import (RegistryError, check_tailscale, load_registry, peer_map, registry_with_node, retire,
                           ssh_target, validate_registry)


def status(*peers):
    return {"Peer": {str(index): peer for index, peer in enumerate(peers)}}


def peer(name, ip, key, online=True):
    # Tailscale may list the IPv6 address first.
    return {"DNSName": f"{name}.{TAILNET}.", "HostName": name, "TailscaleIPs": ["fd7a:115c:a1e0::1", ip], "PublicKey": key, "Online": online}


class ValidateTests(unittest.TestCase):
    def test_empty_registry_is_valid(self):
        validate_registry({"schema": 1, "nodes": []})

    def test_example_registry_in_the_repo_is_valid_and_empty(self):
        document = load_registry(Path(__file__).resolve().parents[1] / "config/nodes.example.json")
        self.assertEqual(document["nodes"], [])

    def test_rejects_bad_records(self):
        cases = {
            "bad id": registry(node("Bad_Id", 1)),
            "duplicate id": registry(node("alpha", 1), node("alpha", 2, hostname="other")),
            "duplicate ip": registry(node("alpha", 1), node("beta", 2, tailscale_ipv4="192.0.2.1")),
            "duplicate key": registry(node("alpha", 1), node("beta", 17)),
            "ipv6 address": registry(node("alpha", 1, tailscale_ipv4="fd7a::1")),
            "bad nodekey": registry(node("alpha", 1, tailscale_public_key="nodekey:xyz")),
            "bad runtime": registry(node("alpha", 1, runtime="vmware")),
            "bad ssh target": registry(node("alpha", 1, ssh_target="a b")),
            "no role": registry(node("alpha", 1, role="")),
            "tags not a list": registry(node("alpha", 1, tags="rack")),
            "upper-case tag": registry(node("alpha", 1, tags=["Rack"])),
            "tag with a space": registry(node("alpha", 1, tags=["rack a"])),
            "duplicate tag": registry(node("alpha", 1, tags=["gpu", "gpu"])),
            "too many tags": registry(node("alpha", 1, tags=[f"t{i}" for i in range(17)])),
            "nodes not a list": {"schema": 1, "nodes": {}},
            "wrong schema": {"schema": 2, "nodes": []},
        }
        for name, document in cases.items():
            with self.subTest(name), self.assertRaises(RegistryError):
                validate_registry(document)

    def test_tags_are_optional_lowercase_labels(self):
        validate_registry(registry(node("alpha", 1, tags=["rack-a", "gpu", "site.home", "tier_2"]), node("beta", 2, tags=[]), node("gamma", 3)))

    def test_unmanaged_record_may_omit_identity(self):
        validate_registry(registry(node("pending", 1, managed=False, tailscale_ipv4=None, tailscale_public_key=None)))
        with self.assertRaises(RegistryError):
            validate_registry(registry(node("managed", 1, tailscale_public_key=None)))

    def test_ssh_target_defaults_to_node_user_at_tailnet_name(self):
        with tempfile.TemporaryDirectory() as temp:
            config = make_config(Path(temp))
        self.assertEqual(ssh_target(node("alpha", 1), config), f"labmon@alpha.{TAILNET}")
        self.assertEqual(ssh_target(node("alpha", 1, ssh_target="alpha-admin"), config), "alpha-admin")


class TailscaleTests(unittest.TestCase):
    def test_peer_map_picks_ipv4_even_when_listed_second(self):
        peers = peer_map(status(peer("alpha", "192.0.2.1", nodekey("1"))))
        self.assertEqual(peers[f"alpha.{TAILNET}"]["tailscale_ip"], "192.0.2.1")

    def test_check_reports_each_state_and_unregistered_peers(self):
        document = registry(node("alpha", 1), node("beta", 2), node("gamma", 3), node("delta", 4), node("eps", 5))
        observed = status(
            peer("alpha", "192.0.2.1", nodekey("1")),
            peer("beta", "192.0.2.2", nodekey("2"), online=False),
            peer("gamma", "192.0.2.3", nodekey("f")),
            peer("delta", "192.0.2.44", nodekey("4")),
            peer("stranger", "192.0.2.99", nodekey("9")),
        )
        result = check_tailscale(document, observed, TAILNET)
        self.assertEqual({row["id"]: row["state"] for row in result["nodes"]},
                         {"alpha": "ok", "beta": "offline", "gamma": "identity_changed", "delta": "address_changed", "eps": "missing"})
        self.assertEqual([p["dns"] for p in result["unregistered_peers"]], [f"stranger.{TAILNET}"])


class ChangeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "nodes.json"
        self.path.write_text(json.dumps(registry(node("alpha", 1))))
        self.state = Path(self.temp.name) / "state"

    def test_registry_with_node_is_a_validated_copy(self):
        original = load_registry(self.path)
        updated = registry_with_node(original, node("beta", 2))
        self.assertEqual([n["id"] for n in original["nodes"]], ["alpha"])
        self.assertEqual([n["id"] for n in updated["nodes"]], ["alpha", "beta"])
        with self.assertRaises(RegistryError):
            registry_with_node(original, node("alpha", 3))

    def test_retire_is_a_dry_run_unless_applied(self):
        before = self.path.read_text()
        result = retire("alpha", registry_path=self.path, state_dir=self.state)
        self.assertFalse(result["applied"])
        self.assertEqual(self.path.read_text(), before)

    def test_retire_apply_keeps_the_record_with_a_backup_and_receipt(self):
        result = retire("alpha", registry_path=self.path, state_dir=self.state, apply=True)
        row = load_registry(self.path)["nodes"][0]
        self.assertEqual((row["id"], row["managed"]), ("alpha", False))
        self.assertTrue(Path(result["backup"]).exists())
        self.assertTrue(Path(result["receipt"]).exists())
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(RegistryError):
            retire("missing", registry_path=self.path, state_dir=self.state)


if __name__ == "__main__":
    unittest.main()
