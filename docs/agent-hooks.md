# Install the agent hooks

Two hooks connect Claude Code and Codex to the hub. Install them on each
machine where you run a coding agent; that machine does not have to be the
hub or a node.

- **Agent state** (`labmon_agent_state.py`) tells the hub what each session is
  doing, for the **Agents** page and the agent alerts. It needs a login that
  the hub's access policy gives the `write` role.
- **Project context** (`labmon_context.py`) gives a new session its LabMon
  project's state, open tasks and latest handoff. It needs at least the
  `read` role. See
  [Shared context between agent sessions](agent-guide.md#shared-context-between-agent-sessions).

Both use only the Python standard library (3.9 or newer) and talk to the
hub's tailnet MCP endpoint, `http://<hub>:8187/mcp`. Without Tailscale, the
machine reaches the hub only through an SSH tunnel.

## Install with one command

Get a copy of LabMon on the machine (`git clone` or a release archive), then
run, in its folder:

```sh
python3 scripts/labmon.py hooks install --claude --codex --url http://hub.<tailnet>:8187/mcp
```

Give `--claude`, `--codex` or both. The command:

1. copies the two hook scripts to `~/.local/share/labmon-agent/`;
2. adds LabMon's entries to `~/.claude/settings.json` (Claude Code) and
   `~/.codex/hooks.json` (Codex). `$CLAUDE_CONFIG_DIR` and `$CODEX_HOME`
   move these files if you set them;
3. copies each file it changes to `<file>.labmon-backup-<time>` first.

Your other hooks and settings stay as they are. A LabMon entry that is
already there is updated where it is, and a second copy of it is removed. The
update keeps a `VAR=value` before the command (such as
`LABMON_HOST_NAMES=laptop`) and the Python the entry starts (such as
`/usr/bin/python3`), unless you give `--python`; new entries start Python
the same way. If the settings file is a
link (from a dotfiles manager), the file it points to is changed and backed
up, and the link stays.

Running the command again with the same options changes nothing. Run it with
a new `--url` to move the hooks to a new hub address, and again after you
update LabMon to update the scripts. Codex asks you to trust each hook again
when its command changes.

Options:

| Option | What it does |
|---|---|
| `--dry-run` | Print the changes and the new hook lists (not the rest of the file, which can hold keys), and change nothing |
| `--no-context` | Install only the agent state hook |
| `--python CMD` | How the agent starts Python. Default `python3`, on Windows `py -3`; without it, an existing LabMon entry keeps its own |
| `--token-file FILE` | Send the access token in FILE with every hook (`LABMON_TOKEN=$(cat FILE)`), for a hub that cannot identify this machine |
| `--dir DIR` | Where the scripts go. Default `~/.local/share/labmon-agent` |

`$LABMON_MCP_URL` can replace `--url`.

A machine that Tailscale cannot identify (a tagged server, or any machine
when the hub has no Tailscale) needs an access token: make one on the hub
with `labmon token add NAME --role write`, save it in a file only you can
read (`chmod 600`), and pass `--token-file FILE`: every LabMon hook then
starts with `LABMON_TOKEN=$(cat FILE)`, so the token itself is not written
into the settings file. You can also set `LABMON_TOKEN` in the agent's
environment yourself. Running the command again keeps a `LABMON_TOKEN` prefix,
and new entries get the same one, as long as `--url` names the same hub; with
the address of another hub the old token is removed (it belongs to the old
hub), and the command says so. `--dry-run` hides a literal token in what it
prints. `--token-file` is not available on Windows.

Then:

- **Claude Code** reads hooks when a session starts. Start a new session, or
  review the new hooks under `/hooks`.
- **Codex** runs hooks only when `~/.codex/config.toml` has
  `hooks = true` under `[features]`; the command tells you when it is
  missing. Codex also asks you to trust each new or changed hook before it
  runs it. Start Codex and approve the LabMon hooks; until you do, they do
  not run.

The command ends with a line to try the agent state hook by hand. A session
named `test` then shows on the Agents page.

## Windows

The hooks run on Windows (Windows cannot be the hub or a node). Windows
support is experimental: it has not been tested on a Windows machine yet, so
please report what you find. Install
Python from python.org, which includes the `py` launcher, and run in
PowerShell, in the LabMon folder:

```powershell
py -3 scripts\labmon.py hooks install --claude --codex --url http://hub.<tailnet>:8187/mcp
```

The scripts go to `%USERPROFILE%\.local\share\labmon-agent\`, and each hook
command looks like this:

```
py -3 C:/Users/you/.local/share/labmon-agent/labmon_agent_state.py --tool claude --url http://hub.<tailnet>:8187/mcp
```

The path is in double quotes when it has spaces.

Windows has no `fork`, so the hook writes the report to a file in its cache
folder and starts a detached copy of itself to send it, then returns at once;
the agent does not wait for the hub. To name
the machine on the page, set `LABMON_HOST_NAMES` for your user
(`setx LABMON_HOST_NAMES laptop`) and restart the agent.

## Install by hand

Copy `integrations/hooks/labmon_agent_state.py` and
`integrations/hooks/labmon_context.py` to `~/.local/share/labmon-agent/`.

**Claude Code** (`~/.claude/settings.json`), next to any hooks you have:

```json
{
  "hooks": {
    "SessionStart": [
      {"matcher": "^(startup|resume|clear|compact)$", "hooks": [{"type": "command", "timeout": 10, "command": "python3 ~/.local/share/labmon-agent/labmon_context.py --url http://hub.<tailnet>:8187/mcp"}]},
      {"hooks": [{"type": "command", "timeout": 10, "command": "python3 ~/.local/share/labmon-agent/labmon_agent_state.py --tool claude --url http://hub.<tailnet>:8187/mcp"}]}
    ],
    "UserPromptSubmit": [{"hooks": [{"type": "command", "timeout": 10, "command": "python3 ~/.local/share/labmon-agent/labmon_agent_state.py --tool claude --url http://hub.<tailnet>:8187/mcp"}]}],
    "PreToolUse": [{"matcher": "AskUserQuestion", "hooks": [{"type": "command", "timeout": 10, "command": "python3 ~/.local/share/labmon-agent/labmon_agent_state.py --tool claude --url http://hub.<tailnet>:8187/mcp"}]}],
    "PostToolUse": [{"matcher": "*", "hooks": [{"type": "command", "timeout": 10, "command": "python3 ~/.local/share/labmon-agent/labmon_agent_state.py --tool claude --url http://hub.<tailnet>:8187/mcp"}]}],
    "Notification": [{"hooks": [{"type": "command", "timeout": 10, "command": "python3 ~/.local/share/labmon-agent/labmon_agent_state.py --tool claude --url http://hub.<tailnet>:8187/mcp"}]}],
    "Stop": [{"hooks": [{"type": "command", "timeout": 10, "command": "python3 ~/.local/share/labmon-agent/labmon_agent_state.py --tool claude --url http://hub.<tailnet>:8187/mcp"}]}],
    "SessionEnd": [{"hooks": [{"type": "command", "timeout": 10, "command": "python3 ~/.local/share/labmon-agent/labmon_agent_state.py --tool claude --url http://hub.<tailnet>:8187/mcp"}]}]
  }
}
```

**Codex** (`~/.codex/hooks.json`, with `hooks = true` under `[features]` in
`config.toml`): the same format. Put the context hook on `SessionStart`, and
the agent state hook, with `--tool codex`, on `SessionStart`,
`UserPromptSubmit`, `PermissionRequest`, `PostToolUse` and `Stop`.

On Windows, write `py -3 "%USERPROFILE%\.local\share\labmon-agent\labmon_agent_state.py"`
in place of `python3 ~/.local/share/labmon-agent/labmon_agent_state.py` if
the agent runs hooks in `cmd`, or the full path (as above) to be safe in any
shell.

To try the agent state hook by hand:

```sh
echo '{"hook_event_name": "UserPromptSubmit", "session_id": "test", "cwd": "'$PWD'"}' | \
  python3 ~/.local/share/labmon-agent/labmon_agent_state.py --tool claude --url http://hub.<tailnet>:8187/mcp --foreground
```

## When the hub cannot be reached

The hooks never hold up the agent. The context hook gives up after about 4
seconds and prints nothing. The agent state hook sends every report from a background
process; if the hub is asleep or restarting, it marks the report unsent and:

- the background process tries again after 5 seconds, then less and less
  often (at most every 2 minutes), for up to an hour;
- the next hook call sends the session's current state. While the agent
  works, that is the first tool call 5 seconds or more after the last try
  (normally tool calls are sent at most every 15 seconds).

Only a hub that cannot be reached, a timeout or a busy hub (HTTP 408, 429
or 5xx) is tried again. A refusal that will not change, such as 401 (a
wrong or revoked `LABMON_TOKEN`), 403 (the machine's login does not have the
role) or 404 (a wrong `--url`), is not:
try the hook by hand with `--foreground` to see the error.

Each report carries the time of the event and its number in the session, so
the hub ignores one that arrives after a newer one. A report that was late
cannot bring back a **Needs you** card the agent already moved past. The hub
takes a report that is newer by either its time or its number, so a report
still gets through after the hook's cache is cleared (the numbers start
again) or the machine's clock steps back. The cost is that a late report can
also get through in that moment; the next report puts the state right.
