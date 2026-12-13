"""Containers stopped on purpose, all-container and Compose entries, hypervisor guests, backup freshness."""
import datetime as dt
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from support import TAILNET, node, registry

import prepare_node
import read_environments
import read_node
import read_services
from lifecycle import is_running
from node_inventory import failed_sources
from read_services import ServicesConfigError, docker_state, file_state, parse_config, timer_state
from tracker_backend import ClusterCollector, TrackerStore, build_node_config, iso, sanitize_glances

NOW = 1793245063.0


def exited(code, policy="no", retries=0, restarts=0, oom=False):
    return {"State": {"Status": "exited", "ExitCode": code, "OOMKilled": oom}, "RestartCount": restarts,
            "HostConfig": {"RestartPolicy": {"Name": policy, "MaximumRetryCount": retries}}}


class StoppedContainerTests(unittest.TestCase):
    def test_a_container_stopped_on_purpose_is_not_running_not_failed(self):
        self.assertEqual(docker_state(exited(143, "unless-stopped")), ("inactive", "stopped"))
        self.assertEqual(docker_state(exited(137, "always")), ("inactive", "stopped"))
        self.assertEqual(docker_state(exited(143, "on-failure", retries=5, restarts=1)), ("inactive", "stopped"))
        self.assertEqual(docker_state(exited(0, "always")), ("inactive", "exited 0"))

    def test_out_of_memory_crashes_and_given_up_restarts_are_failed(self):
        self.assertEqual(docker_state(exited(137, "always", oom=True)), ("failed", "out of memory (exited 137)"))
        self.assertEqual(docker_state(exited(1, "on-failure", retries=3, restarts=3)), ("failed", "gave up after 3 restarts (exited 1)"))
        self.assertEqual(docker_state(exited(137, "on-failure", retries=1, restarts=1)), ("failed", "gave up after 1 restart (exited 137)"))
        self.assertEqual(docker_state(exited(2, "always")), ("failed", "exited 2"))
        # Without a restart policy nothing says who stopped it: as before, a non-zero exit is a failure.
        self.assertEqual(docker_state(exited(137)), ("failed", "exited 137"))
        self.assertEqual(docker_state({"State": {"Status": "exited", "ExitCode": 3}}), ("failed", "exited 3"))


class DockerRunner:
    """docker ps answers per Compose filter; docker inspect answers from a table of containers."""

    def __init__(self, containers, projects=None, ps_code=0, ps_error=""):
        self.containers, self.projects, self.ps_code, self.ps_error, self.calls = containers, projects or {}, ps_code, ps_error, []

    def __call__(self, argv, **kwargs):
        self.calls.append(argv)
        assert "shell" not in kwargs
        if argv[1] == "ps":
            if self.ps_code:
                return subprocess.CompletedProcess(argv, self.ps_code, "", self.ps_error)
            label = next((a for a in argv if a.startswith("label=")), None)
            names = self.projects.get(label.split("=", 2)[2], []) if label else list(self.containers)
            return subprocess.CompletedProcess(argv, 0, "".join(n + "\n" for n in names), "")
        wanted = argv[argv.index("--") + 1:]
        found = [{"Name": "/" + n, **self.containers[n]} for n in wanted if n in self.containers]
        return subprocess.CompletedProcess(argv, 0 if len(found) == len(wanted) else 1, json.dumps(found), "")


RUNNING = {"State": {"Status": "running", "Health": {"Status": "healthy"}}}
UNHEALTHY = {"State": {"Status": "running", "Health": {"Status": "unhealthy"}}}


class AllContainersTests(unittest.TestCase):
    def collect(self, entries, runner):
        with patch.object(read_services, "find_command", side_effect=lambda name: name if name == "docker" else None):
            return read_services.collect(parse_config({"services": entries}), runner)

    def test_every_container_is_listed_once_with_its_health_new_ones_included(self):
        runner = DockerRunner({"web": RUNNING, "db": UNHEALTHY, "job": exited(143, "unless-stopped"), "added-later": RUNNING})
        rows = self.collect([{"type": "docker", "container": "web", "label": "Website"}, {"type": "docker", "container": "*"}], runner)
        self.assertEqual(rows, [("Website", "active", "healthy"), ("added-later", "active", "healthy"), ("db", "failed", "unhealthy"),
                                ("job", "inactive", "stopped")])
        self.assertIn(["docker", "ps", "--all", "--no-trunc", "--format", "{{.Names}}"], runner.calls)

    def test_a_compose_project_lists_its_containers_and_says_when_it_has_none(self):
        runner = DockerRunner({"media-sonarr-1": RUNNING, "media-radarr-1": RUNNING, "other": RUNNING},
                              projects={"media": ["media-sonarr-1", "media-radarr-1"], "gone": []})
        rows = self.collect([{"type": "docker", "compose_project": "media"}, {"type": "docker", "compose_project": "gone", "label": "Old stack"}], runner)
        self.assertEqual(rows, [("media-radarr-1", "active", "healthy"), ("media-sonarr-1", "active", "healthy"),
                                ("Old stack", "not-found", "no containers in this project")])
        self.assertIn("label=com.docker.compose.project=media", runner.calls[0])

    def test_an_unreachable_docker_is_one_unavailable_row(self):
        refused = DockerRunner({}, ps_code=1, ps_error="permission denied while trying to connect to the Docker daemon socket")
        self.assertEqual(self.collect([{"type": "docker", "container": "*"}], refused),
                         [("Docker", "unavailable", "docker refused this user (add it to the docker group)")])
        with patch.object(read_services, "find_command", return_value=None):
            rows = read_services.collect(parse_config({"services": [{"type": "docker", "container": "*", "label": "NAS apps"}]}), refused)
        self.assertEqual(rows, [("NAS apps", "unavailable", "no docker")])
        self.assertEqual(self.collect([{"type": "docker", "container": "*"}], DockerRunner({})), [])  # no containers yet

    def test_suggest_notes_old_failed_containers_and_skips_podman_docker(self):
        def runner(version, listing):
            def run(argv, **kwargs):
                return subprocess.CompletedProcess(argv, 0, version if "--version" in argv else listing if "ps" in argv else "", "")
            return run
        listing = "web|running|Up 2 hours\ntest-run|exited|Exited (1) 3 months ago\ndone|exited|Exited (0) 1 day ago\n"
        with patch.object(read_services, "find_command", side_effect=lambda name: name if name == "docker" else None), \
             patch("sys.stderr", new_callable=io.StringIO) as err:
            found = read_services.suggest(runner("Docker version 27.1.1, build 6312585", listing))["services"]
            self.assertEqual(found, [{"type": "docker", "container": "*", "label": "Docker"}])
            self.assertIn("1 stopped container(s) exited with an error and may show as failed: test-run.", err.getvalue())
            self.assertEqual(read_services.suggest(runner("podman version 5.2.2", listing))["services"], [])
            self.assertIn("docker is Podman here", err.getvalue())

    def test_group_entries_are_validated(self):
        for bad in ({"type": "docker", "compose_project": "a b"}, {"type": "docker", "compose_project": "x", "container": "web"},
                    {"type": "docker", "container": "*", "scope": "user"}, {"type": "docker", "compose_project": 3}):
            with self.subTest(bad=bad), self.assertRaises(ServicesConfigError):
                parse_config({"services": [bad]})


def show_runner(records, calls):
    def run(argv, **kwargs):
        calls.append((argv, kwargs.get("env")))
        unit = argv[-1]
        record = records.get(unit, {"Id": unit, "LoadState": "not-found"})
        return subprocess.CompletedProcess(argv, 0, "".join(f"{k}={v}\n" for k, v in record.items()), "")
    return run


def stamp(seconds_ago):
    return dt.datetime.fromtimestamp(NOW - seconds_ago, dt.timezone.utc).strftime("%a %Y-%m-%d %H:%M:%S UTC")


class BackupFreshnessTests(unittest.TestCase):
    def test_timer_states(self):
        timer = {"LoadState": "loaded", "ActiveState": "active", "Unit": "backup.service", "LastTriggerUSec": stamp(5 * 3600)}
        ok = {"ActiveState": "inactive", "Result": "success", "ExecMainStatus": "0"}
        self.assertEqual(timer_state(timer, ok, 26, NOW), ("active", "last run 5h ago"))
        self.assertEqual(timer_state(timer, ok, 4, NOW), ("failed", "stale: last run 5h ago"))
        self.assertEqual(timer_state(timer, {**ok, "Result": "exit-code", "ExecMainStatus": "3"}, 26, NOW),
                         ("failed", "last run failed (exit-code, status 3)"))
        self.assertEqual(timer_state(timer, {**ok, "ActiveState": "activating"}, 26, NOW), ("active", "running now"))
        # A run that hangs goes stale too, counted from when it started.
        hung = {"ActiveState": "activating", "SubState": "start", "ExecMainStartTimestamp": stamp(30 * 3600)}
        self.assertEqual(timer_state(timer, hung, 26, NOW), ("failed", "stale: running for 30h"))
        self.assertEqual(timer_state(timer, {**hung, "ExecMainStartTimestamp": ""}, 4, NOW), ("failed", "stale: running for 5h"))
        self.assertEqual(timer_state(timer, hung, None, NOW), ("active", "running now"))
        # A oneshot with RemainAfterExit stays active after its run: judged by when that run started.
        kept = {"ActiveState": "active", "SubState": "exited", "Result": "success", "ExecMainStartTimestamp": stamp(3 * 86400)}
        self.assertEqual(timer_state(timer, kept, 26, NOW), ("failed", "stale: last run 3d ago"))
        self.assertEqual(timer_state(timer, {**kept, "ExecMainStartTimestamp": stamp(3600)}, 26, NOW), ("active", "last run 1h ago"))
        self.assertEqual(timer_state({**timer, "ActiveState": "inactive"}, ok, 26, NOW), ("inactive", "timer stopped, last run 5h ago"))
        self.assertEqual(timer_state({**timer, "ActiveState": "inactive", "LastTriggerUSec": stamp(3 * 86400)}, ok, 26, NOW),
                         ("failed", "stale: last run 3d ago"))
        # Never run: fine while the timer is newer than max_hours, a failure after that.
        fresh = {**timer, "LastTriggerUSec": "n/a", "ActiveEnterTimestamp": stamp(3600)}
        self.assertEqual(timer_state(fresh, {}, 26, NOW), ("inactive", "waiting for its first run"))
        self.assertEqual(timer_state({**fresh, "ActiveEnterTimestamp": stamp(30 * 3600)}, {}, 26, NOW), ("failed", "never ran"))
        self.assertEqual(timer_state({**timer, "LastTriggerUSec": "@%d" % (NOW - 600)}, ok, None, NOW), ("active", "last run 10m ago"))
        self.assertEqual(timer_state({"LoadState": "not-found"}, {}, 26, NOW), ("not-found", "no such timer"))
        self.assertEqual(timer_state({}, {}, 26, NOW), ("unavailable", "systemctl unreachable"))

    def test_timers_are_read_with_systemctl_show_in_utc(self):
        calls = []
        records = {"restic.timer": {"Id": "restic.timer", "LoadState": "loaded", "ActiveState": "active", "Unit": "restic.service",
                                    "LastTriggerUSec": stamp(2 * 3600)},
                   "restic.service": {"Id": "restic.service", "ActiveState": "inactive", "Result": "success", "ExecMainStatus": "0"}}
        config = parse_config({"services": [{"type": "timer", "unit": "restic", "max_hours": 26, "label": "Backup"},
                                            {"type": "timer", "unit": "gone.timer", "scope": "user"}]})
        with patch.object(read_services, "find_command", side_effect=lambda name: name if name == "systemctl" else None):
            rows = read_services.collect(config, show_runner(records, calls), now=NOW)
        self.assertEqual(rows, [("Backup", "active", "last run 2h ago"), ("gone.timer", "not-found", "no such timer")])
        self.assertEqual(calls[0][0][:3], ["systemctl", "show", "--no-pager"])
        self.assertEqual((calls[0][1]["TZ"], calls[0][1]["LC_ALL"]), ("UTC", "C"))
        self.assertIn("--user", calls[-1][0])

    def test_file_age(self):
        with tempfile.TemporaryDirectory() as temp:
            marker = Path(temp) / "last-backup"
            marker.write_text("")
            os.utime(marker, (NOW - 3 * 3600, NOW - 3 * 3600))
            self.assertEqual(file_state(str(marker), 26, NOW), ("active", "updated 3h ago"))
            self.assertEqual(file_state(str(marker), 2, NOW), ("failed", "stale: updated 3h ago"))
            self.assertEqual(file_state(str(marker) + ".missing", 2, NOW), ("not-found", "no such file"))
            rows = read_services.collect(parse_config({"services": [{"type": "file", "path": str(marker), "max_hours": 1.5, "label": "Offsite"}]}), now=NOW)
        self.assertEqual(rows, [("Offsite", "failed", "stale: updated 3h ago")])

    def test_a_file_on_a_hung_mount_times_out(self):
        calls = []

        def hung(argv, **kwargs):  # stat() on a stale NFS or SMB mount never returns
            calls.append(kwargs.get("timeout"))
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        self.assertEqual(file_state("/mnt/backup/last-success", 26, NOW, hung), ("unavailable", "timed out"))
        self.assertEqual(calls, [read_services.COMMAND_TIMEOUT])
        rows = read_services.collect(parse_config({"services": [{"type": "file", "path": "/mnt/nas/x", "max_hours": 1}]}), hung, now=NOW)
        self.assertEqual(rows, [("/mnt/nas/x", "unavailable", "timed out")])

    def test_a_long_path_gets_a_short_default_label(self):
        path = "/mnt/" + "a" * 120 + "/last-success"
        entry = parse_config({"services": [{"type": "file", "path": path, "max_hours": 1}]})["services"][0]
        self.assertEqual((entry["name"], entry["label"]), (path, "last-success"))

    def test_backup_entries_are_validated(self):
        for bad in ({"type": "file", "path": "/srv/x"}, {"type": "file", "path": "relative", "max_hours": 1},
                    {"type": "file", "path": "/srv/../etc", "max_hours": 1}, {"type": "file", "path": "/x", "max_hours": 0},
                    {"type": "file", "path": "/x", "max_hours": True}, {"type": "timer", "unit": "x", "max_hours": "26"},
                    {"type": "file", "path": "/x", "max_hours": 1, "scope": "user"}, {"type": "file", "path": "/mnt/my backup", "max_hours": 1}):
            with self.subTest(bad=bad), self.assertRaises(ServicesConfigError):
                parse_config({"services": [bad]})
        parsed = parse_config({"services": [{"type": "timer", "unit": "backup.timer"}]})["services"][0]
        self.assertEqual((parsed["name"], parsed["max_hours"]), ("backup.timer", None))


class FakeRunner:
    def __init__(self, outputs, codes=None):
        self.outputs, self.codes, self.calls = outputs, codes or {}, []

    def __call__(self, argv, **kwargs):
        self.calls.append(argv)
        return subprocess.CompletedProcess(argv, self.codes.get(argv[0], 0), self.outputs.get(argv[0], ""), "")


DOMSTATS = """Domain: 'win11'
  state.state=5
  state.reason=0
  balloon.maximum=8388608

Domain: 'router'
  state.state=1
  state.reason=1
  balloon.current=1048576
  balloon.maximum=1048576
  balloon.rss=524288
"""


class HypervisorTests(unittest.TestCase):
    def test_proxmox_guests_on_this_node(self):
        guests = [{"id": "qemu/100", "type": "qemu", "name": "homeassistant", "node": "pve", "status": "running", "mem": 2 ** 30, "maxmem": 4 * 2 ** 30},
                  {"id": "lxc/101", "type": "lxc", "name": "media", "node": "pve", "status": "stopped", "mem": 0, "maxmem": 512 * 2 ** 20},
                  {"id": "qemu/900", "type": "qemu", "name": "tmpl", "node": "pve", "status": "stopped", "template": 1},
                  {"id": "qemu/200", "type": "qemu", "name": "elsewhere", "node": "pve2", "status": "running"}]
        config = read_environments.parse_config({"environments": {"sources": ["proxmox"]}})
        runner = FakeRunner({"pvesh": json.dumps(guests)})
        with patch.object(read_environments, "find_command", side_effect=lambda name: name), \
             patch.object(read_environments.platform, "node", return_value="pve.lan"):
            rows, failed = read_environments.gather(config, runner)
        self.assertEqual(runner.calls[0], ["pvesh", "get", "/cluster/resources", "--type", "vm", "--output-format", "json"])
        self.assertEqual((rows, failed), ([("homeassistant", "running", 2 ** 30, "4GiB", "Proxmox VM"),
                                           ("media", "stopped", None, "512MiB", "Proxmox LXC")], []))

    def test_libvirt_vms_through_the_read_only_socket(self):
        config = read_environments.parse_config({"environments": {"sources": ["libvirt"]}})
        runner = FakeRunner({"virsh": DOMSTATS})
        with patch.object(read_environments, "find_command", side_effect=lambda name: name):
            rows, _ = read_environments.gather(config, runner)
        self.assertEqual(runner.calls[0], ["virsh", "-r", "-c", "qemu:///system", "domstats", "--state", "--balloon"])
        self.assertEqual(rows, [("router", "running", 512 * 2 ** 20, "1GiB", "libvirt VM"), ("win11", "shut off", None, "8GiB", "libvirt VM")])

    def test_a_hypervisor_that_cannot_be_read_is_reported_as_failed(self):
        config = read_environments.parse_config({"environments": {"sources": ["proxmox", "libvirt"]}})
        with patch.object(read_environments, "find_command", side_effect=lambda name: name):
            rows, failed = read_environments.gather(config, FakeRunner({}, {"pvesh": 255, "virsh": 1}))
        text = read_environments.render(config, rows, failed=failed)
        self.assertEqual(failed_sources([line.split("|") for line in text.splitlines()]), ["Proxmox", "libvirt"])

    def test_docker_health_shows_in_the_environments_list_too(self):
        lines = json.dumps({"Names": "db", "State": "running", "Status": "Up 3 hours (unhealthy)"}) + "\n"
        with patch.object(read_environments, "find_command", side_effect=lambda name: name):
            rows = read_environments.docker_environments("docker", FakeRunner({"docker": lines}))
        self.assertEqual(rows, [("db", "running (unhealthy)", None, "", "Docker")])
        # Still running: the capacity line and the hub's uptime records count it.
        config = read_environments.parse_config({"environments": {"sources": ["docker"], "capacity": 2}})
        text = read_environments.render(config, rows + [("web", "running", None, "", "Docker"), ("old", "exited", None, "", "Docker")])
        self.assertIn("capacity|2|2", text.splitlines())
        self.assertTrue(is_running("environment", "running (unhealthy)"))

    def test_proxmox_says_when_no_guest_is_on_this_node(self):
        guests = [{"id": "qemu/100", "type": "qemu", "name": "ha", "node": "pve1", "status": "running"}]
        with patch.object(read_environments, "find_command", side_effect=lambda name: name), \
             patch.object(read_environments.platform, "node", return_value="proxmox-host"), \
             patch("sys.stderr", new_callable=io.StringIO) as err:
            self.assertEqual(read_environments.proxmox_environments("pvesh", FakeRunner({"pvesh": json.dumps(guests)})), [])
        self.assertIn("none on node 'proxmox-host'", err.getvalue())

    def test_suggest_finds_runtimes_it_can_read(self):
        present = {"incus", "podman", "pvesh", "virsh", "docker"}
        with patch.object(read_environments, "find_command", side_effect=lambda name: name if name in present else None), \
             patch.object(read_environments.os, "geteuid", return_value=1000), \
             patch.object(read_environments.Path, "is_dir", return_value=True):
            self.assertEqual(read_environments.suggest(), {"environments": {"sources": ["incus", "podman", "libvirt"]}})
            self.assertEqual(read_environments.suggest(sandboxed=True), {"environments": {"sources": ["incus", "libvirt"]}})
            with patch.object(read_environments.os, "geteuid", return_value=0):
                self.assertEqual(read_environments.suggest(sandboxed=True)["environments"]["sources"], ["incus", "podman", "proxmox", "libvirt"])
        with patch.object(read_environments, "find_command", return_value=None):
            self.assertEqual(read_environments.suggest(), {})

    def test_default_sources_are_unchanged(self):
        config = read_environments.parse_config({"environments": {}})
        self.assertEqual(config["sources"], ["incus", "podman", "docker"])
        self.assertEqual((config["commands"]["proxmox"], config["commands"]["libvirt"]), ("pvesh", "virsh"))


def projects_amp(text):
    return {"name": "Projects", "result": text}


class ConfigErrorTests(unittest.TestCase):
    def test_an_invalid_block_says_failed_config_instead_of_an_empty_list(self):
        with tempfile.TemporaryDirectory() as temp:
            config, out = Path(temp) / "services.json", Path(temp) / "env.txt"
            config.write_text(json.dumps({"services": [], "environments": {"sources": ["proxmx"]}}))
            with patch("sys.stderr"):
                read_environments.main(["--config", str(config), "--output", str(out)])
            self.assertEqual(out.read_text().splitlines()[1:], ["failed|config"])
            read_environments.main(["--config", str(Path(temp) / "missing.json"), "--output", str(out)])
            self.assertEqual(len(out.read_text().splitlines()), 1)  # no file: not configured, an empty list
            with patch("sys.stderr"):
                amps = {a["name"]: a["result"] for a in read_node.readers(str(config))}
            self.assertIn("failed|config", amps["Projects"])

    def test_the_hub_keeps_the_last_list_and_says_why(self):
        now = [NOW]
        good = {"cpu": {"total": 1}, "mem": {"percent": 1}, "amps": [projects_amp(f"checked_at|{iso(NOW)}\nproject|web|running||||")]}
        broken = {"cpu": {"total": 1}, "mem": {"percent": 1}, "amps": [projects_amp(f"checked_at|{iso(NOW)}\nfailed|config")]}
        self.assertEqual(sanitize_glances(broken, NOW)["environmentsError"], "config")
        self.assertIsNone(sanitize_glances(good, NOW)["environmentsError"])
        samples = [good, broken]
        nodes = build_node_config(registry(node("alpha", 1, runtime="docker")), TAILNET, 61208)
        with tempfile.TemporaryDirectory() as state:
            collector = ClusterCollector(TrackerStore(state, lambda: now[0]), lambda url: samples[0], lambda: now[0], node_config=nodes)
            collector.collect_once()
            samples.pop(0)
            collector.collect_once()
            snapshot = collector.snapshot()[0]
        self.assertEqual(snapshot["environmentsError"], "config")
        self.assertEqual([(e["name"], e["state"], e["stale"]) for e in snapshot["environments"]], [("web", "unknown", True)])


class SetupTests(unittest.TestCase):
    def test_default_services_add_an_environments_block_from_the_runtime_detection(self):
        with tempfile.TemporaryDirectory() as temp:
            reader = Path(temp) / "read_services.py"
            reader.write_text("import json\nprint(json.dumps({\"services\": [{\"type\": \"docker\", \"container\": \"*\", \"label\": \"Docker\"}]}))\n")
            (Path(temp) / "read_environments.py").write_text(
                "import json, sys\nprint(json.dumps({\"environments\": {\"sources\": [\"incus\"], \"args\": sys.argv[1:]}}))\n")
            with patch.object(prepare_node, "is_macos", return_value=False):
                linux = prepare_node.default_services(reader)
            with patch.object(prepare_node, "is_macos", return_value=True):
                mac = prepare_node.default_services(reader)
            (Path(temp) / "read_environments.py").write_text("print(\"{}\")\n")
            with patch.object(prepare_node, "is_macos", return_value=False):
                none = prepare_node.default_services(reader)
        # The current systemd unit has no sandbox (fix/w2-install), so rootless Podman is kept on Linux too.
        self.assertEqual(linux["environments"], {"sources": ["incus"], "args": ["--suggest"]})
        self.assertEqual(mac["environments"]["args"], ["--suggest"])  # launchd does not sandbox the collector
        self.assertEqual([s["type"] for s in linux["services"]], ["systemd", "docker"])
        self.assertNotIn("environments", none)
        self.assertEqual(prepare_node.default_services(), {"services": [{"type": "systemd", "unit": prepare_node.SYSTEMD_UNIT, "scope": "user",
                                                                         "label": "LabMon agent"}]} if not prepare_node.is_macos() else {"services": []})

    def test_the_real_suggest_runs_and_prints_json(self):
        result = subprocess.run([sys.executable, str(Path(read_environments.__file__)), "--suggest", "--sandboxed"],
                                stdout=subprocess.PIPE, universal_newlines=True, check=True)
        self.assertIsInstance(json.loads(result.stdout), dict)


if __name__ == "__main__":
    unittest.main()
