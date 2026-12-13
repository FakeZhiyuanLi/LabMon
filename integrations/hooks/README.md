# Agent hooks

Two hooks for Claude Code and Codex. Both use only the Python standard library and talk to the hub's
tailnet MCP endpoint (`/mcp`), so the machine needs a login the hub's access policy names. A machine that
Tailscale cannot identify (a tagged server, or any machine when the hub has no Tailscale) can use an
access token instead: make one on the hub with `labmon token add NAME --role write` and put it in
`LABMON_TOKEN` in the hook's environment, for example
`LABMON_TOKEN=$(cat ~/.config/labmon/token) python3 ~/.local/share/labmon-agent/labmon_context.py --url ...`.

## Session-start hook: shared project context

`labmon_context.py` gives every new agent session the LabMon context of the
project it works in, without being asked: the project's state, next action,
open tasks and the latest handoff from an earlier session. It matches the
session's folder and Git remote against each project's **workspaces** (see
[Shared context between agent sessions](../../docs/agent-guide.md#shared-context-between-agent-sessions)).

It calls the hub's `project_context` tool over the tailnet MCP endpoint
(`/mcp`), so the machine needs a login that the hub's access policy gives at
least the `read` role. It uses only the Python standard library, prints
nothing when no project matches or the hub cannot be reached, and gives up
after about 4 seconds.

## Install

Copy the script somewhere stable, for example:

```sh
mkdir -p ~/.local/share/labmon-agent
cp integrations/hooks/labmon_context.py ~/.local/share/labmon-agent/
```

Try it in a project's folder; it prints the context as plain text:

```sh
cd ~/code/app && echo '{}' | python3 ~/.local/share/labmon-agent/labmon_context.py \
  --url http://hub.<tailnet>:8187/mcp --text --debug
```

**Claude Code** (`~/.claude/settings.json`), next to any hooks you have:

```json
{
  "hooks": {
    "SessionStart": [
      {
        "matcher": "^(startup|resume|clear|compact)$",
        "hooks": [{"type": "command", "timeout": 10,
                   "command": "python3 ~/.local/share/labmon-agent/labmon_context.py --url http://hub.<tailnet>:8187/mcp"}]
      }
    ]
  }
}
```

**Codex** (`~/.codex/hooks.json`, with `hooks = true` under `[features]` in
`config.toml`): add the same command as another `SessionStart` entry. Codex
asks you to trust a new hook the first time it runs it.

Workspaces written for one machine (`ms1:~/code/app`) match the machine's host
name. If the machine knows itself by another name too, list it in
`LABMON_HOST_NAMES` (comma-separated) in the hook's environment.

The hook only reads. Leaving a handoff at the end of the work is up to the
agent: install the LabMon skill (Claude Code) or paste
[`../instructions.md`](../instructions.md) into the agent's instructions.

## Agent state hook: the Agents page

`labmon_agent_state.py` tells the hub what each coding agent is doing, so the
**Agents** page (and its wall view, `#agents/wall`, for a monitor) shows which
agents need you, which are working and which finished. It needs the `write`
role. It sends the state, one short line (the question, the permission asked
for, or the first line of the agent's last message) and a few numbers: the
model and effort, Git branch and number of changed files, context size (and
window, for Codex), tokens used, tool calls and the last tool's name. It never
sends the conversation. Tool calls are counted locally and sent at most every
15 seconds while the agent works, and every report goes out from a background
process, so the agent never waits for the hub. A hook call costs the agent
about 35 ms, essentially Python's start-up: Git, the transcript and the web
client are only touched in the background process. The hub adds turns, a running
clock for the current turn, the last turn's length and an hour-long activity
strip.

| Hook event | Shown as |
|---|---|
| SessionStart | Idle |
| UserPromptSubmit, PostToolUse | Working |
| Notification (permission prompt), PermissionRequest, the AskUserQuestion tool | Needs you |
| Stop | Finished (until the next prompt) |
| Stop, while a command the agent started in the background still runs (Claude Code) | Background, then Finished once those commands exit, unless the agent picks up again first |
| SessionEnd | Ended |

Hovering a stretch of the strip shows what happened in it: the turn, when and
for how long, the tool calls made and the tools seen, the question or the last
message. Clicking a card opens a panel with everything the agent reported and
its history of state changes. The page shows the agents heard from in the last
1 h, 6 h (the default), 12 h, 24 h or 3 days, chosen on the page and saved in
the browser.

**Claude Code** (`~/.claude/settings.json`): run the same command on each of
these events. Copy the script to `~/.local/share/labmon-agent/` first.

```json
{
  "hooks": {
    "SessionStart": [{"hooks": [{"type": "command", "timeout": 10, "command": "python3 ~/.local/share/labmon-agent/labmon_agent_state.py --tool claude --url http://hub.<tailnet>:8187/mcp"}]}],
    "UserPromptSubmit": [{"hooks": [{"type": "command", "timeout": 10, "command": "python3 ~/.local/share/labmon-agent/labmon_agent_state.py --tool claude --url http://hub.<tailnet>:8187/mcp"}]}],
    "PreToolUse": [{"matcher": "AskUserQuestion", "hooks": [{"type": "command", "timeout": 10, "command": "python3 ~/.local/share/labmon-agent/labmon_agent_state.py --tool claude --url http://hub.<tailnet>:8187/mcp"}]}],
    "PostToolUse": [{"matcher": "*", "hooks": [{"type": "command", "timeout": 10, "command": "python3 ~/.local/share/labmon-agent/labmon_agent_state.py --tool claude --url http://hub.<tailnet>:8187/mcp"}]}],
    "Notification": [{"hooks": [{"type": "command", "timeout": 10, "command": "python3 ~/.local/share/labmon-agent/labmon_agent_state.py --tool claude --url http://hub.<tailnet>:8187/mcp"}]}],
    "Stop": [{"hooks": [{"type": "command", "timeout": 10, "command": "python3 ~/.local/share/labmon-agent/labmon_agent_state.py --tool claude --url http://hub.<tailnet>:8187/mcp"}]}],
    "SessionEnd": [{"hooks": [{"type": "command", "timeout": 10, "command": "python3 ~/.local/share/labmon-agent/labmon_agent_state.py --tool claude --url http://hub.<tailnet>:8187/mcp"}]}]
  }
}
```

**Codex** (`~/.codex/hooks.json`): the same command with `--tool codex` on
SessionStart, UserPromptSubmit, PermissionRequest, PostToolUse and Stop. Codex
asks you to trust each new hook once.

Set `LABMON_HOST_NAMES` (for example `ms1`) to name the machine on the page;
otherwise its host name is used. To try the hook by hand:

```sh
echo '{"hook_event_name": "UserPromptSubmit", "session_id": "test", "cwd": "'$PWD'"}' | \
  python3 labmon_agent_state.py --tool claude --url http://hub.<tailnet>:8187/mcp --foreground
```

**Phone alerts.** Two alert rules (Settings → Alert rules) cover agents: an
agent has waited for you for 3 minutes (on by default), and an agent finished
its turn (off by default). They go to your alert targets but stay out of the
activity feed, and nothing is sent when you answer.
