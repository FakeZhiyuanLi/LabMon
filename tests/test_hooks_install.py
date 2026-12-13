"""labmon hooks install: LabMon's agent hooks merged into Claude Code and Codex settings."""
import contextlib
import io
import json
import os
from pathlib import Path, PureWindowsPath
import tempfile
import unittest
from unittest import mock

import support  # noqa: F401 (puts scripts/ on the path)
import labmon
import labmon_hooks

URL = f"http://hub.{support.TAILNET}:8187/mcp"


class HooksInstallTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        env = mock.patch.dict(os.environ, {"HOME": str(self.home), "CLAUDE_CONFIG_DIR": str(self.home / ".claude"),
                                           "CODEX_HOME": str(self.home / ".codex")})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("LABMON_MCP_URL", None)
        self.claude = self.home / ".claude" / "settings.json"
        self.codex = self.home / ".codex" / "hooks.json"
        self.scripts = self.home / ".local" / "share" / "labmon-agent"

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = labmon.main(["hooks", "install", *argv])
        return code, out.getvalue(), err.getvalue()

    def commands(self, path, event):
        return [h["command"] for g in json.loads(path.read_text())["hooks"][event] for h in g["hooks"]]

    def test_a_fresh_install_adds_every_hook_and_a_second_run_changes_nothing(self):
        code, out, _ = self.run_cli("--claude", "--url", f"http://hub.{support.TAILNET}:8187")
        self.assertEqual(code, 0)
        settings = json.loads(self.claude.read_text())["hooks"]
        self.assertEqual(sorted(settings), ["Notification", "PostToolUse", "PreToolUse", "SessionEnd", "SessionStart", "Stop", "UserPromptSubmit"])
        state = f"python3 {self.scripts / 'labmon_agent_state.py'} --tool claude --url {URL}"
        self.assertEqual(settings["UserPromptSubmit"], [{"hooks": [{"type": "command", "command": state, "timeout": 10}]}])
        self.assertEqual(settings["PreToolUse"][0]["matcher"], "AskUserQuestion")
        self.assertEqual(settings["SessionStart"][0]["matcher"], "^(startup|resume|clear|compact)$")
        self.assertIn("labmon_context.py --url " + URL, settings["SessionStart"][0]["hooks"][0]["command"])
        self.assertEqual((self.scripts / "labmon_agent_state.py").read_bytes(), (labmon_hooks.HOOKS_DIR / "labmon_agent_state.py").read_bytes())
        self.assertIn("start a new session", out)
        before = self.claude.read_text()
        code, out, _ = self.run_cli("--claude", "--url", URL)
        self.assertEqual((code, self.claude.read_text()), (0, before))
        self.assertIn("nothing to change", out)
        self.assertEqual(list(self.claude.parent.glob("*labmon-backup*")), [], "nothing changed, so nothing was backed up")

    def test_a_token_set_before_the_command_is_kept_and_given_to_new_entries(self):
        # Integration seam: the access group's LABMON_TOKEN, in the form its docs show, with labmon hooks install.
        token = "LABMON_TOKEN=$(cat ~/.config/labmon/token)"
        old = f"{token} /usr/bin/python3 /old/labmon_agent_state.py --tool codex --url {URL}"
        self.codex.parent.mkdir()
        self.codex.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": old}]}]}}))
        self.assertEqual(self.run_cli("--codex", "--url", URL, "--no-context")[0], 0)
        state = f"{self.scripts / 'labmon_agent_state.py'} --tool codex --url {URL}"
        self.assertEqual(self.commands(self.codex, "Stop"), [f"{token} /usr/bin/python3 {state}"])
        self.assertEqual(self.commands(self.codex, "PostToolUse"), [f"{token} /usr/bin/python3 {state}"], "a new entry sends the token too")
        self.assertEqual(self.run_cli("--codex", "--url", URL, "--no-context", "--python", "python3.12")[0], 0)
        self.assertEqual(self.commands(self.codex, "Stop"), [f"{token} python3.12 {state}"])
        self.assertEqual(self.commands(self.codex, "PostToolUse"), [f"{token} python3.12 {state}"])

    def test_a_token_for_another_hub_is_dropped_and_never_sent_to_the_new_one(self):
        old = "LABMON_TOKEN=lmt_SECRETvalue123 A=1 /usr/bin/python3 /old/labmon_agent_state.py --tool codex --url http://hubA:8187/mcp"
        self.codex.parent.mkdir()
        self.codex.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": old}]}]}}))
        code, out, _ = self.run_cli("--codex", "--url", "http://hubB.example.com:8187/mcp", "--no-context", "--dry-run")
        self.assertEqual(code, 0)
        self.assertNotIn("lmt_SECRETvalue123", out)  # a dry run never prints a literal token
        self.assertIn("removed LABMON_TOKEN", out)
        self.assertEqual(self.run_cli("--codex", "--url", "http://hubB.example.com:8187/mcp", "--no-context")[0], 0)
        for event in ("Stop", "PostToolUse"):
            for line in self.commands(self.codex, event):
                self.assertNotIn("LABMON_TOKEN", line, event)
        self.assertTrue(self.commands(self.codex, "Stop")[0].startswith("A=1 /usr/bin/python3 "))

    def test_a_dry_run_hides_a_literal_token_for_the_same_hub(self):
        old = f"LABMON_TOKEN=lmt_SECRETvalue123 python3 /old/labmon_agent_state.py --tool claude --url {URL}"
        self.claude.parent.mkdir()
        self.claude.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": old}]}]}}))
        code, out, _ = self.run_cli("--claude", "--url", URL, "--dry-run")
        self.assertEqual(code, 0)
        self.assertNotIn("lmt_SECRETvalue123", out)
        self.assertIn("LABMON_TOKEN=lmt_<hidden>", out)

    def test_a_token_file_gives_every_entry_the_token_and_the_next_steps_say_so(self):
        code, out, _ = self.run_cli("--claude", "--url", "http://192.168.1.5:8187/mcp")
        self.assertEqual(code, 0)
        self.assertIn("--token-file", out)  # a first install says how to add a token for a hub without Tailscale
        token_file = self.home / "token"
        code, _, err = self.run_cli("--claude", "--url", "http://192.168.1.5:8187/mcp", "--token-file", str(token_file))
        self.assertEqual(code, 2)
        self.assertIn("labmon token add", err)
        token_file.write_text("not a token\n")
        self.assertEqual(self.run_cli("--claude", "--url", "http://192.168.1.5:8187/mcp", "--token-file", str(token_file))[0], 2)
        token_file.write_text("lmt_" + "a" * 43 + "\n")
        code, out, _ = self.run_cli("--claude", "--url", "http://192.168.1.5:8187/mcp", "--token-file", str(token_file))
        self.assertEqual(code, 0)
        prefix = f"LABMON_TOKEN=$(cat {token_file})"
        for event in ("SessionStart", "Stop", "PreToolUse"):
            for line in self.commands(self.claude, event):
                self.assertTrue(line.startswith(prefix + " python3 "), line)
        self.assertNotIn("lmt_aaa", self.claude.read_text())  # the file is read when the hook runs
        self.assertIn("send an access token", out)
        self.assertIn(f"| {prefix} python3 ", out)  # the test command sends it too
        before = self.claude.read_text()
        self.assertEqual(self.run_cli("--claude", "--url", "http://192.168.1.5:8187/mcp", "--token-file", str(token_file))[0], 0)
        self.assertEqual(self.claude.read_text(), before)

    def test_other_hooks_stay_and_an_older_labmon_entry_is_updated_where_it_is(self):
        old = "LABMON_HOST_NAMES=laptop /usr/bin/python3 /old/labmon_agent_state.py --tool codex --url http://old:8187/mcp"
        original = {"model": "o5", "hooks": {
            "SessionStart": [{"hooks": [{"type": "command", "command": "bash mine.sh"}]}, {"hooks": [{"type": "command", "command": old, "timeout": 10}]}],
            "Stop": [{"hooks": [{"type": "command", "command": old}, {"type": "command", "command": "notify-send done"}]},
                     {"hooks": [{"type": "command", "command": old}]}],
            "PreCompact": [{"hooks": [{"type": "command", "command": "bash other.sh"}]}]}}
        self.codex.parent.mkdir()
        self.codex.write_text(json.dumps(original))
        code, out, _ = self.run_cli("--codex", "--url", URL, "--no-context")
        self.assertEqual(code, 0)
        settings = json.loads(self.codex.read_text())
        self.assertEqual(settings["model"], "o5")
        self.assertEqual(settings["hooks"]["PreCompact"], original["hooks"]["PreCompact"])
        new = f"LABMON_HOST_NAMES=laptop /usr/bin/python3 {self.scripts / 'labmon_agent_state.py'} --tool codex --url {URL}"
        self.assertEqual(self.commands(self.codex, "SessionStart"), ["bash mine.sh", new], "updated in place, its variable and Python kept")
        self.assertEqual(self.commands(self.codex, "Stop"), [new, "notify-send done"], "the second LabMon entry is gone, the rest stays")
        self.assertEqual(sorted(settings["hooks"]), ["PermissionRequest", "PostToolUse", "PreCompact", "SessionStart", "Stop", "UserPromptSubmit"])
        self.assertTrue(self.commands(self.codex, "PostToolUse")[0].startswith("/usr/bin/python3 "), "a new entry starts Python the same way")
        backups = list(self.codex.parent.glob("hooks.json.labmon-backup-*"))
        self.assertEqual([json.loads(b.read_text()) for b in backups], [original])
        self.assertIn("[features]\n    hooks = true", out)
        self.assertIn("trust each new or changed hook", out)
        # --python replaces the interpreter; the variable before it stays.
        self.assertEqual(self.run_cli("--codex", "--url", URL, "--no-context", "--python", "python3.12")[0], 0)
        self.assertEqual(self.commands(self.codex, "Stop")[0], new.replace("/usr/bin/python3", "python3.12"))

    def test_the_interpreter_of_an_existing_entry_is_read_from_its_command(self):
        for existing, expected in (("/usr/bin/python3 /a/labmon_agent_state.py --tool claude", "/usr/bin/python3"),
                                   ('py -3 "C:/Ann Lee/labmon_agent_state.py" --url x', "py -3"),
                                   ("/a/labmon_agent_state.py --tool claude", ""),
                                   ('bash -c "python3 /a/labmon_agent_state.py --tool claude"', ""),
                                   ("python3 /a/labmon_agent_state.py.bak", "")):
            self.assertEqual(labmon_hooks.interpreter(existing, "labmon_agent_state.py"), expected, existing)

    def test_a_linked_settings_file_is_changed_where_it_points(self):
        # Dotfiles managers (stow, chezmoi, home-manager) link the file: the link stays, its target changes.
        target = self.home / "dotfiles" / "settings.json"
        target.parent.mkdir()
        target.write_text(json.dumps({"model": "opus"}))
        self.claude.parent.mkdir()
        self.claude.symlink_to(target)
        self.assertEqual(self.run_cli("--claude", "--url", URL)[0], 0)
        self.assertTrue(self.claude.is_symlink())
        self.assertIn("Stop", json.loads(target.read_text())["hooks"])
        self.assertEqual([json.loads(b.read_text()) for b in target.parent.glob("settings.json.labmon-backup-*")], [{"model": "opus"}])
        self.assertEqual(list(self.claude.parent.glob("*labmon-backup*")), [])

    def test_backups_in_the_same_second_are_all_kept_and_the_mode_stays(self):
        self.claude.parent.mkdir()
        self.claude.write_text("{}")
        self.claude.chmod(0o600)
        now = labmon_hooks.dt.datetime(2026, 12, 1, 9, 0, 0)
        for value in ({"a": 1}, {"a": 2}):
            labmon_hooks.write_settings(self.claude, value, now)
        backups = sorted(self.claude.parent.glob("settings.json.labmon-backup-*"))
        self.assertEqual([b.name for b in backups], ["settings.json.labmon-backup-20261201-090000", "settings.json.labmon-backup-20261201-090000-2"])
        self.assertEqual([json.loads(b.read_text()) for b in backups], [{}, {"a": 1}])
        self.assertEqual(self.claude.stat().st_mode & 0o777, 0o600)

    def test_a_dry_run_changes_nothing(self):
        code, out, _ = self.run_cli("--claude", "--codex", "--url", URL, "--dry-run")
        self.assertEqual(code, 0)
        self.assertFalse(self.claude.exists() or self.codex.exists() or self.scripts.exists())
        self.assertIn("would change", out)
        self.assertIn('"PermissionRequest"', out)
        self.assertIn("Dry run: nothing was written.", out)
        # Only the changed hook lists are printed: settings often hold keys, and this output gets pasted.
        self.claude.parent.mkdir()
        self.claude.write_text(json.dumps({"env": {"ANTHROPIC_API_KEY": "sk-secret"}, "apiKeyHelper": "pass show key",
                                           "hooks": {"PreCompact": [{"hooks": [{"type": "command", "command": "keep.sh"}]}]}}))
        code, out, _ = self.run_cli("--claude", "--url", URL, "--dry-run")
        self.assertEqual(code, 0)
        for hidden in ("sk-secret", "pass show key", "keep.sh"):
            self.assertNotIn(hidden, out)
        self.assertIn('"UserPromptSubmit"', out)

    def test_bad_settings_or_address_stop_before_anything_is_written(self):
        self.claude.parent.mkdir()
        self.claude.write_text("{not json")
        code, _, err = self.run_cli("--claude", "--codex", "--url", URL)
        self.assertEqual(code, 2)
        self.assertIn("not valid JSON", err)
        self.assertEqual(self.claude.read_text(), "{not json")
        self.assertFalse(self.codex.exists() or self.scripts.exists())
        self.claude.write_text(json.dumps({"hooks": []}))
        self.assertIn("not an object", self.run_cli("--claude", "--url", URL)[2])
        for url in ("", "hub:8187", "ftp://hub/mcp", "http://hub/mcp; rm -rf ~"):
            code, _, err = self.run_cli("--codex", "--url", url)
            self.assertEqual(code, 2, url)
        self.assertEqual(self.run_cli("--url", URL)[0], 2, "an agent must be named")
        with mock.patch.dict(os.environ, {"LABMON_MCP_URL": URL}):
            self.assertEqual(self.run_cli("--codex")[0], 0, "the address can come from LABMON_MCP_URL")

    def test_codex_hooks_switch_is_read_from_its_config(self):
        home = self.home / ".codex"
        home.mkdir()
        for text, expected in (("[features]\nhooks = true\n", True), ("[features]\nhooks = false\n", False),
                               ("features.hooks = true\n", True), ("[other]\nhooks = true\n[features]\ngoals = true\n", False),
                               ("[tui]\n[features] # on\nhooks = true # yes\n", True)):
            (home / "config.toml").write_text(text)
            self.assertEqual(labmon_hooks.codex_hooks_enabled(home), expected, text)

    def test_windows_commands_start_python_with_the_launcher(self):
        script = PureWindowsPath(r"C:\Users\Ann Lee\.local\share\labmon-agent\labmon_agent_state.py")
        with mock.patch.object(labmon_hooks.os, "name", "nt"):
            line = labmon_hooks.command("py -3", script, "--tool", "claude", "--url", URL)
        self.assertEqual(line, f'py -3 "C:/Users/Ann Lee/.local/share/labmon-agent/labmon_agent_state.py" --tool claude --url {URL}')


if __name__ == "__main__":
    unittest.main()
