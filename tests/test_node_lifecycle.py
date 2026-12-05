"""After day one: update bundles for enrolled nodes, key removal with an old bundle, and adding a node again."""
from __future__ import annotations

import datetime as dt
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from support import PUBKEY, make_config, node, registry

from collector_auth import password_of, remember
import node_enroll
import node_registry
import prepare_node
from test_collector_auth import glances_accepts
from test_ssh_nodes import ssh_node

SAFE_EXTRACT = {"filter": "data"} if hasattr(tarfile, "data_filter") else {}


def enrollment_of(pending):
    with tarfile.open(pending["archive"]) as tar:
        return json.load(tar.extractfile(f"onboard-{pending['node_id']}/enrollment.json"))


class HubSide(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.config = make_config(self.root)
        self.write(node("alpha", 1), node("old", 2, managed=False, retired_at="2026-11-01T00:00:00Z"),
                   ssh_node("vps", "admin@vps.lan"))

    def write(self, *nodes):
        self.config.registry.write_text(json.dumps(registry(*nodes)))

    def test_an_update_bundle_keeps_the_collector_password(self):
        remember(self.config.collector_passwords, "alpha", "s3cret-password")
        pending = node_enroll.update_bundle("alpha", config=self.config, pubkey=PUBKEY)
        enrollment = enrollment_of(pending)
        self.assertEqual((pending["purpose"], pending["rekeyed"]), ("update", False))
        self.assertEqual(enrollment["purpose"], "update")
        self.assertTrue(glances_accepts(enrollment["collector_auth"]["hash"], "s3cret-password"))
        self.assertEqual(password_of(self.config.collector_passwords, "alpha"), "s3cret-password")
        self.assertIn("read_processes.py", enrollment["payload"])
        self.assertIn("prepare_node.py update", " ".join(pending["next"]))

    def test_rekey_or_a_missing_password_gives_a_new_one(self):
        remember(self.config.collector_passwords, "alpha", "old-password")
        pending = node_enroll.update_bundle("alpha", config=self.config, rekey=True, pubkey=PUBKEY)
        fresh = password_of(self.config.collector_passwords, "alpha")
        self.assertTrue(pending["rekeyed"])
        self.assertNotEqual(fresh, "old-password")
        self.assertTrue(glances_accepts(enrollment_of(pending)["collector_auth"]["hash"], fresh))
        self.write(node("alpha", 1), node("beta", 4))
        self.assertTrue(node_enroll.update_bundle("beta", config=self.config, pubkey=PUBKEY)["rekeyed"])
        self.assertIsNotNone(password_of(self.config.collector_passwords, "beta"))

    def test_update_bundles_are_refused_where_they_cannot_apply(self):
        for ident, words in (("nope", "not registered"), ("old", "retired"), ("vps", "over SSH")):
            with self.subTest(ident=ident), self.assertRaisesRegex(node_enroll.EnrollError, words):
                node_enroll.update_bundle(ident, config=self.config, pubkey=PUBKEY)

    def test_enroll_refuses_an_update_bundle_and_bundle_points_to_the_right_command(self):
        node_enroll.update_bundle("alpha", config=self.config, pubkey=PUBKEY)
        with self.assertRaisesRegex(node_enroll.EnrollError, "update bundle"):
            node_enroll.enroll("alpha", config=self.config, observe=lambda: None)
        with self.assertRaisesRegex(node_enroll.EnrollError, "update-bundle alpha"):
            node_enroll.bundle("alpha", config=self.config, role="x", pubkey=PUBKEY)
        with self.assertRaisesRegex(node_enroll.EnrollError, "node_registry.py remove old"):
            node_enroll.bundle("old", config=self.config, role="x", pubkey=PUBKEY)

    def test_a_retired_node_can_be_removed_and_added_again(self):
        state = self.config.state_dir / "registry"
        with self.assertRaisesRegex(node_registry.RegistryError, "retire it first"):
            node_registry.remove("alpha", registry_path=self.config.registry, state_dir=state)
        dry = node_registry.remove("old", registry_path=self.config.registry, state_dir=state)
        self.assertFalse(dry["applied"])
        self.assertIn("old", [n["id"] for n in node_registry.load_registry(self.config.registry)["nodes"]])
        done = node_registry.remove("old", registry_path=self.config.registry, state_dir=state, apply=True)
        self.assertTrue(done["applied"] and done["backup"] and done["receipt"])
        self.assertNotIn("old", [n["id"] for n in node_registry.load_registry(self.config.registry)["nodes"]])
        self.assertEqual(node_enroll.bundle("old", config=self.config, role="again", pubkey=PUBKEY)["node_id"], "old")


class NodeSide(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.config = make_config(self.root)
        self.config.registry.write_text(json.dumps(registry(node("alpha", 1))))
        self.home = self.root / "home"
        (self.home / ".ssh").mkdir(parents=True)

    def unpack(self, pending, expires=None):
        target = self.root / f"unpacked-{pending['nonce'][:6]}"
        with tarfile.open(pending["archive"]) as tar:
            tar.extractall(target, **SAFE_EXTRACT)
        folder = target / f"onboard-{pending['node_id']}"
        if expires:
            path = folder / "enrollment.json"
            path.write_text(json.dumps({**json.loads(path.read_text()), "expires_at": expires}))
        return folder

    def main(self, folder, *argv):
        out = io.StringIO()
        with patch.object(prepare_node, "BUNDLE", folder), patch.object(prepare_node, "HOME", self.home), redirect_stdout(out):
            code = prepare_node.main(list(argv))
        return code, json.loads(out.getvalue())

    def test_remove_key_works_with_an_expired_bundle_but_install_does_not(self):
        pending = node_enroll.bundle("nas", config=self.config, role="Storage", pubkey=PUBKEY)
        folder = self.unpack(pending, expires="2020-01-01T00:00:00+00:00")
        keys = self.home / ".ssh/authorized_keys"
        keys.write_text("ssh-ed25519 OWNERKEY me@laptop\n" + prepare_node.restricted_key_line(PUBKEY) + "\n")
        code, result = self.main(folder, "remove-key")
        self.assertEqual((code, result["removed"]), (0, 1))
        self.assertEqual(keys.read_text(), "ssh-ed25519 OWNERKEY me@laptop\n")
        code, result = self.main(folder, "install")
        self.assertEqual(code, 1)
        self.assertIn("update-bundle nas", result["error"])

    def test_update_reinstalls_without_touching_ssh_keys(self):
        remember(self.config.collector_passwords, "alpha", "pw")
        folder = self.unpack(node_enroll.update_bundle("alpha", config=self.config, pubkey=PUBKEY))
        enrollment = prepare_node.load_enrollment(folder)
        preflight = {"ok": True, "problems": [], "tailscale": {"ipv4": "192.0.2.1", "dns_name": "alpha.example.ts.net"}}
        calls = []
        with patch.object(prepare_node, "check", return_value=preflight), \
                patch.object(prepare_node, "STATE_DIR", self.root / "state-node"), \
                patch.object(prepare_node, "install_service_reader", lambda bundle: calls.append("readers") or {"reader": "x"}), \
                patch.object(prepare_node, "install_glances", lambda e, ip, bundle, dns_name="": calls.append(("glances", ip, dns_name)) or {"manager": "systemd"}), \
                patch.object(prepare_node, "collector_probe", return_value={"ok": True}), \
                patch.object(prepare_node, "install_authorized_key", side_effect=AssertionError("must not touch keys")):
            result = prepare_node.update(enrollment, folder)
        self.assertEqual(calls, ["readers", ("glances", "192.0.2.1", "alpha.example.ts.net")])
        self.assertEqual(result["updated"], "alpha")
        with self.assertRaisesRegex(prepare_node.PrepareError, "update bundle"):
            prepare_node.install(enrollment, folder)
        with self.assertRaisesRegex(prepare_node.PrepareError, "update bundle"):
            prepare_node.manifest(enrollment)
        fresh = self.unpack(node_enroll.bundle("nas", config=self.config, role="Storage", pubkey=PUBKEY))
        with self.assertRaisesRegex(prepare_node.PrepareError, "enrollment bundle"):
            prepare_node.update(prepare_node.load_enrollment(fresh), fresh)


if __name__ == "__main__":
    unittest.main()
