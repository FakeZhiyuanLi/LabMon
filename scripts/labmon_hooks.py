"""labmon hooks: add LabMon's agent hooks to Claude Code or Codex on this machine.

    labmon hooks install --claude --url http://hub.<tailnet>:8187/mcp
    labmon hooks install --codex  --url http://hub.<tailnet>:8187/mcp --dry-run

Run it on the machine where the agent runs, which need not be the hub. It copies the two hook
scripts (integrations/hooks) to ~/.local/share/labmon-agent/ and merges LabMon's entries into
~/.claude/settings.json ($CLAUDE_CONFIG_DIR) or ~/.codex/hooks.json ($CODEX_HOME). Other hooks and
settings stay as they are; a LabMon entry that is already there is updated where it is; the file is
copied to <file>.labmon-backup-<time> before it changes. Running it again changes nothing.
--dry-run prints the result and changes nothing. Standard library only.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import sys
from urllib.parse import urlsplit, urlunsplit

HOOKS_DIR = Path(__file__).resolve().parents[1] / "integrations" / "hooks"
STATE, CONTEXT = "labmon_agent_state.py", "labmon_context.py"
TIMEOUT = 10
# (event, matcher) for each agent: where the state hook runs, and where the context hook runs.
STATE_EVENTS = {
    "claude": [("SessionStart", None), ("UserPromptSubmit", None), ("PreToolUse", "AskUserQuestion"), ("PostToolUse", "*"),
               ("Notification", None), ("Stop", None), ("SessionEnd", None)],
    "codex": [("SessionStart", None), ("UserPromptSubmit", None), ("PermissionRequest", None), ("PostToolUse", None), ("Stop", None)],
}
CONTEXT_EVENT = {"claude": ("SessionStart", "^(startup|resume|clear|compact)$"), "codex": ("SessionStart", None)}
NAMES = {"claude": "Claude Code", "codex": "Codex"}
ENV_PREFIX = re.compile(r"^((?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)+)")


class HooksError(Exception):
    pass


def settings_file(agent):
    if agent == "claude":
        return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "settings.json"
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "hooks.json"


def hub_url(value):
    """The hub's MCP endpoint, http(s)://host[:port]/mcp; /mcp is added when there is no path."""
    if not value:
        raise HooksError("give the hub's MCP address: --url http://<hub>:8187/mcp (or set LABMON_MCP_URL)")
    parts = urlsplit(value.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname or re.search(r"[\s\"'`$\\]", value.strip()):
        raise HooksError(f"--url must look like http://<hub>:8187/mcp, not {value!r}")
    return urlunsplit((parts.scheme, parts.netloc, parts.path if parts.path not in ("", "/") else "/mcp", parts.query, ""))


def quote(text):
    if os.name == "nt":
        return f'"{text}"' if re.search(r"[\s&()^]", text) else text
    return shlex.quote(text)


def command(python, script, *args):
    path = script.as_posix() if os.name == "nt" else str(script)
    return " ".join([python, quote(path), *(quote(a) for a in args)])


def entries(agent, folder, url, python, context=True):
    """(event, matcher, script name, command) for every hook LabMon wants in this agent's settings."""
    state = command(python, folder / STATE, "--tool", agent, "--url", url)
    out = [(event, matcher, STATE, state) for event, matcher in STATE_EVENTS[agent]]
    if context:
        out.insert(0, (*CONTEXT_EVENT[agent], CONTEXT, command(python, folder / CONTEXT, "--url", url)))
    return out


def merge(settings, wanted):
    """Add or update LabMon's hooks in a settings object, in place. Returns what changed, one line each.

    A LabMon hook is one whose command names the script. The first one on an event is updated where it
    stands (keeping any VAR=value set before it); others on that event for the same script are removed;
    if there is none, a new entry is added at the end. Nothing else is touched."""
    hooks = settings.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise HooksError('"hooks" in the settings is not an object; nothing was changed')
    changes = []
    for event, matcher, script, line in wanted:
        groups = hooks.setdefault(event, [])
        if not isinstance(groups, list):
            raise HooksError(f'"hooks"."{event}" in the settings is not a list; nothing was changed')
        found, emptied = False, []
        for group in groups:
            mine = [h for h in (group.get("hooks") if isinstance(group, dict) else None) or []
                    if isinstance(h, dict) and isinstance(h.get("command"), str) and script in h["command"]]
            for hook in mine:
                if found:
                    group["hooks"].remove(hook)
                    emptied += [] if group["hooks"] else [group]
                    changes.append(f"{event}: removed a second {script} entry")
                    continue
                found = True
                prefix = ENV_PREFIX.match(hook["command"])
                new = (prefix.group(1) if prefix else "") + line
                if hook["command"] != new:
                    hook["command"] = new
                    changes.append(f"{event}: updated {script}")
        hooks[event] = [g for g in groups if not any(g is e for e in emptied)]
        if not found:
            group = {"matcher": matcher} if matcher else {}
            group["hooks"] = [{"type": "command", "command": line, "timeout": TIMEOUT}]
            hooks[event].append(group)
            changes.append(f"{event}: added {script}")
    return changes


def read_settings(path):
    if not path.exists():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8") or "{}")
    except (OSError, ValueError) as error:
        raise HooksError(f"{path} is not valid JSON ({error}); fix it or move it away. Nothing was changed.") from error
    if not isinstance(value, dict):
        raise HooksError(f"{path} does not hold a JSON object; nothing was changed")
    return value


def write_settings(path, value, now):
    """Back up the old file, then write the new one whole."""
    path.parent.mkdir(parents=True, exist_ok=True)
    backup = None
    if path.exists():
        backup = path.with_name(f"{path.name}.labmon-backup-{now:%Y%m%d-%H%M%S}")
        shutil.copy2(path, backup)
    temp = path.with_name(f".{path.name}.labmon-tmp")
    temp.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    if backup:
        shutil.copymode(backup, temp)
    os.replace(temp, path)
    return backup


def copy_scripts(folder, dry_run):
    """Copy the hook scripts next to each other in ``folder``. Returns the ones copied."""
    copied = []
    for name in (STATE, CONTEXT):
        source, target = HOOKS_DIR / name, folder / name
        if target.exists() and target.read_bytes() == source.read_bytes():
            continue
        copied.append(name)
        if not dry_run:
            folder.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
    return copied


def codex_hooks_enabled(home):
    """True when Codex's config.toml turns hooks on ([features] hooks = true)."""
    try:
        text = (home / "config.toml").read_text(encoding="utf-8")
    except OSError:
        return False
    section = ""
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        header = re.fullmatch(r"\[\s*([^\]]+?)\s*\]", line)
        if header:
            section = header.group(1)
        elif re.fullmatch(r"(features\.)?hooks\s*=\s*true", line) and (section == "features" or (not section and line.startswith("features."))):
            return True
    return False


def install(args, out=print, now=None):
    url = hub_url(args.url or os.environ.get("LABMON_MCP_URL", ""))
    folder = Path(os.path.abspath(Path(args.dir).expanduser()))
    python = args.python or ("py -3" if os.name == "nt" else "python3")
    now = now or dt.datetime.now()
    agents = [a for a in ("claude", "codex") if getattr(args, a)]
    plans = []
    for agent in agents:  # read and merge everything first: a bad file stops the whole install before anything is written
        path = settings_file(agent)
        settings = read_settings(path)
        before = json.dumps(settings, sort_keys=True)
        changes = merge(settings, entries(agent, folder, url, python, context=not args.no_context))
        plans.append((agent, path, settings, changes if json.dumps(settings, sort_keys=True) != before else []))
    copied = copy_scripts(folder, args.dry_run)
    verb = "would copy" if args.dry_run else "copied"
    out(f"Hook scripts in {folder}: " + (f"{verb} {', '.join(copied)}" if copied else "up to date"))
    for agent, path, settings, changes in plans:
        if not changes:
            out(f"{NAMES[agent]}: {path} already has LabMon's hooks; nothing to change")
            continue
        if args.dry_run:
            out(f"{NAMES[agent]}: would change {path}:")
            for change in changes:
                out(f"  {change}")
            out(json.dumps(settings, indent=2))
            continue
        backup = write_settings(path, settings, now)
        out(f"{NAMES[agent]}: updated {path}" + (f" (the old file is {backup.name})" if backup else ""))
        for change in changes:
            out(f"  {change}")
    if args.dry_run:
        out("Dry run: nothing was written.")
    out("")
    out("Next:")
    if "claude" in agents:
        out("- Claude Code reads hooks when a session starts: start a new session (or review them under /hooks).")
    if "codex" in agents:
        home = settings_file("codex").parent
        if not codex_hooks_enabled(home):
            out(f"- Codex runs hooks only when {home / 'config.toml'} has:\n    [features]\n    hooks = true")
        out("- Codex asks you to trust each new or changed hook the first time it would run it. Start Codex and "
            "approve the LabMon hooks; until you do, they do not run.")
    out("- The hub's access policy must give this machine's Tailscale login the write role (the Agents page) "
        "and at least read (the project context).")
    sample = '{"hook_event_name": "UserPromptSubmit", "session_id": "test"}'
    run = command(python, folder / STATE, "--tool", agents[0], "--url", url, "--foreground")
    shell = "in PowerShell" if os.name == "nt" else "in a terminal"
    out(f"- To try it {shell} (a test session shows on the Agents page and prints nothing when it works):\n"
        f"    {chr(39) + sample + chr(39) if os.name == 'nt' else 'echo ' + shlex.quote(sample)} | {run}")
    return 0


def build_parser():
    parser = argparse.ArgumentParser(prog="labmon hooks", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="action", required=True)
    add = sub.add_parser("install", help="add LabMon's hooks to Claude Code and/or Codex on this machine")
    add.add_argument("--claude", action="store_true", help="Claude Code: ~/.claude/settings.json")
    add.add_argument("--codex", action="store_true", help="Codex: ~/.codex/hooks.json")
    add.add_argument("--url", help="the hub's MCP address, http://<hub>:8187/mcp (default: $LABMON_MCP_URL)")
    add.add_argument("--dry-run", action="store_true", help="print what would change and change nothing")
    add.add_argument("--no-context", action="store_true", help="only the Agents page hook, not the session-start context hook")
    add.add_argument("--dir", default=str(Path.home() / ".local" / "share" / "labmon-agent"),
                     help="where the hook scripts go (default ~/.local/share/labmon-agent)")
    add.add_argument("--python", help='how the agent starts Python (default "python3", on Windows "py -3")')
    return parser


def main(argv=None):
    args = build_parser().parse_args(sys.argv[1:] if argv is None else argv)
    if not (args.claude or args.codex):
        print("labmon hooks install: say which agent: --claude, --codex or both", file=sys.stderr)
        return 2
    try:
        return install(args)
    except (HooksError, OSError) as error:
        print(f"labmon hooks install: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
