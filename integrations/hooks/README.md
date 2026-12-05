# Session-start hook: shared project context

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
