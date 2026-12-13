# Agent hooks

Two hooks for Claude Code and Codex. Both use only the Python standard library and talk to the hub's
tailnet MCP endpoint (`/mcp`), so the machine needs a login the hub's access policy names. A machine that
Tailscale cannot identify (a tagged server, or any machine when the hub has no Tailscale) can use an
access token instead: make one on the hub with `labmon token add NAME --role write` and put it in
`LABMON_TOKEN` in the hook's environment, for example
`LABMON_TOKEN=$(cat ~/.config/labmon/token) python3 ~/.local/share/labmon-agent/labmon_context.py --url ...`.

**Install them with one command**, on the machine where the agent runs:

```sh
python3 scripts/labmon.py hooks install --claude --codex --url http://hub.<tailnet>:8187/mcp
```

It copies both scripts to `~/.local/share/labmon-agent/` and merges LabMon's
entries into `~/.claude/settings.json` and `~/.codex/hooks.json`, with a
backup and without touching your other hooks. `--dry-run` shows the changed
hook lists first. The steps, the Windows commands and the JSON for installing by hand
are in [Install the agent hooks](../../docs/agent-hooks.md).

## Session-start hook: shared project context

`labmon_context.py` gives every new agent session the LabMon context of the
project it works in, without being asked: the project's state, next action,
open tasks and the latest handoff from an earlier session. It matches the
session's folder and Git remote against each project's **workspaces** (see
[Shared context between agent sessions](../../docs/agent-guide.md#shared-context-between-agent-sessions)).

It calls the hub's `project_context` tool, so the machine needs a login that
the hub's access policy gives at least the `read` role. It prints nothing
when no project matches or the hub cannot be reached, and gives up after
about 4 seconds. Try it in a project's folder; it prints the context as plain
text:

```sh
cd ~/code/app && echo '{}' | python3 ~/.local/share/labmon-agent/labmon_context.py \
  --url http://hub.<tailnet>:8187/mcp --text --debug
```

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
process (on Windows, a detached copy of the script; experimental), so the agent never waits
for the hub. A hook call costs the agent about 35 ms, essentially Python's
start-up: Git, the transcript and the web client are only touched in the
background process. The hub adds turns, a running clock for the current turn,
the last turn's length and an hour-long activity strip.

| Hook event | Shown as |
|---|---|
| SessionStart | Idle |
| UserPromptSubmit, PostToolUse | Working |
| Notification (permission prompt), PermissionRequest, the AskUserQuestion tool | Needs you |
| Stop | Finished (until the next prompt) |
| Stop, while a command the agent started in the background still runs (Claude Code) | Background, then Finished once those commands exit, unless the agent picks up again first |
| SessionEnd | Ended |

For Codex, the hook runs on SessionStart, UserPromptSubmit,
PermissionRequest, PostToolUse and Stop.

When the hub cannot be reached, the report is marked unsent in the hook's
cache (`~/.cache/labmon-agent-state`). The background process tries again for
up to an hour, and the next hook call sends the current state (a refusal such
as 403 or 404 is not tried again). Each
report carries the event's time and its number in the session (`at`, `seq`),
and the hub ignores a report older than the last one it applied, so a late
report cannot bring back a stale **Needs you** card. A hub too old to know
these fields gets the report without them.

Hovering a stretch of the strip shows what happened in it: the turn, when and
for how long, the tool calls made and the tools seen, the question or the last
message. Clicking a card opens a panel with everything the agent reported and
its history of state changes. The page shows the agents heard from in the last
1 h, 6 h (the default), 12 h, 24 h or 3 days, chosen on the page and saved in
the browser.

Set `LABMON_HOST_NAMES` (for example `ms1`) to name the machine on the page;
otherwise its host name is used. To try the hook by hand (`--foreground`
reports before it returns and prints any error):

```sh
echo '{"hook_event_name": "UserPromptSubmit", "session_id": "test", "cwd": "'$PWD'"}' | \
  python3 labmon_agent_state.py --tool claude --url http://hub.<tailnet>:8187/mcp --foreground
```

**Phone alerts.** Two alert rules (Settings → Alert rules) cover agents: an
agent has waited for you for 3 minutes (on by default), and an agent finished
its turn (off by default). They go to your alert targets but stay out of the
activity feed, and nothing is sent when you answer.
