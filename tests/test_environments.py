"""Environments (containers and VMs): node reader, hub parsing and freshness."""
import datetime as dt
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from support import TAILNET, node, registry

import read_environments
import read_services
from node_inventory import parse_environments, with_kind
from tracker_backend import ClusterCollector, TrackerStore, amp_entries, build_node_config, iso, sanitize_glances

NOW = 1793245063.0


def projects_amp(lines, now=NOW):
    return {"name": "Projects", "result": "\n".join([f"checked_at|{iso(now)}", *lines])}


class ParseTests(unittest.TestCase):
    def test_both_line_forms_capacity_and_safe_links(self):
        raw = {"amps": [projects_amp([
            "capacity|1|2",
            "project|proj-web|Running|1048576|4GiB|http://node:6080/vnc.html|https://example.org/repo",
            "project|proj-db|Stopped||2GiB|||Docker",
            "project|proj-bad|Running|||https://user:pw@example.org/?token=x||",
            "project|too|few|fields",
        ])]}
        rows, checked, stale = amp_entries(raw, "Projects", NOW)
        envs, capacity = parse_environments(rows, checked, stale)
        self.assertEqual(capacity["running"], 1)
        self.assertEqual([e["name"] for e in envs], ["proj-web", "proj-db", "proj-bad"])
        self.assertEqual((envs[0]["memoryBytes"], envs[0]["url"], envs[0]["kind"]), (1048576, "http://node:6080/vnc.html", None))
        self.assertEqual(envs[1]["kind"], "Docker")
        self.assertEqual(envs[2]["url"], "")  # credentials and queries are dropped
        self.assertEqual([e["kind"] for e in with_kind(envs, "incus")], ["Incus", "Docker", "Incus"])
        self.assertEqual(with_kind(envs, "host")[0]["kind"], "Container")

    def test_stale_samples_keep_names_only(self):
        raw = {"amps": [projects_amp(["project|proj-web|Running|1024|1GiB|||"], now=NOW - 200)]}
        envs = sanitize_glances({**raw, "cpu": {}, "mem": {}}, NOW)["environments"]
        self.assertEqual((envs[0]["state"], envs[0]["memoryBytes"], envs[0]["stale"]), ("unknown", None, True))


class CollectorTests(unittest.TestCase):
    def test_environments_flow_to_the_snapshot_with_the_node_kind_and_age_out(self):
        now = [NOW]
        nodes = build_node_config(registry(node("alpha", 1, runtime="podman")), TAILNET, 61208)
        sample = {"cpu": {"total": 1}, "mem": {"percent": 1}, "amps": [projects_amp(["project|proj-api|running||||"], now=NOW)]}
        with tempfile.TemporaryDirectory() as state:
            collector = ClusterCollector(TrackerStore(state, lambda: now[0]), lambda url: sample, lambda: now[0], node_config=nodes)
            collector.collect_once()
            env = collector.snapshot()[0]["environments"][0]
            self.assertEqual((env["name"], env["state"], env["kind"]), ("proj-api", "running", "Podman"))
            now[0] += 120
            aged = collector.snapshot()[0]
            self.assertTrue(aged["environmentsStale"])
            self.assertEqual(aged["environments"][0]["state"], "unknown")


class FakeRunner:
    def __init__(self, outputs):
        self.outputs, self.calls = outputs, []

    def __call__(self, argv, **kwargs):
        self.calls.append(argv)
        assert "shell" not in kwargs
        return subprocess.CompletedProcess(argv, 0, self.outputs[argv[0]], "")


class ReaderTests(unittest.TestCase):
    def config(self, **block):
        return read_environments.parse_config({"services": [], "environments": block})

    def test_reports_incus_podman_and_docker_in_the_hub_format(self):
        runner = FakeRunner({
            "incus": json.dumps([
                {"name": "proj-web", "status": "Running", "type": "container", "state": {"memory": {"usage": 2048}}, "config": {"limits.memory": "4GiB"}},
                {"name": "proj-vm", "status": "Stopped", "type": "virtual-machine", "state": None, "config": {}},
                {"name": "other", "status": "Running", "type": "container", "state": {}, "config": {}},
            ]),
            "podman": json.dumps([{"Names": ["proj-diayn"], "State": "running"}]),
            "docker": json.dumps({"Names": "proj-site", "State": "exited"}) + "\n",
        })
        config = self.config(prefix="proj-", capacity=2, links={"proj-web": "http://node:6080/vnc.html"})
        with patch.object(read_environments, "find_command", side_effect=lambda name: name):
            rows = read_environments.collect(config, runner)
        text = read_environments.render(config, rows, dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc))
        self.assertIn("capacity|2|2", text)
        self.assertNotIn("|other|", text)
        self.assertEqual(runner.calls[0], ["incus", "list", "--format", "json"])
        parsed, capacity = parse_environments([line.split("|") for line in text.splitlines()], "2026-01-01T00:00:00+00:00", False)
        by_name = {e["name"]: e for e in parsed}
        self.assertEqual(sorted(by_name), ["proj-diayn", "proj-site", "proj-vm", "proj-web"])
        self.assertEqual((by_name["proj-web"]["memoryBytes"], by_name["proj-web"]["memoryLimit"], by_name["proj-web"]["url"]),
                         (2048, "4GiB", "http://node:6080/vnc.html"))
        self.assertEqual((by_name["proj-vm"]["kind"], by_name["proj-diayn"]["kind"], by_name["proj-site"]["state"]), ("Incus VM", "Podman", "exited"))

    def test_missing_tools_and_bad_config(self):
        with patch.object(read_environments, "find_command", return_value=None):
            self.assertEqual(read_environments.collect(self.config(), FakeRunner({})), [])
        self.assertIsNone(read_environments.parse_config({"services": []}))
        for bad in ({"sources": ["lxc"]}, {"prefix": "a b"}, {"links": {"x": "javascript:alert(1)"}}, {"capacity": 0}, {"surprise": 1}):
            with self.subTest(bad=bad), self.assertRaises(read_environments.EnvironmentsConfigError):
                read_environments.parse_config({"environments": bad})


class OutputFileTests(unittest.TestCase):
    def test_output_file_is_written_atomically_and_readable(self):
        with tempfile.TemporaryDirectory() as temp:
            config, out = Path(temp) / "services.json", Path(temp) / "cache" / "environments.txt"
            config.write_text(json.dumps({"services": [], "environments": {"sources": ["podman"], "prefix": "proj-"}}))
            runner = FakeRunner({"podman": json.dumps([{"Names": ["proj-a"], "State": "running"}])})
            with patch.object(read_environments, "find_command", side_effect=lambda name: name), \
                 patch.object(read_environments.subprocess, "run", runner):
                self.assertEqual(read_environments.main(["--config", str(config), "--output", str(out)]), 0)
            lines = out.read_text().splitlines()
            self.assertTrue(lines[0].startswith("checked_at|"))
            self.assertEqual(lines[1].split("|"), ["project", "proj-a", "running", "", "", "", "", "Podman"])
            self.assertEqual(out.stat().st_mode & 0o777, 0o644)
            self.assertEqual(sorted(p.name for p in out.parent.iterdir()), ["environments.txt"])


class CompatibilityTests(unittest.TestCase):
    def test_legacy_lines_and_stripped_names(self):
        config = read_environments.parse_config({"environments": {"sources": ["podman"], "prefix": "proj-",
                                                                  "strip_prefix": True, "legacy_lines": True}})
        rows = [("proj-diayn", "running", None, "", "Podman"), ("proj-faas-mvp", "exited", None, "", "Podman")]
        lines = read_environments.render(config, rows).splitlines()[1:]
        self.assertEqual(lines, ["project|diayn|running||||", "project|faas-mvp|exited||||"])
        self.assertTrue(all(len(line.split("|")) == 7 for line in lines))  # what older parsers accept
        parsed, _ = parse_environments([line.split("|") for line in lines], None, False)
        self.assertEqual([e["kind"] for e in with_kind(parsed, "podman")], ["Podman", "Podman"])
        with self.assertRaises(read_environments.EnvironmentsConfigError):
            read_environments.parse_config({"environments": {"legacy_lines": "yes"}})


class CommandCheckTests(unittest.TestCase):
    def test_command_entries_report_installed_or_not(self):
        config = read_services.parse_config({"services": [
            {"type": "command", "command": "claude", "label": "Claude Code"},
            {"type": "command", "command": "/opt/tools/bin/codex", "label": "Codex"},
        ]})
        with patch.object(read_services, "find_command", side_effect=lambda name: name if name == "claude" else None):
            rows = read_services.collect(config, FakeRunner({}))
        self.assertEqual(rows, [("Claude Code", "installed", "readiness"), ("Codex", "unavailable", "readiness")])
        for bad in ("../../bin/sh", "/opt/../bin/sh", "-rf", "a;b"):
            with self.subTest(bad=bad), self.assertRaises(read_services.ServicesConfigError):
                read_services.parse_config({"services": [{"type": "command", "command": bad}]})


if __name__ == "__main__":
    unittest.main()
