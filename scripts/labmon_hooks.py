"""labmon hooks: add LabMon's agent hooks to Claude Code or Codex on this machine.

    labmon hooks install --claude --url http://hub.<tailnet>:8187/mcp
    labmon hooks install --codex  --url http://hub.<tailnet>:8187/mcp --dry-run
    labmon hooks install --claude --url http://192.168.1.5:8187/mcp --token-file ~/.config/labmon/token

Run it on the machine where the agent runs, which need not be the hub. It copies the two hook
scripts (integrations/hooks) to ~/.local/share/labmon-agent/ and merges LabMon's entries into
~/.claude/settings.json ($CLAUDE_CONFIG_DIR) or ~/.codex/hooks.json ($CODEX_HOME). Other hooks and
settings stay as they are; a LabMon entry that is already there is updated where it is (keeping its
Python and any VAR=value before it, unless --python is given); the file is copied to
<file>.labmon-backup-<time> before it changes. Running it again with the same options changes nothing.
--token-file makes every LabMon hook send the access token in that file (LABMON_TOKEN=$(cat FILE)), for a
hub that cannot identify this machine through Tailscale. A LABMON_TOKEN already set on a LabMon hook is kept
only while --url names the same hub. --dry-run prints the changed hook lists (with any literal token hidden)
and changes nothing. Standard library only.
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
# VAR=value before the command; a value may be $(...) or quoted, as in LABMON_TOKEN=$(cat ~/.config/labmon/token).
ENV_VALUE = r"""(?:\$\([^()]*\)|"[^"]*"|'[^']*'|\S*)"""
ENV_PREFIX = re.compile(rf"^((?:[A-Za-z_][A-Za-z0-9_]*={ENV_VALUE}\s+)+)")
TOKEN_ASSIGNMENT = re.compile(rf"(?:^|\s)(LABMON_TOKEN={ENV_VALUE})\s")
TOKEN_STRIP = re.compile(rf"(?:^|(?<=\s))LABMON_TOKEN={ENV_VALUE}\s+")
URL_ARGUMENT = re.compile(r"""--url\s+(?:'([^']*)'|"([^"]*)"|(\S+))""")
LITERAL_TOKEN = re.compile(r"lmt_[A-Za-z0-9_-]+")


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


def command_url(command):
    """The --url a hook command passes, or None."""
    found = URL_ARGUMENT.search(command)
    return next((g for g in found.groups() if g is not None), None) if found else None


def same_hub(one, other):
    """Whether two hub addresses name the same hub (scheme, host and port)."""
    if not one or not other:
        return False
    try:
        a, b = urlsplit(one), urlsplit(other)
        return (a.scheme, (a.hostname or "").lower(), a.port) == (b.scheme, (b.hostname or "").lower(), b.port)
    except ValueError:
        return False


def token_prefix(value):
    """LABMON_TOKEN=$(cat FILE) for --token-file, after checking that FILE holds an access token."""
    if os.name == "nt":
        raise HooksError("--token-file is not supported on Windows; set LABMON_TOKEN in the agent's environment instead")
    path = Path(os.path.abspath(Path(value).expanduser()))
    if re.search(r"[()`$\\\n\"]", str(path)):
        raise HooksError(f"--token-file: {path} has characters a hook command cannot quote; move the file")
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError as error:
        raise HooksError(f"--token-file: {path} cannot be read ({error.strerror or error}). Make a token on the hub with "
                         "`labmon token add NAME --role write` and save it in that file (chmod 600).") from error
    if not LITERAL_TOKEN.fullmatch(text):
        raise HooksError(f"--token-file: {path} does not hold a LabMon access token (lmt_...) and nothing else")
    return f"LABMON_TOKEN=$(cat {shlex.quote(str(path))})"


def hide_tokens(text):
    """Literal access tokens replaced, for output that gets pasted into chats and issues."""
    return LITERAL_TOKEN.sub("lmt_<hidden>", text)


def quote(text):
    if os.name == "nt":
        return f'"{text}"' if re.search(r"[\s&()^]", text) else text
    return shlex.quote(text)


def tail(script, *args):
    """The command after the interpreter: the script and its arguments."""
    path = script.as_posix() if os.name == "nt" else str(script)
    return " ".join([quote(path), *(quote(a) for a in args)])


def command(python, script, *args):
    return f"{python} {tail(script, *args)}"


def entries(agent, folder, url, python, context=True):
    """(event, matcher, script name, interpreter, script and arguments) for every hook LabMon wants."""
    state = tail(folder / STATE, "--tool", agent, "--url", url)
    out = [(event, matcher, STATE, python, state) for event, matcher in STATE_EVENTS[agent]]
    if context:
        out.insert(0, (*CONTEXT_EVENT[agent], CONTEXT, python, tail(folder / CONTEXT, "--url", url)))
    return out


def interpreter(existing, script):
    """The interpreter an existing hook command starts the script with ("/usr/bin/python3"), or ""."""
    name = re.escape(script)
    found = re.match(rf"(.*?)(?:\"[^\"]*{name}\"|'[^']*{name}'|\S*{name})(?:\s|$)", existing)
    kept = found.group(1).strip() if found else ""
    return "" if kept.count(chr(34)) % 2 or kept.count(chr(39)) % 2 else kept  # half of a quoted command: not ours to keep


def merge(settings, wanted, keep_python=True, token=None):
    """Add or update LabMon's hooks in a settings object, in place. Returns what changed, one line each.

    A LabMon hook is one whose command names the script. The first one on an event is updated where it
    stands (keeping any VAR=value set before it and, with ``keep_python``, the interpreter it uses);
    others on that event for the same script are removed; if there is none, a new entry is added at the
    end (with ``keep_python``, started like the LabMon entries already there, and with their LABMON_TOKEN in any
    case). ``token`` (LABMON_TOKEN=...) replaces any LABMON_TOKEN on every entry. Without it, a LABMON_TOKEN is
    kept, and given to new entries, only from entries that already send to the same hub: a token made for one hub
    is never sent to another. Nothing else is touched."""
    hooks = settings.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise HooksError('"hooks" in the settings is not an object; nothing was changed')
    changes = []
    url = command_url(wanted[0][4]) if wanted else None
    # A new entry sends the access token (LABMON_TOKEN=..., see labmon token add) the way the LabMon entries already
    # there for this hub do, or the hub would refuse it.
    names = {w[2] for w in wanted}
    prefixes = [(ENV_PREFIX.match(h["command"]) or [""])[0]
                for groups in hooks.values() if isinstance(groups, list)
                for group in groups if isinstance(group, dict) and isinstance(group.get("hooks"), list)
                for h in group["hooks"] if isinstance(h, dict) and isinstance(h.get("command"), str)
                and any(name in h["command"] for name in names) and same_hub(command_url(h["command"]), url)]
    if token:
        token = token + " "
    else:
        token = next((m.group(1) + " " for m in map(TOKEN_ASSIGNMENT.search, prefixes) if m), "")
    if keep_python:  # a new entry starts Python the way the LabMon entries already there do
        scripts = {w[2] for w in wanted}
        found = [interpreter(h["command"][len((ENV_PREFIX.match(h["command"]) or [""])[0]):], name)
                 for groups in hooks.values() if isinstance(groups, list)
                 for group in groups if isinstance(group, dict) and isinstance(group.get("hooks"), list)
                 for h in group["hooks"] if isinstance(h, dict) and isinstance(h.get("command"), str)
                 for name in scripts if name in h["command"]]
        usual = next((f for f in found if f), "")
        wanted = [(e, m, name, usual or python, rest) for e, m, name, python, rest in wanted]
    for event, matcher, script, python, rest in wanted:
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
                env = prefix.group(1) if prefix else ""
                kept = interpreter(hook["command"][len(env):], script) if keep_python else ""
                if token and token not in env:
                    env = token + TOKEN_STRIP.sub("", env, count=1)
                elif TOKEN_ASSIGNMENT.search(env) and not same_hub(command_url(hook["command"]), url):
                    env = TOKEN_STRIP.sub("", env, count=1)
                    old = urlsplit(command_url(hook["command"]) or "")
                    changes.append(f"{event}: removed LABMON_TOKEN from {script}: it was set for "
                                   f"{old.netloc or 'another hub'}, not this hub")
                new = f"{env}{kept or python} {rest}"
                if hook["command"] != new:
                    hook["command"] = new
                    changes.append(f"{event}: updated {script}")
        hooks[event] = [g for g in groups if not any(g is e for e in emptied)]
        if not found:
            group = {"matcher": matcher} if matcher else {}
            group["hooks"] = [{"type": "command", "command": f"{token}{python} {rest}", "timeout": TIMEOUT}]
            hooks[event].append(group)
            changes.append(f"{event}: added {script}")
    return changes


def labmon_commands(settings):
    """The commands of LabMon's hooks in a settings object."""
    hooks = settings.get("hooks") if isinstance(settings.get("hooks"), dict) else {}
    return [h["command"] for groups in hooks.values() if isinstance(groups, list)
            for group in groups if isinstance(group, dict) and isinstance(group.get("hooks"), list)
            for h in group["hooks"] if isinstance(h, dict) and isinstance(h.get("command"), str)
            and (STATE in h["command"] or CONTEXT in h["command"])]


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
    """Back up the old file, then write the new one whole. ``path`` is the real file, not a link to it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    backup = None
    if path.exists():
        stem, number = f"{path.name}.labmon-backup-{now:%Y%m%d-%H%M%S}", 1
        backup = path.with_name(stem)
        while backup.exists():  # two runs in one second keep both backups
            number += 1
            backup = path.with_name(f"{stem}-{number}")
        shutil.copy2(path, backup)
    temp = path.with_name(f".{path.name}.labmon-tmp")
    if temp.exists():
        temp.unlink()
    # Created with the old file's mode, so a private settings file never has a readable copy.
    mode = path.stat().st_mode & 0o777 if backup else 0o644
    with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode), "w", encoding="utf-8") as handle:
        handle.write(json.dumps(value, indent=2) + "\n")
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
    token = token_prefix(args.token_file) if getattr(args, "token_file", None) else None
    now = now or dt.datetime.now()
    agents = [a for a in ("claude", "codex") if getattr(args, a)]
    plans = []
    for agent in agents:  # read and merge everything first: a bad file stops the whole install before anything is written
        path = settings_file(agent)
        if path.is_symlink():  # a dotfiles manager's link: change the file it points to, and keep the link
            path = path.resolve()
        settings = read_settings(path)
        before = json.loads(json.dumps(settings.get("hooks", {})))
        changes = merge(settings, entries(agent, folder, url, python, context=not args.no_context), keep_python=not args.python,
                        token=token)
        changed = {e: v for e, v in settings["hooks"].items() if not isinstance(before, dict) or before.get(e) != v}
        plans.append((agent, path, settings, changes if changed else [], changed))
    copied = copy_scripts(folder, args.dry_run)
    verb = "would copy" if args.dry_run else "copied"
    out(f"Hook scripts in {folder}: " + (f"{verb} {', '.join(copied)}" if copied else "up to date"))
    for agent, path, settings, changes, changed in plans:
        if not changes:
            out(f"{NAMES[agent]}: {path} already has LabMon's hooks; nothing to change")
            continue
        if args.dry_run:
            out(f"{NAMES[agent]}: would change {path}:")
            for change in changes:
                out(f"  {change}")
            out("The changed hook lists (the rest of the file stays as it is; access tokens are hidden):")
            out(hide_tokens(json.dumps({"hooks": changed}, indent=2)))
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
    sent = sorted({m.group(1) for _, _, settings, _, _ in plans for m in map(TOKEN_ASSIGNMENT.search, labmon_commands(settings)) if m})
    if any("removed LABMON_TOKEN" in change for _, _, _, changes, _ in plans for change in changes):
        out("- A LABMON_TOKEN set for another hub was removed: that token belongs to the old hub. If this hub needs "
            "a token too, make one on it and run this again with --token-file FILE.")
    if sent:
        out("- These hooks send an access token (LABMON_TOKEN). It needs the write role on this hub (the Agents page): "
            "make it there with `labmon token add NAME --role write`.")
    else:
        out("- The hub's access policy must give this machine's Tailscale login the write role (the Agents page) "
            "and at least read (the project context). If the hub cannot identify this machine through Tailscale "
            "(a hub without Tailscale, or a tagged machine), make a token on the hub with "
            "`labmon token add NAME --role write`, save it in a file only you can read, and run this again with "
            "--token-file FILE.")
    sample = '{"hook_event_name": "UserPromptSubmit", "session_id": "test"}'
    run = command(python, folder / STATE, "--tool", agents[0], "--url", url, "--foreground")
    if len(sent) == 1 and os.name != "nt":
        run = hide_tokens(sent[0]) + " " + run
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
    add.add_argument("--dry-run", action="store_true", help="print the changed hook lists and change nothing")
    add.add_argument("--no-context", action="store_true", help="only the Agents page hook, not the session-start context hook")
    add.add_argument("--dir", default=str(Path.home() / ".local" / "share" / "labmon-agent"),
                     help="where the hook scripts go (default ~/.local/share/labmon-agent)")
    add.add_argument("--token-file", metavar="FILE",
                     help="send the access token in FILE (labmon token add on the hub) with every hook, for a hub that "
                     "cannot identify this machine through Tailscale")
    add.add_argument("--python", help='how the agent starts Python (default "python3", on Windows "py -3"; '
                     'without it, a LabMon hook that is already there keeps its own)')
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
