"""The generic, read-only service reader run by Glances on each node."""
import datetime as dt
import json
import subprocess
import unittest
from unittest.mock import patch

from support import ROOT

import read_services
from read_services import ServicesConfigError, collect, docker_state, parse_config, render, systemd_state


def config(*entries, **extra):
    return parse_config({"services": list(entries), **extra})


class FakeRunner:
    """Answers the fixed status commands; records every argv it sees."""

    def __init__(self, systemd="", docker="[]", pm2="[]"):
        self.outputs = {"systemctl": systemd, "docker": docker, "pm2": pm2}
        self.calls = []

    def __call__(self, argv, **kwargs):
        self.calls.append(argv)
        assert "shell" not in kwargs
        return subprocess.CompletedProcess(argv, 0, self.outputs[argv[0]], "")


def found(name):
    return name if name in {"systemctl", "docker", "pm2"} else None


class ConfigTests(unittest.TestCase):
    def test_example_list_in_the_repo_is_valid(self):
        parsed = read_services.load_config(ROOT / "config/services.example.json")
        self.assertEqual([s["type"] for s in parsed["services"]], ["systemd", "systemd", "docker", "pm2"])

    def test_rejects_unsafe_names_labels_and_types(self):
        for entry in ({"type": "shell", "unit": "x"}, {"type": "systemd", "unit": "--all"}, {"type": "systemd", "unit": "a b"},
                      {"type": "docker", "container": "-x"}, {"type": "pm2", "app": "a;b"}, {"type": "systemd", "unit": "x", "label": "a|b"},
                      {"type": "docker", "container": "web", "scope": "user"}):
            with self.subTest(entry=entry), self.assertRaises(ServicesConfigError):
                config(entry)


class CollectTests(unittest.TestCase):
    def test_systemd_docker_and_pm2_states_use_systemd_words(self):
        systemd = "Id=ssh.service\nLoadState=loaded\nActiveState=active\nSubState=running\n\nId=gone.service\nLoadState=not-found\nActiveState=inactive\nSubState=dead\n"
        docker = json.dumps([
            {"Name": "/web", "State": {"Status": "running", "Health": {"Status": "healthy"}}},
            {"Name": "/job", "State": {"Status": "exited", "ExitCode": 0}},
            {"Name": "/bad", "State": {"Status": "running", "Health": {"Status": "unhealthy"}}},
        ])
        pm2 = json.dumps([{"name": "api", "pm2_env": {"status": "online"}}, {"name": "worker", "pm2_env": {"status": "errored"}}])
        runner = FakeRunner(systemd, docker, pm2)
        parsed = config(
            {"type": "systemd", "unit": "ssh.service", "label": "SSH"}, {"type": "systemd", "unit": "gone.service"},
            {"type": "docker", "container": "web"}, {"type": "docker", "container": "job"}, {"type": "docker", "container": "bad"},
            {"type": "docker", "container": "absent"},
            {"type": "pm2", "app": "api"}, {"type": "pm2", "app": "worker"}, {"type": "pm2", "app": "missing"},
        )
        with patch.object(read_services, "find_command", side_effect=found):
            rows = collect(parsed, runner)
        self.assertEqual(rows, [
            ("SSH", "active", "running"), ("gone.service", "not-found", "dead"),
            ("web", "active", "healthy"), ("job", "inactive", "exited 0"), ("bad", "failed", "unhealthy"),
            ("absent", "not-found", "no container"),
            ("api", "active", "online"), ("worker", "failed", "errored"), ("missing", "not-found", "no app"),
        ])
        # Names are passed as plain arguments after "--", never through a shell.
        self.assertIn("--", runner.calls[0])
        self.assertEqual(runner.calls[-1], ["pm2", "jlist"])

    def test_user_units_query_the_user_manager(self):
        runner = FakeRunner("Id=agent.service\nLoadState=loaded\nActiveState=active\nSubState=running\n")
        with patch.object(read_services, "find_command", side_effect=found):
            rows = collect(config({"type": "systemd", "unit": "agent.service", "scope": "user"}), runner)
        self.assertEqual(rows, [("agent.service", "active", "running")])
        self.assertIn("--user", runner.calls[0])

    def test_missing_tools_report_unavailable(self):
        with patch.object(read_services, "find_command", return_value=None):
            rows = collect(config({"type": "systemd", "unit": "a.service"}, {"type": "docker", "container": "b"}, {"type": "pm2", "app": "c"}), FakeRunner())
        self.assertEqual([state for _, state, _ in rows], ["unavailable"] * 3)

    def test_docker_state_mapping(self):
        self.assertEqual(docker_state({"State": {"Status": "exited", "ExitCode": 3}}), ("failed", "exited 3"))
        self.assertEqual(docker_state({"State": {"Status": "restarting"}}), ("failed", "restarting"))
        self.assertEqual(docker_state({"State": {"Status": "restarting"}, "RestartCount": 17}), ("failed", "restarting (crash loop, 17 restarts)"))
        self.assertEqual(docker_state({"State": {"Status": "restarting"}, "RestartCount": 1}), ("failed", "restarting (crash loop, 1 restart)"))
        self.assertEqual(docker_state({"State": {"Status": "paused"}}), ("inactive", "paused"))

    def test_a_crash_looping_unit_is_failed_not_running(self):
        systemd = ("Id=web.service\nLoadState=loaded\nActiveState=activating\nSubState=auto-restart\nNRestarts=17\n\n"
                   "Id=db.service\nLoadState=loaded\nActiveState=activating\nSubState=start\nNRestarts=0\n")
        runner = FakeRunner(systemd)
        with patch.object(read_services, "find_command", side_effect=found):
            rows = collect(config({"type": "systemd", "unit": "web.service"}, {"type": "systemd", "unit": "db.service"}), runner)
        # Starting normally stays "activating"; waiting to restart after a crash is a failure.
        self.assertEqual(rows, [("web.service", "failed", "auto-restart (crash loop, 17 restarts)"), ("db.service", "activating", "start")])
        self.assertIn("--property=Id,LoadState,ActiveState,SubState,NRestarts", runner.calls[0])

    def test_systemd_state_mapping(self):
        self.assertEqual(systemd_state({"LoadState": "loaded", "ActiveState": "active", "SubState": "running", "NRestarts": "3"}),
                         ("active", "running"))
        # systemd 254+ names the step before the restart; before 235 there is no NRestarts.
        self.assertEqual(systemd_state({"LoadState": "loaded", "ActiveState": "activating", "SubState": "auto-restart-queued", "NRestarts": "1"}),
                         ("failed", "auto-restart-queued (crash loop, 1 restart)"))
        self.assertEqual(systemd_state({"LoadState": "loaded", "ActiveState": "activating", "SubState": "auto-restart"}),
                         ("failed", "auto-restart (crash loop)"))
        self.assertEqual(systemd_state({"LoadState": "not-found", "ActiveState": "inactive", "SubState": "dead"}), ("not-found", "dead"))
        self.assertEqual(systemd_state({}), ("unavailable", "unknown"))

    def test_render_matches_the_hub_format(self):
        stamp = dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc)
        text = render([("Web|site", "active", "running\nx")], stamp)
        self.assertEqual(text, "checked_at|2026-01-01T00:00:00+00:00\nWeb/site|active|running x\n")


if __name__ == "__main__":
    unittest.main()
