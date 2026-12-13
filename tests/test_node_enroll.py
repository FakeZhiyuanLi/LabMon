"""Enrollment tests: no network, no live registry, no real SSH."""
from __future__ import annotations

import datetime as dt
import json
import subprocess
from pathlib import Path
import shutil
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

    def test_an_unreachable_collector_points_at_firewalls_too(self):
        pending = self.make_bundle()
        observe = lambda: (self.manifest_for(pending), self.peer(), {"SHA256:hostkey"}, {"reachable": False, "locked": True})
        result = node_enroll.enroll("mac-dev", config=self.config, observe=observe, check_only=True)
        self.assertEqual(result["blocked"], "verification-failed")
        self.assertIn("collector reachable from hub", result["problems"])
        for words in ("firewall", "ufw", "NixOS", "prepare_node.py check", str(self.config.collector_port)):
            self.assertIn(words, result["hint"])
        result = self.enroll(lambda prompt: "mac-dev", self.observe(pending, service_reader_sha256="0" * 64))
        self.assertNotIn("hint", result)  # only for the collector check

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
        unit = prepare_node.systemd_unit(argv)
        self.assertIn("NoNewPrivileges=true", unit)
        self.assertIn("MemoryMax=256M", unit)
        self.assertIn("--disable-check-update", argv)  # the node asks PyPI nothing

    def test_collector_answers_only_to_its_own_tailnet_address(self):
        conf = prepare_node.glances_conf(hosts=("192.0.2.9", f"nas.{TAILNET}", "", "bad host\nx=1"))
        self.assertIn(f"[outputs]\nwebui_allowed_hosts=192.0.2.9,nas.{TAILNET}\n\n", conf)
        self.assertTrue(prepare_node.glances_conf().startswith("[outputs]\n\n"))

    def test_glances_pins_are_complete_and_safe_on_current_pythons(self):
        text = (prepare_node.BUNDLE / "glances-requirements.txt").read_text()
        self.assertEqual(node_enroll.payload_files()["glances-requirements.txt"], text.encode())
        requirements = [block.split() for block in text.replace("\\\n", " ").splitlines() if block.strip() and not block.startswith("#")]
        self.assertGreater(len(requirements), 20)
        for words in requirements:
            with self.subTest(requirement=words[0]):
                self.assertRegex(words[0], r"^[A-Za-z0-9_.-]+==[0-9][A-Za-z0-9.]*$")  # an exact version
                self.assertTrue(any(word.startswith("--hash=sha256:") for word in words))  # and its files' hashes
        glances = {" ".join(words[1:words.index(next(w for w in words if w.startswith("--hash")))]): words[0] for words in requirements
                   if words[0].startswith("glances==")}
        self.assertEqual(len(glances), 2)
        for marker, pin in glances.items():
            version = tuple(int(part) for part in pin.split("==")[1].split("."))
            if "< '3.10'" in marker:
                self.assertEqual(version, (4, 4, 1))  # all that Python 3.9 can run; prepare_node warns about it
            else:
                self.assertIn(">= '3.10'", marker)
                self.assertGreaterEqual(version, (4, 5, 6))  # the first release with every known advisory fixed

    def test_collector_prefers_a_python_that_can_run_a_safe_glances(self):
        with patch.object(prepare_node.shutil, "which", side_effect=lambda name, path=None: f"/opt/py/{name}" if name == "python3.12" else None), \
             patch.object(prepare_node, "python_version", return_value=(3, 12)):
            self.assertEqual(prepare_node.collector_python((3, 9)), ("/opt/py/python3.12", (3, 12)))
            self.assertEqual(prepare_node.collector_python((3, 11)), (prepare_node.sys.executable, (3, 11)))
        with patch.object(prepare_node.shutil, "which", return_value=None):
            self.assertEqual(prepare_node.collector_python((3, 9)), (prepare_node.sys.executable, (3, 9)))

    def install_collector(self, venv_python, chosen, lib=None, imports_fail=False):
        """Run install_glances with a venv on ``venv_python`` (None: no venv) while ``chosen`` is the best interpreter.
        ``lib``: the venv's lib/pythonX.Y (default: venv_python's); ``imports_fail``: its pip or Glances is broken."""
        agent, calls = self.root / "agent", []
        shutil.rmtree(agent, ignore_errors=True)
        if venv_python:
            (agent / "venv/bin").mkdir(parents=True)
            (agent / "venv/bin/pip").write_text("")
            (agent / "venv/bin/glances").write_text("")
            (agent / "venv/lib" / ("python%d.%d" % (lib or venv_python))).mkdir(parents=True)

        def run(argv, timeout=None):
            calls.append([str(word) for word in argv])
            failed = imports_fail and argv[1:2] == ["-c"] and "import pip" in argv[2]
            return prepare_node.subprocess.CompletedProcess(argv, 1 if failed else 0, "", "")
        with patch.object(prepare_node, "AGENT_DIR", agent), patch.object(prepare_node, "HOME", self.root), \
             patch.object(prepare_node, "run", run), patch.object(prepare_node, "is_macos", return_value=False), \
             patch.object(prepare_node, "python_version", return_value=venv_python), \
             patch.object(prepare_node, "collector_python", return_value=chosen):
            result = prepare_node.install_glances({"tailnet": {"collector_port": 61208}}, "192.0.2.9", dns_name=f"nas.{TAILNET}")
        return result, calls

    def test_an_old_collector_is_rebuilt_on_a_newer_python_and_restarted(self):
        result, calls = self.install_collector((3, 9), ("/opt/py/python3.12", (3, 12)))
        self.assertIn(["/opt/py/python3.12", "-m", "venv", "--clear"], [call[:4] for call in calls])
        pip = next(call for call in calls if call[0].endswith("venv/bin/pip"))
        self.assertIn("--require-hashes", pip)
        self.assertIn(["systemctl", "--user", "restart", prepare_node.SYSTEMD_UNIT], calls)
        self.assertEqual(result["python"], "3.12")
        self.assertNotIn("warning", result)

    def test_a_current_collector_is_kept_and_only_brought_to_the_pins(self):
        result, calls = self.install_collector((3, 12), ("/opt/py/python3.13", (3, 13)))
        self.assertFalse(any("venv" in call[:3] and "-m" in call for call in calls))  # no rebuild
        self.assertTrue(any(call[0].endswith("venv/bin/pip") for call in calls))
        self.assertEqual(result["python"], "3.12")

    def test_a_venv_broken_by_a_python_upgrade_is_rebuilt(self):
        # python3 went from 3.12 to 3.13 under the venv: its python runs, but its packages are in lib/python3.12.
        result, calls = self.install_collector((3, 13), ("/usr/bin/python3.13", (3, 13)), lib=(3, 12))
        self.assertEqual(calls[0][:4], ["/usr/bin/python3.13", "-m", "venv", "--clear"])
        self.assertEqual(result["python"], "3.13")
        # its interpreter imports neither pip nor Glances any more
        result, calls = self.install_collector((3, 12), ("/usr/bin/python3.12", (3, 12)), imports_fail=True)
        self.assertTrue(any(call[1:4] == ["-m", "venv", "--clear"] for call in calls))
        # and the interpreter is gone altogether
        result, calls = self.install_collector(None, ("/usr/bin/python3.13", (3, 13)))
        self.assertEqual(calls[0][1:4], ["-m", "venv", "--clear"])

    def test_a_working_venv_is_checked_by_importing_pip_and_glances(self):
        result, calls = self.install_collector((3, 12), ("/usr/bin/python3.12", (3, 12)))
        self.assertIn(["-c", "import pip, glances"], [call[1:3] for call in calls])
        self.assertFalse(any(call[1:4] == ["-m", "venv", "--clear"] for call in calls))

    def test_the_venv_points_at_the_versioned_interpreter(self):
        with tempfile.TemporaryDirectory() as temp:
            bin_dir = Path(temp) / "bin"
            bin_dir.mkdir()
            (bin_dir / "python3.12").write_text("")
            (bin_dir / "python3").symlink_to("python3.12")
            self.assertEqual(prepare_node.versioned_python(bin_dir / "python3", (3, 12)), str(bin_dir / "python3.12"))
            self.assertEqual(prepare_node.versioned_python(bin_dir / "python3.12", (3, 12)), str(bin_dir / "python3.12"))
            # a python3 with no versioned name next to it: its real file, when that has one
            other = Path(temp) / "other"
            other.mkdir()
            (other / "python3").symlink_to(bin_dir / "python3.12")
            self.assertEqual(prepare_node.versioned_python(other / "python3", (3, 13)), str((bin_dir / "python3.12").resolve()))
            (other / "plain").write_text("")
            self.assertEqual(prepare_node.versioned_python(other / "plain", (3, 12)), str(other / "plain"))

    def test_the_service_unit_is_not_sandboxed_into_a_user_namespace(self):
        # PrivateTmp, ProtectSystem and ProtectHome in a user unit put Glances in a user namespace, where other users'
        # processes show as nobody and rootless Podman cannot run.
        unit = prepare_node.systemd_unit(["/a/venv/bin/glances", "-w"])
        for directive in ("PrivateTmp", "ProtectSystem", "ProtectHome", "PrivateUsers"):
            self.assertNotIn(directive, unit)
        self.assertIn("NoNewPrivileges=true", unit)
        pre = next(line for line in unit.splitlines() if line.startswith("ExecStartPre="))
        self.assertIn(f"{prepare_node.AGENT_DIR}/venv/bin/python -c \"import glances\" ||", pre)
        self.assertIn("prepare_node.py update", pre)
        message = pre.split("echo ", 1)[1]
        for character in "$%'\\":
            self.assertNotIn(character, message.rsplit("'", 1)[0])  # systemd would expand or unquote these

    def test_python_3_9_still_installs_but_says_what_is_wrong(self):
        result, calls = self.install_collector(None, (prepare_node.sys.executable, (3, 9)))
        self.assertEqual(calls[0][1:4], ["-m", "venv", "--clear"])
        self.assertIn("Glances 4.4.1", result["warning"])
        self.assertIn("Python 3.10", result["warning"])

    def test_preflight_reports_tailscale_name_mismatch(self):
        enrollment = {"node_id": "mac-dev", "coordinator_pubkey": PUBKEY, "tailnet": {"dns_suffix": TAILNET}}
        joined = {"ok": True, "dns_name": f"other.{TAILNET}", "ipv4": "192.0.2.9", "public_key": NODEKEY}
        with patch.object(prepare_node, "tailscale_self", return_value=joined), \
             patch.object(prepare_node, "ssh_host_keys", return_value=[{"type": "ED25519", "fingerprint": "SHA256:x"}]):
            result = prepare_node.check(enrollment)
        self.assertFalse(result["ok"])
        self.assertIn(f"mac-dev.{TAILNET}", result["problems"][0])

    def test_preflight_names_what_the_collector_would_lack_before_installing(self):
        failing = {("systemctl",), ("curses",)}

        def run(argv, timeout=None):
            key = ("systemctl",) if argv[0] == "systemctl" else ("curses",) if "import curses" in argv else ("ok",)
            return subprocess.CompletedProcess(argv, 1 if key in failing else 0, "", "")
        with patch.object(prepare_node, "is_macos", return_value=False), patch.object(prepare_node, "run", run), \
             patch.object(prepare_node, "collector_python", return_value=("/usr/bin/python3", (3, 13))), \
             patch.object(prepare_node.platform, "machine", return_value="armv6l"):
            problems = prepare_node.host_problems()
        self.assertEqual(len(problems), 3)
        self.assertIn("ssh-add", problems[0])                 # no systemd user session: use the SSH path
        self.assertIn("python313-curses", problems[1])        # openSUSE's package for this Python
        self.assertIn("ARMv6", problems[2])
        with patch.object(prepare_node, "is_macos", return_value=True):
            self.assertEqual(prepare_node.host_problems(), [])

    ZONES = {"public": ("default", "ssh dhcpv6-client", ""), "trusted": ("ACCEPT", "", ""),
             "FedoraWorkstation": ("default", "dhcpv6-client ssh samba-client", "1025-65535/udp 1025-65535/tcp"),
             "udp-only": ("default", "", "1025-65535/udp 61208/udp"), "exact": ("%%REJECT%%", "", "22/tcp 61208/tcp")}

    # `firewall-cmd --info-zone=FedoraWorkstation` on a Fedora 43 Workstation (firewalld 2.4.4), as printed.
    FEDORA_INFO = ("FedoraWorkstation (default, active)\n  target: default\n  ingress-priority: 0\n  egress-priority: 0\n"
                   "  icmp-block-inversion: no\n  interfaces: wlp0s20f3\n  sources: \n"
                   "  services: dhcpv6-client samba-client ssh\n  ports: 1025-65535/udp 1025-65535/tcp\n  protocols: \n"
                   "  forward: yes\n  masquerade: no\n  forward-ports: \n  source-ports: \n  icmp-blocks: \n  rich rules: \n")

    def firewall(self, active=(), zone="public", ufw=None, nixos=False, default="public", info_fails=False, info=None):
        """firewall_warning with ``active`` systemd units, firewalld's zone for tailscale0 (None: in no zone, so the
        ``default`` zone), ufw.conf text and /etc/NIXOS. ``info_fails``: a user firewalld will not answer. ``info``:
        the exact --info-zone output to use instead of one built from ZONES."""
        calls = []

        def run(argv, timeout=None):
            calls.append(argv)
            if argv[:2] == ["systemctl", "is-active"]:
                return subprocess.CompletedProcess(argv, 0 if argv[-1] in active else 3, "", "")
            if argv == ["firewall-cmd", "--get-zone-of-interface=tailscale0"]:
                return subprocess.CompletedProcess(argv, 0, zone + "\n", "") if zone else \
                    subprocess.CompletedProcess(argv, 2, "no zone\n", "")
            if argv == ["firewall-cmd", "--get-default-zone"]:
                return subprocess.CompletedProcess(argv, 0, default + "\n", "")
            if argv[0] == "firewall-cmd" and any(arg.startswith("--info-zone") for arg in argv):
                if len(argv) != 2 or not argv[1].startswith("--info-zone="):  # what firewall-cmd itself refuses
                    return subprocess.CompletedProcess(argv, 2, "", "firewall-cmd: error: argument --info-zone: expected one argument")
                if info_fails:
                    return subprocess.CompletedProcess(argv, 11, "", "Authorization failed.")
                if info is not None:
                    return subprocess.CompletedProcess(argv, 0, info, "")
                name = argv[1].split("=", 1)[1]
                target, services, ports = self.ZONES[name]
                text = (f"{name} (active)\n  target: {target}\n  icmp-block-inversion: no\n  interfaces: tailscale0\n"
                        f"  sources: \n  services: {services}\n  ports: {ports}\n  protocols: \n  forward: yes\n")
                return subprocess.CompletedProcess(argv, 0, text, "")
            return subprocess.CompletedProcess(argv, 127, "", "not found")
        ufw_config = self.root / "ufw.conf"
        if ufw is not None:
            ufw_config.write_text(ufw)
        mark = self.root / "NIXOS"
        if nixos:
            mark.write_text("")
        with patch.object(prepare_node, "is_macos", return_value=False), patch.object(prepare_node, "run", run), \
             patch.object(prepare_node, "UFW_CONFIG", ufw_config), patch.object(prepare_node, "NIXOS_MARK", mark):
            warning = prepare_node.firewall_warning(61208)
        ufw_config.unlink(missing_ok=True)
        mark.unlink(missing_ok=True)
        return warning, calls

    def test_preflight_names_an_active_firewall_and_the_fix(self):
        warning, calls = self.firewall(active=("firewalld",))
        self.assertIn("61208/tcp", warning)
        self.assertIn("sudo firewall-cmd --permanent --zone=public --add-port=61208/tcp && sudo firewall-cmd --reload", warning)
        self.assertNotIn("trusted", warning)  # only the collector port, not every port on tailscale0
        self.assertTrue(all(argv[0] in ("systemctl", "firewall-cmd") for argv in calls))  # only status queries
        self.assertIsNone(self.firewall(active=("firewalld",), zone="trusted")[0])  # tailscale0 already trusted
        warning = self.firewall(active=("firewalld",), zone=None)[0]  # no zone: the default one
        self.assertIn("blocks the hub", warning)
        self.assertIn("--zone=public --add-port=61208/tcp", warning)
        self.assertIn("blocks the hub", self.firewall(active=("firewalld",), zone="udp-only")[0])

    def test_firewalld_that_already_admits_the_port_gets_no_warning(self):
        # Fedora Workstation's default zone opens 1025-65535/tcp, so a working node must not be told to trust tailscale0.
        warning, calls = self.firewall(active=("firewalld",), zone="FedoraWorkstation")
        self.assertIsNone(warning)
        self.assertIn(["firewall-cmd", "--info-zone=FedoraWorkstation"], calls)
        self.assertIsNone(self.firewall(active=("firewalld",), zone="exact")[0])  # 61208/tcp listed on its own
        self.assertIsNone(self.firewall(active=("firewalld",), zone=None, default="FedoraWorkstation")[0])
        warning = self.firewall(active=("firewalld",), zone="FedoraWorkstation", info_fails=True)[0]
        self.assertIn("could not tell whether", warning)  # says so plainly instead of claiming a block
        self.assertNotIn("blocks the hub", warning)
        self.assertIn("--zone=FedoraWorkstation --add-port=61208/tcp", warning)
        self.assertIn("sudo ufw allow in on tailscale0 to any port 61208 proto tcp",
                      self.firewall(ufw="# ufw.conf\nENABLED=yes\nLOGLEVEL=low\n")[0])
        self.assertIsNone(self.firewall(ufw="ENABLED=no\n")[0])
        warning = self.firewall(active=("firewall",), nixos=True)[0]
        self.assertIn("networking.firewall.interfaces.tailscale0.allowedTCPPorts = [ 61208 ];", warning)
        self.assertIsNone(self.firewall(active=("firewall",))[0])  # a unit named firewall elsewhere is not NixOS's
        self.assertIsNone(self.firewall()[0])
        with patch.object(prepare_node, "is_macos", return_value=True):
            self.assertIsNone(prepare_node.firewall_warning(61208))

    def test_firewalld_reads_real_info_zone_output(self):
        # The text firewall-cmd prints for Fedora Workstation's default zone: 1025-65535/tcp covers the collector port.
        warning, calls = self.firewall(active=("firewalld",), zone=None, default="FedoraWorkstation", info=self.FEDORA_INFO)
        self.assertIsNone(warning)
        self.assertIn(["firewall-cmd", "--info-zone=FedoraWorkstation"], calls)
        with patch.object(prepare_node, "run", lambda argv, timeout=None: subprocess.CompletedProcess(argv, 0, self.FEDORA_INFO, "")):
            self.assertTrue(prepare_node.firewalld_admits(61208, "FedoraWorkstation"))
            self.assertFalse(prepare_node.firewalld_admits(1000, "FedoraWorkstation"))  # below the range, and udp alone is not enough
            self.assertIsNone(prepare_node.firewalld_admits(61208, ""))
        blocking = self.FEDORA_INFO.replace("1025-65535/udp 1025-65535/tcp", "22/tcp")
        warning = self.firewall(active=("firewalld",), zone="FedoraWorkstation", info=blocking)[0]
        self.assertIn("firewalld is running and blocks the hub", warning)  # a definite block, not "could not tell"
        self.assertIn("sudo firewall-cmd --permanent --zone=FedoraWorkstation --add-port=61208/tcp", warning)

    def test_preflight_shows_the_firewall_warning_without_failing(self):
        enrollment = {"node_id": "mac-dev", "coordinator_pubkey": PUBKEY, "tailnet": {"dns_suffix": TAILNET, "collector_port": 61300}}
        joined = {"ok": True, "dns_name": f"mac-dev.{TAILNET}", "ipv4": "192.0.2.9", "public_key": NODEKEY}
        with patch.object(prepare_node, "tailscale_self", return_value=joined), \
             patch.object(prepare_node, "ssh_host_keys", return_value=[{"type": "ED25519", "fingerprint": "SHA256:x"}]), \
             patch.object(prepare_node, "host_problems", return_value=[]), \
             patch.object(prepare_node, "firewall_warning", side_effect=lambda port: f"ufw blocks {port}") as warning:
            result = prepare_node.check(enrollment)
        warning.assert_called_once_with(61300)
        self.assertTrue(result["ok"])
        self.assertEqual(result["firewall"], "ufw blocks 61300")


if __name__ == "__main__":
    unittest.main()
