"""Enrollment tests: no network, no live registry, no real SSH."""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from support import PUBKEY, TAILNET, make_config, node, nodekey, registry

import node_enroll
import prepare_node

NODEKEY = nodekey("a")
LOCKED = {"reachable": True, "locked": True}  # what a collector set up from a current bundle answers
SAFE_EXTRACT = {"filter": "data"} if hasattr(tarfile, "data_filter") else {}


class EnrollTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.config = make_config(self.root)
        self.config.registry.write_text(json.dumps(registry(node("alpha", 1))))

    def make_bundle(self, node_id="mac-dev", ttl_hours=24, **kwargs):
        return node_enroll.bundle(node_id, config=self.config, role="macOS builds", runtime="macos",
                                  ttl_hours=ttl_hours, pubkey=PUBKEY, **kwargs)

    def manifest_for(self, pending, **overrides):
        evidence = {
            "os": {"system": "Darwin", "release": "27.2.1", "arch": "arm64"},
            "hostname": "Mac-Dev.local",
            "tailscale_dns": f"mac-dev.{TAILNET}",
            "tailscale_ipv4": "192.0.2.9",
            "tailscale_public_key": NODEKEY,
            "ssh_host_keys": [{"type": "ED25519", "fingerprint": "SHA256:hostkey"}],
            "service_reader_sha256": pending["reader_sha256"],
            "collector": {"ok": True},
        }
        evidence.update(overrides)
        return {"schema": 1, "node_id": pending["node_id"], "nonce": pending["nonce"], "evidence": evidence}

    def peer(self, **overrides):
        return {"online": True, "public_key": NODEKEY, "tailscale_ip": "192.0.2.9", **overrides}


class BundleTests(EnrollTestBase):
    def test_bundle_contains_checksummed_payload_and_no_private_material(self):
        pending = self.make_bundle()
        archive = Path(pending["archive"])
        with tarfile.open(archive) as tar:
            names = tar.getnames()
            enrollment = json.load(tar.extractfile("onboard-mac-dev/enrollment.json"))
            blob = b"".join(tar.extractfile(m).read() for m in tar.getmembers() if m.isfile())
        for expected in ("README.md", "prepare_node.py", "payload/read_services.py", "payload/read_environments.py", "payload/glances-requirements.txt"):
            self.assertIn("onboard-mac-dev/" + expected, names)
        self.assertEqual(enrollment["nonce"], pending["nonce"])
        self.assertEqual(enrollment["tailnet"], {"dns_suffix": TAILNET, "collector_port": 61208})
        self.assertEqual(set(enrollment["payload"]), set(pending["payload"]))
        self.assertNotIn(b"PRIVATE KEY", blob)
        self.assertEqual(archive.stat().st_mode & 0o777, 0o600)

    def test_default_ssh_target_uses_config_node_user(self):
        self.assertEqual(self.make_bundle()["ssh_target"], f"labmon@mac-dev.{TAILNET}")
        self.assertEqual(self.make_bundle(node_id="other", ssh_target="other-alias")["ssh_target"], "other-alias")

    def test_bundle_works_before_a_registry_exists(self):
        self.config.registry.unlink()
        self.assertEqual(self.make_bundle()["node_id"], "mac-dev")

    def test_bundle_refuses_a_node_already_in_the_registry(self):
        with self.assertRaises(node_enroll.EnrollError):
            self.make_bundle(node_id="alpha")

    def test_bundle_rejects_unsafe_node_id_and_runtime(self):
        with self.assertRaises(node_enroll.EnrollError):
            self.make_bundle(node_id="../evil")
        with self.assertRaises(node_enroll.EnrollError):
            node_enroll.bundle("ok", config=self.config, role="x", runtime="vmware", pubkey=PUBKEY)

    def test_expired_bundle_cannot_be_enrolled(self):
        self.make_bundle(ttl_hours=-1)
        with self.assertRaises(node_enroll.EnrollError):
            node_enroll.load_pending(self.config.state_dir, "mac-dev")


class VerifyTests(EnrollTestBase):
    def test_matching_evidence_passes(self):
        pending = self.make_bundle()
        _, problems = node_enroll.verify(pending, self.manifest_for(pending), peer=self.peer(), known_prints={"SHA256:hostkey"}, collector_ok=LOCKED)
        self.assertEqual(problems, [])

    def test_each_mismatch_is_reported(self):
        pending = self.make_bundle()
        cases = [
            ({"manifest": {"nonce": "0" * 32}}, "nonce matches this bundle"),
            ({"peer": {"public_key": nodekey("b")}}, "Tailscale nodekey matches"),
            ({"peer": {"tailscale_ip": "192.0.2.10"}}, "Tailscale IPv4 matches"),
            ({"known": {"SHA256:other"}}, "SSH host key matches known_hosts"),
            ({"known": set()}, "SSH host key matches known_hosts"),
            ({"evidence": {"service_reader_sha256": "f" * 64}}, "service reader checksum matches bundle"),
            ({"collector": {"reachable": False, "locked": True}}, "collector reachable from hub"),
            ({"collector": {"reachable": True, "locked": False}}, "collector refuses requests without its password"),
            ({"collector": True}, "collector refuses requests without its password"),
            ({"no_peer": True}, "Tailscale peer online"),
        ]
        for change, expected in cases:
            with self.subTest(expected=expected):
                manifest = self.manifest_for(pending, **change.get("evidence", {}))
                manifest.update(change.get("manifest", {}))
                peer = None if change.get("no_peer") else self.peer(**change.get("peer", {}))
                _, problems = node_enroll.verify(pending, manifest, peer=peer, known_prints=change.get("known", {"SHA256:hostkey"}),
                                                 collector_ok=change.get("collector", LOCKED))
                self.assertIn(expected, problems)


class EnrollFlowTests(EnrollTestBase):
    def observe(self, pending, **manifest_overrides):
        return lambda: (self.manifest_for(pending, **manifest_overrides), self.peer(), {"SHA256:hostkey"}, LOCKED)

    def enroll(self, reader, observe):
        return node_enroll.enroll("mac-dev", config=self.config, reader=reader, observe=observe)

    def test_wrong_confirmation_leaves_registry_untouched(self):
        pending = self.make_bundle()
        before = self.config.registry.read_text()
        result = self.enroll(lambda prompt: "yes", self.observe(pending))
        self.assertEqual(result["blocked"], "not-approved")
        self.assertEqual(self.config.registry.read_text(), before)

    def test_closed_stdin_counts_as_not_approved(self):
        pending = self.make_bundle()

        def reader(prompt):
            raise EOFError
        self.assertEqual(self.enroll(reader, self.observe(pending))["blocked"], "not-approved")

    def test_subprocesses_never_inherit_stdin_so_they_cannot_eat_the_answer(self):
        seen = {}

        def fake_run(argv, **kwargs):
            seen.update(kwargs)
            return node_enroll.subprocess.CompletedProcess(argv, 0, b"", b"")
        with patch.object(node_enroll.subprocess, "run", fake_run):
            node_enroll.run(["ssh", "host", "cat", "x"])
        self.assertIs(seen.get("stdin"), node_enroll.subprocess.DEVNULL)

    def test_failed_verification_never_prompts_or_writes(self):
        pending = self.make_bundle()
        before = self.config.registry.read_text()

        def reader(prompt):
            raise AssertionError("must not prompt")
        result = self.enroll(reader, self.observe(pending, service_reader_sha256="0" * 64))
        self.assertEqual(result["blocked"], "verification-failed")
        self.assertEqual(self.config.registry.read_text(), before)

    def test_approval_registers_verified_identity_and_spends_nonce(self):
        pending = self.make_bundle()
        result = self.enroll(lambda prompt: "mac-dev", self.observe(pending))
        self.assertTrue(result["ok"])
        self.assertTrue(Path(result["backup"]).exists())
        row = next(r for r in json.loads(self.config.registry.read_text())["nodes"] if r["id"] == "mac-dev")
        self.assertEqual((row["tailscale_public_key"], row["tailscale_ipv4"], row["managed"]), (NODEKEY, "192.0.2.9", True))
        self.assertNotIn("ssh_target", row)  # default target is derived from the config
        self.assertEqual(self.config.registry.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(node_enroll.EnrollError):
            node_enroll.load_pending(self.config.state_dir, "mac-dev")


    def test_check_only_verifies_and_shows_the_summary_without_writing(self):
        pending = self.make_bundle()
        before = self.config.registry.read_text()

        def reader(prompt):
            raise AssertionError("must not prompt")
        result = node_enroll.enroll("mac-dev", config=self.config, reader=reader, observe=self.observe(pending), check_only=True)
        self.assertTrue(result["ok"] and result["checked"])
        self.assertTrue(any("mac-dev" in line for line in result["summary"]))
        self.assertIn("--yes", result["next"])
        self.assertEqual(self.config.registry.read_text(), before)
        node_enroll.load_pending(self.config.state_dir, "mac-dev")  # the nonce is not spent


class PrepareNodeTests(EnrollTestBase):
    def extracted(self):
        pending = self.make_bundle()
        with tarfile.open(pending["archive"]) as tar:
            tar.extractall(self.root / "device", **SAFE_EXTRACT)
        return self.root / "device" / "onboard-mac-dev"

    def test_tampered_payload_is_refused(self):
        bundle = self.extracted()
        enrollment = prepare_node.load_enrollment(bundle)
        prepare_node.verify_payload(enrollment, bundle)
        (bundle / "payload/read_services.py").write_text("print('evil')\n")
        with self.assertRaises(prepare_node.PrepareError):
            prepare_node.verify_payload(enrollment, bundle)

    def test_expired_enrollment_is_refused_on_device(self):
        bundle = self.extracted()
        document = json.loads((bundle / "enrollment.json").read_text())
        document["expires_at"] = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=1)).isoformat()
        (bundle / "enrollment.json").write_text(json.dumps(document))
        with self.assertRaises(prepare_node.PrepareError):
            prepare_node.load_enrollment(bundle)

    def test_authorized_key_install_is_idempotent_and_private(self):
        home = self.root / "home"
        (home / ".ssh").mkdir(parents=True)
        (home / ".ssh/authorized_keys").write_text("ssh-ed25519 AAAAexisting other")
        with patch.object(prepare_node, "HOME", home):
            self.assertEqual(prepare_node.install_authorized_key({"coordinator_pubkey": PUBKEY}), "added")
            self.assertEqual(prepare_node.install_authorized_key({"coordinator_pubkey": PUBKEY}), "present")
        lines = (home / ".ssh/authorized_keys").read_text().splitlines()
        self.assertEqual(lines[0], "ssh-ed25519 AAAAexisting other")
        manifest = home / ".local/state/labmon-agent/manifest.json"
        self.assertEqual(lines[1], f'restrict,command="cat {manifest}" {PUBKEY}')  # no shell for the hub's key
        self.assertEqual((home / ".ssh/authorized_keys").stat().st_mode & 0o777, 0o600)

    def test_service_reader_install_keeps_an_existing_list(self):
        bundle = self.extracted()
        agent, services = self.root / "agent", self.root / "cfg/services.json"
        services.parent.mkdir()
        services.write_text('{"services": []}\n')
        with patch.object(prepare_node, "AGENT_DIR", agent), patch.object(prepare_node, "SERVICES_CONFIG", services):
            result = prepare_node.install_service_reader(bundle)
            conf = prepare_node.glances_conf()
        self.assertFalse(result["created"])
        self.assertEqual(services.read_text(), '{"services": []}\n')
        self.assertEqual((agent / "read_services.py").stat().st_mode & 0o777, 0o700)
        self.assertIn("[amp_services]", conf)
        self.assertIn("[amp_projects]", conf)
        self.assertEqual((agent / "read_environments.py").stat().st_mode & 0o777, 0o700)
        self.assertIn(f"{agent}/read_services.py --config {services}", conf)

    def test_collector_binds_only_the_tailscale_address(self):
        argv = prepare_node.glances_command({"tailnet": {"collector_port": 61208}}, "192.0.2.9")
        self.assertEqual(argv[argv.index("-B") + 1], "192.0.2.9")
        self.assertIn("--disable-webui", argv)
        self.assertIn("--disable-process", argv)
        # Nothing reads Glances' in-memory history; keeping it only grows RSS.
        self.assertIn("--disable-history", argv)
        plist = prepare_node.launchd_plist(argv)
        self.assertIn("<string>192.0.2.9</string>", plist)
        self.assertIn(prepare_node.LAUNCHD_LABEL, plist)
        self.assertIn("ProtectHome=read-only", prepare_node.systemd_unit(argv))

    def test_preflight_reports_tailscale_name_mismatch(self):
        enrollment = {"node_id": "mac-dev", "coordinator_pubkey": PUBKEY, "tailnet": {"dns_suffix": TAILNET}}
        joined = {"ok": True, "dns_name": f"other.{TAILNET}", "ipv4": "192.0.2.9", "public_key": NODEKEY}
        with patch.object(prepare_node, "tailscale_self", return_value=joined), \
             patch.object(prepare_node, "ssh_host_keys", return_value=[{"type": "ED25519", "fingerprint": "SHA256:x"}]):
            result = prepare_node.check(enrollment)
        self.assertFalse(result["ok"])
        self.assertIn(f"mac-dev.{TAILNET}", result["problems"][0])


if __name__ == "__main__":
    unittest.main()
