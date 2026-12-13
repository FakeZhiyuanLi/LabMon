"""labmon setup: the compatibility check agents run first, and the SSH probe."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import support  # noqa: F401  (import paths)

import labmon
import labmon_setup

STATUS = {
    "BackendState": "Running", "MagicDNSSuffix": "example-tailnet.ts.net",
    "Self": {"HostName": "hub", "DNSName": "hub.example-tailnet.ts.net.", "OS": "linux", "TailscaleIPs": ["192.0.2.1"], "Online": True},
    "Peer": {
        "a": {"HostName": "nas", "DNSName": "nas.example-tailnet.ts.net.", "OS": "linux", "Online": True, "TailscaleIPs": ["192.0.2.2"]},
        "b": {"HostName": "studio", "DNSName": "studio.example-tailnet.ts.net.", "OS": "macOS", "Online": False},
        "c": {"HostName": "phone", "DNSName": "phone.example-tailnet.ts.net.", "OS": "iOS", "Online": True},
        "d": {"HostName": "desktop", "DNSName": "desktop.example-tailnet.ts.net.", "OS": "windows", "Online": True},
        "e": {"HostName": "jetkvm-1", "DNSName": "jetkvm-1.example-tailnet.ts.net.", "OS": "linux", "Online": True},
    },
}


class DeviceTests(unittest.TestCase):
    def test_devices_are_classified_with_reasons(self):
        with patch.object(labmon_setup, "registered_nodes", return_value={"nas"}):
            result = labmon_setup.check(status=STATUS, run_checks=False)
        by_name = {d["name"]: d for d in result["devices"]}
        self.assertEqual(result["devices"][0]["name"], "hub")  # this machine first
        self.assertTrue(by_name["studio"]["supported"])
        self.assertIn("offline", by_name["studio"]["note"])
        self.assertFalse(by_name["phone"]["supported"])
        self.assertIn("Windows", by_name["desktop"]["note"])
        self.assertTrue(by_name["jetkvm-1"]["appliance"])
        self.assertTrue(by_name["nas"]["monitored"])
        question = next(q for q in result["questions"] if q["id"] == "nodes")
        self.assertEqual(sorted(question["options"]), ["hub", "jetkvm-1", "studio"])  # not the monitored nas, not phone or desktop

    def test_verdicts(self):
        report = labmon_setup.Report()
        report.add("a", "ok", "fine")
        self.assertEqual(report.verdict(), "compatible")
        report.add("b", "warn", "hmm")
        self.assertEqual(report.verdict(), "compatible_with_warnings")
        report.add("c", "blocker", "no")
        self.assertEqual(report.verdict(), "incompatible")


class HubCheckTests(unittest.TestCase):
    def test_unsupported_system_blocks_and_missing_tailscale_warns(self):
        report = labmon_setup.Report()
        with patch.object(labmon_setup.platform, "system", return_value="Windows"):
            labmon_setup.check_system(report)
        with patch.object(labmon_setup, "tailscale_binary", return_value=None):
            self.assertIsNone(labmon_setup.check_tailscale(report))
        levels = {c["id"]: c["level"] for c in report.checks}
        self.assertEqual((levels["system"], levels["tailscale"]), ("blocker", "warn"))
        # Tailscale is recommended first, and the way to run without it is named.
        fix = next(c["fix"] for c in report.checks if c["id"] == "tailscale")
        self.assertLess(fix.index("install Tailscale"), fix.index("--no-tailscale"))
        self.assertTrue(all(c.get("fix") for c in report.checks if c["level"] != "ok"))

    def test_logged_out_tailscale_and_tagged_hubs(self):
        def fake(document):
            return lambda argv, timeout=10: subprocess.CompletedProcess(argv, 0, json.dumps(document), "")
        report = labmon_setup.Report()
        with patch.object(labmon_setup, "tailscale_binary", return_value="/usr/bin/tailscale"), \
             patch.object(labmon_setup, "run", fake({"BackendState": "NeedsLogin"})):
            labmon_setup.check_tailscale(report)
        self.assertEqual(report.verdict(), "incompatible")
        report = labmon_setup.Report()
        tagged = {**STATUS, "Self": {**STATUS["Self"], "Tags": ["tag:server"]}}
        with patch.object(labmon_setup, "tailscale_binary", return_value="/usr/bin/tailscale"), patch.object(labmon_setup, "run", fake(tagged)):
            labmon_setup.check_tailscale(report)
        self.assertEqual(report.verdict(), "compatible_with_warnings")
        self.assertEqual(report.questions[0]["id"], "owner-login")

    def test_magicdns_off_is_read_from_the_current_tailnet(self):
        def magicdns(document):
            report = labmon_setup.Report()
            with patch.object(labmon_setup, "tailscale_binary", return_value="/usr/bin/tailscale"), \
                 patch.object(labmon_setup, "run", lambda argv, timeout=10: subprocess.CompletedProcess(argv, 0, json.dumps(document), "")):
                labmon_setup.check_tailscale(report)
            return next((c for c in report.checks if c["id"] == "magicdns"), None)
        # Tailscale fills in the suffix and the DNS name even with MagicDNS off; the CurrentTailnet flag is what counts.
        off = magicdns({**STATUS, "CurrentTailnet": {"Name": "example.com", "MagicDNSSuffix": "example-tailnet.ts.net",
                                                    "MagicDNSEnabled": False}})
        self.assertEqual(off["level"], "warn")
        self.assertIn("will not resolve", off["message"])
        self.assertIn("admin console", off["fix"])
        self.assertIsNone(magicdns({**STATUS, "CurrentTailnet": {"MagicDNSEnabled": True}}))
        # Older Tailscale without the field: fall back to the names.
        self.assertIsNone(magicdns(STATUS))
        self.assertEqual(magicdns({**STATUS, "MagicDNSSuffix": ""})["level"], "warn")
        self.assertEqual(magicdns({**STATUS, "CurrentTailnet": None, "Self": {**STATUS["Self"], "DNSName": ""}})["level"], "warn")

    def test_an_installed_access_policy_that_cannot_match_is_reported(self):
        with tempfile.TemporaryDirectory() as home:
            config = Path(home) / ".config/labmon/config.json"
            config.parent.mkdir(parents=True)
            config.write_text(json.dumps({"hub_node": "hub", "node_user": "labmon", "bind": "192.168.1.10",
                                          "access": {"users": {"local": "write"}}}))
            report = labmon_setup.Report()
            with patch.dict(os.environ, {"HOME": home}), patch.object(labmon_setup, "check_ssh_key"):
                labmon_setup.check_port_and_install(report, None)
        access = [c for c in report.checks if c["id"] == "access"]
        self.assertEqual([c["level"] for c in access], ["warn"])
        self.assertIn("nobody can open the dashboard", access[0]["message"])
        self.assertIn("Without Tailscale", access[0]["fix"])

    def test_the_cli_runs_before_labmon_is_configured(self):
        out = io.StringIO()
        with patch.object(labmon_setup, "check", return_value={"verdict": "incompatible", "checks": [], "devices": [], "questions": [], "next": "Stop."}), \
             contextlib.redirect_stdout(out):
            code = labmon.main(["setup", "check", "--json"])
        self.assertEqual((code, json.loads(out.getvalue())["verdict"]), (2, "incompatible"))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(labmon.main(["--version"]), 0)
        self.assertRegex(out.getvalue(), r"^labmon \d+\.\d+\.\d+")


class SshCheckTests(unittest.TestCase):
    def runner(self, code, stdout="", stderr=""):
        return lambda argv, **kw: subprocess.CompletedProcess(argv, code, stdout, stderr)

    def test_a_compatible_machine(self):
        info = {"system": "Linux", "release": "6.1", "machine": "aarch64", "python": "3.11.2", "proc": True, "busybox": False,
                "init": "openrc", "containers": ["docker"], "free": 10 ** 10}
        result = labmon_setup.ssh_check("pi@pi.lan", runner=self.runner(0, json.dumps(info) + "\n"))
        self.assertEqual(result["verdict"], "compatible")
        self.assertIn("ssh-add <id> --target pi@pi.lan", result["next"])

    def test_next_is_the_check_first_then_yes(self):
        # SETUP.md: ssh-add --check, show the owner the summary, then the same command with --yes.
        info = {"system": "Linux", "release": "6.1", "machine": "aarch64", "python": "3.11.2", "proc": True, "busybox": False,
                "init": "systemd", "containers": [], "free": 10 ** 10}
        seen = []

        def runner(argv, **kw):
            seen.append(argv)
            return subprocess.CompletedProcess(argv, 0, json.dumps(info), "")
        result = labmon_setup.ssh_check("pi@pi.lan", runner=runner)
        self.assertIn('ssh-add <id> --target pi@pi.lan --role "..." --check', result["next"])
        self.assertIn("summary", result["next"])
        self.assertIn("--yes instead of --check", result["next"])
        self.assertNotIn("--port", result["next"])
        self.assertIn("UpdateHostKeys=no", seen[0])  # the check leaves known_hosts alone
        result = labmon_setup.ssh_check("pi@pi.lan", port=2222, runner=runner)
        self.assertIn('--role "..." --port 2222 --check', result["next"])

    def test_an_appliance_gets_an_agent_dir_that_survives_a_reboot(self):
        info = {"system": "Linux", "release": "6.1", "machine": "x86_64", "python": "3.12.1", "proc": True, "busybox": False,
                "init": "unknown", "containers": ["docker"], "free": 10 ** 10, "appliance": "Unraid"}
        result = labmon_setup.ssh_check("root@tower.lan", runner=self.runner(0, json.dumps(info)))
        self.assertEqual(result["verdict"], "compatible")
        self.assertIn('--role "..." --agent-dir /boot/config/labmon --check', result["next"])
        self.assertIn("appliance", [c["id"] for c in result["checks"]])
        info["appliance"] = None
        self.assertNotIn("--agent-dir", labmon_setup.ssh_check("root@tower.lan", runner=self.runner(0, json.dumps(info)))["next"])

    def test_problems_are_explained(self):
        cases = [(255, "Host key verification failed.", "host-key"), (255, "Permission denied (publickey).", "ssh"),
                 (127, "bash: python3: command not found", "python"), (255, "ssh: connect to host x port 22: No route to host", "ssh")]
        for code, stderr, ident in cases:
            with self.subTest(ident=ident):
                result = labmon_setup.ssh_check("u@host", runner=self.runner(code, "", stderr))
                self.assertEqual((result["verdict"], result["checks"][0]["id"]), ("incompatible", ident))
        self.assertEqual(labmon_setup.ssh_check("host-alias")["verdict"], "incompatible")  # needs user@host
        old = {"system": "Linux", "release": "3.10", "machine": "x86_64", "python": "3.6.8", "proc": True, "busybox": True, "init": "sysv"}
        self.assertEqual(labmon_setup.ssh_check("u@old", runner=self.runner(0, json.dumps(old)))["verdict"], "incompatible")
        bsd = {"system": "FreeBSD", "python": "3.11.0", "proc": False}
        self.assertEqual(labmon_setup.ssh_check("u@bsd", runner=self.runner(0, json.dumps(bsd)))["verdict"], "incompatible")


    def test_old_python3_with_a_newer_python3_x_is_compatible(self):
        # Rocky and RHEL 8: python3 is 3.6, and `dnf install python3.12` adds python3.12 next to it. ssh-add uses that one.
        old = {"system": "Linux", "release": "4.18", "machine": "x86_64", "python": "3.6.8", "proc": True, "busybox": False,
               "init": "systemd", "containers": [], "free": 10 ** 10,
               "newerPython": {"name": "python3.12", "path": "/usr/bin/python3.12", "version": "3.12.1"}}
        result = labmon_setup.ssh_check("u@rocky", runner=self.runner(0, json.dumps(old)))
        self.assertEqual(result["verdict"], "compatible")
        check = next(c for c in result["checks"] if c["id"] == "python")
        self.assertEqual(check["level"], "info")
        self.assertIn("ssh-add will use it", check["message"])
        self.assertIn("python3.12", check["message"])
        self.assertIn("ssh-add", result["next"])
        old["newerPython"] = None
        result = labmon_setup.ssh_check("u@rocky", runner=self.runner(0, json.dumps(old)))
        self.assertEqual(result["verdict"], "incompatible")
        check = next(c for c in result["checks"] if c["id"] == "python")
        self.assertIn("python3.12", check["fix"])  # how to get one, not "install python3", which stays 3.6
        old["newerPython"] = {"name": "python3.9", "version": "3.8.0"}  # a misnamed older one does not count
        self.assertEqual(labmon_setup.ssh_check("u@rocky", runner=self.runner(0, json.dumps(old)))["verdict"], "incompatible")

    def test_probe_finds_a_newer_python3_x_like_ssh_add_does(self):
        with tempfile.TemporaryDirectory() as folder:
            stub = Path(folder) / "python3.14"
            stub.write_text("#!/bin/sh\necho 3.14.0\n")
            stub.chmod(0o755)
            probe = labmon_setup.PROBE.replace("if sys.version_info[:2] < MINIMUM:", "if True:")  # act as an old python3
            self.assertNotEqual(probe, labmon_setup.PROBE)
            env = dict(os.environ, PATH=folder)
            out = subprocess.run([sys.executable, "-"], input=probe, capture_output=True, text=True, env=env, check=True).stdout
            self.assertEqual(json.loads(out)["newerPython"], {"name": "python3.14", "path": str(stub), "version": "3.14.0"})
            out = subprocess.run([sys.executable, "-"], input=labmon_setup.PROBE, capture_output=True, text=True, env=env,
                                 check=True).stdout
            self.assertIsNone(json.loads(out)["newerPython"])  # this python3 is new enough: no search


if __name__ == "__main__":
    unittest.main()


class FoundInATrialSetupTests(unittest.TestCase):
    """Problems a fresh setup in a clean Debian container ran into."""

    def test_the_hub_can_enroll_itself(self):
        from node_registry import peer_map
        status = {"BackendState": "Running", "Self": {"DNSName": "hub.example-tailnet.ts.net.", "HostName": "hub", "PublicKey": "nodekey:" + "a" * 64,
                                                      "TailscaleIPs": ["fd7a::1", "192.0.2.1"]}, "Peer": {}}
        found = peer_map(status)["hub.example-tailnet.ts.net"]
        self.assertEqual((found["online"], found["tailscale_ip"], found["public_key"]), (True, "192.0.2.1", "nodekey:" + "a" * 64))
        self.assertFalse(peer_map({**status, "BackendState": "Stopped"})["hub.example-tailnet.ts.net"]["online"])

    def test_enrollment_uses_the_hubs_own_key_never_the_owners(self):
        import tempfile
        import types
        from pathlib import Path
        import node_enroll
        with tempfile.TemporaryDirectory() as temp:
            config = types.SimpleNamespace(ssh_key=Path(temp) / "ssh" / "labmon_ed25519", hub_node="hub")
            first = node_enroll.enrollment_pubkey(config)
            self.assertTrue(first.startswith("ssh-ed25519 ") and first.endswith("labmon-enroll@hub"))
            self.assertEqual(node_enroll.enrollment_pubkey(config), first)  # created once, then reused
            key = node_enroll.enrollment_key(config)
            self.assertEqual(oct(key.stat().st_mode & 0o777), "0o600")
            calls = []
            fake = lambda argv, **kw: calls.append(argv) or subprocess.CompletedProcess(argv, 0, b"{}", b"")
            with patch.object(node_enroll, "run", fake):
                node_enroll.pull_manifest("alex@nas", key)
            self.assertIn("IdentitiesOnly=yes", calls[0])
            self.assertEqual(calls[0][calls[0].index("-i") + 1], str(key))

    def test_a_missing_ssh_key_is_reported_before_install(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as home:
            listing = f"identityfile {home}/id_rsa\nidentityfile {home}/id_ed25519\n"
            fake = lambda argv, **kw: subprocess.CompletedProcess(argv, 0, listing, "")
            report = labmon_setup.Report()
            with patch.object(labmon_setup.shutil, "which", return_value="/usr/bin/ssh"):
                labmon_setup.check_ssh_key(report, runner=fake)
                self.assertEqual(report.checks[-1]["level"], "warn")
                (Path(home) / "id_ed25519.pub").write_text("ssh-ed25519 AAAA x\n")
                labmon_setup.check_ssh_key(report, runner=fake)
            self.assertEqual(report.checks[-1]["level"], "ok")

    def test_a_restricted_key_gets_a_useful_message(self):
        manifest = '{\n  "schema": 1,\n  "node_id": "hub"\n}\n'
        result = labmon_setup.ssh_check("alex@hub", runner=lambda argv, **kw: subprocess.CompletedProcess(argv, 0, manifest, ""))
        self.assertIn("fixed command", result["checks"][0]["fix"])

    def test_container_gettys_are_not_suggested(self):
        import read_services
        self.assertTrue(read_services.BASE_UNITS.match("console-getty.service"))
        self.assertTrue(read_services.BASE_UNITS.match("container-getty@1.service"))
