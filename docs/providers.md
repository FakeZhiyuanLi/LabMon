# Connecting your agent

LabMon works with any agent that can run a shell command or speak MCP. Pick
one of two connections:

| Connection | Use it when | Address |
|---|---|---|
| **SSH (stdio)** | The agent's machine can SSH to the hub without a prompt. | the command `ssh hub labmon mcp` |
| **Tailnet HTTP** | The hub config has an `access` policy, and the agent runs on a tailnet device. | `http://hub.<tailnet>:8187/mcp` |

Below, replace `hub` with your hub's SSH alias or Tailscale name, and
`<tailnet>` with your MagicDNS suffix. Over HTTP, each change is recorded
under the Tailscale login of the device the agent runs on, and the agent gets
the role that the access policy gives that login (see
[Remote MCP inside your tailnet](agent-guide.md#remote-mcp-inside-your-tailnet)).

**Check SSH first.** From the machine where the agent runs, this must print
JSON without asking for anything:

```sh
ssh hub labmon status
```

If it says `command not found`, `~/.local/bin` is not on the hub's PATH for
non-interactive SSH. Use the full path in every command below, for example
`ssh hub ~/LabMon/bin/labmon mcp`.

Then give the agent LabMon's workflow, so that it proposes changes, shares
the preview link and waits for your approval. For Claude Code, install the
skill. For the other clients, paste [integrations/instructions.md](../integrations/instructions.md)
into the client's instructions file.

> [!NOTE]
> Client config formats change between releases. If a field name below is
> rejected, check your client's MCP documentation; the command or URL stays
> the same.

## Claude Code

Over SSH:

```sh
claude mcp add --scope user labmon -- ssh hub labmon mcp
```

Or over tailnet HTTP:

```sh
claude mcp add --scope user --transport http labmon \
  http://hub.<tailnet>:8187/mcp
```

Then install the skill. Run this in a LabMon clone on the agent's machine:

```sh
cp -r integrations/claude-code/skills/labmon ~/.claude/skills/labmon
```

Without a clone there, copy it from the hub:

```sh
scp -r hub:LabMon/integrations/claude-code/skills/labmon ~/.claude/skills/
```

## Codex CLI

`~/.codex/config.toml`:

```toml
[mcp_servers.labmon]
command = "ssh"
args = ["hub", "labmon", "mcp"]
```

Instructions: paste `integrations/instructions.md` into `AGENTS.md`, either
`~/.codex/AGENTS.md` or the project's own `AGENTS.md`.

## Gemini CLI

`~/.gemini/settings.json`:

```json
{"mcpServers": {"labmon": {"command": "ssh", "args": ["hub", "labmon", "mcp"]}}}
```

For tailnet HTTP, use `{"httpUrl": "http://hub.<tailnet>:8187/mcp"}` as the
server entry instead. Instructions go in `GEMINI.md`.

## Cursor

`~/.cursor/mcp.json` (or `.cursor/mcp.json` in a project):

```json
{"mcpServers": {"labmon": {"url": "http://hub.<tailnet>:8187/mcp"}}}
```

or, over SSH, `{"command": "ssh", "args": ["hub", "labmon", "mcp"]}`.
Instructions go in a Cursor rule (`.cursor/rules/labmon.mdc`).

## VS Code (GitHub Copilot agent mode)

`.vscode/mcp.json`:

```json
{"servers": {"labmon": {"type": "http", "url": "http://hub.<tailnet>:8187/mcp"}}}
```

or `{"type": "stdio", "command": "ssh", "args": ["hub", "labmon", "mcp"]}`.
Instructions go in `.github/copilot-instructions.md`.

## DeepSeek, Qwen and other models through an agent

Models such as DeepSeek reach LabMon through the agent that runs them, for
example Cline, Continue, Roo Code, opencode or Goose. Each of these takes an
MCP server as a command (`ssh hub labmon mcp`) or a URL (the tailnet HTTP
address). Add the instructions file to the agent's rules.

## Agents with only a shell

Any agent that can run commands can use the CLI directly:

```sh
ssh hub labmon describe
ssh hub labmon dashboard get > spec.json
ssh hub labmon --author my-agent dashboard propose - --note "..." < spec.json
```

## Chat apps (ChatGPT, Claude.ai, Grok and others)

Chat apps connect to MCP servers from their companies' clouds, not from your
devices. They need LabMon's **public endpoint**, which is off by default and
is limited to reading and proposing. A chat app can never apply, roll back or
edit projects and tasks; you apply its proposals yourself.

1. Add the endpoint to the hub config, then restart the hub:

   ```json
   "public_mcp": {"base_url": "https://hub.<tailnet>.ts.net", "port": 8188}
   ```

   The hub then also listens on `127.0.0.1:8188`. That listener serves only
   OAuth and `/mcp`, never the dashboard or its API.
2. Expose that port to the internet with Tailscale Funnel, on the hub:

   ```sh
   tailscale funnel --bg 8188
   ```

   This makes `https://hub.<tailnet>.ts.net` public. Turn it off again with
   `tailscale funnel --bg 8188 off` (or `tailscale funnel reset`).
3. In the chat app, add a custom connector (MCP server) with the URL
   `https://hub.<tailnet>.ts.net/mcp`. The app registers itself and opens
   LabMon's authorization page, which shows a code.
4. Approve it on the hub:

   ```sh
   labmon connect approve ABCD-EFGH
   ```

   The page continues by itself. Deny a request with
   `labmon connect deny <code>`. List connected apps with
   `labmon connect list`, and disconnect one with
   `labmon connect revoke <client-id>`.

Approval is deliberately not an MCP tool, so no agent can approve its own
access. Preview links in the app's proposals point to your tailnet dashboard,
so open them from one of your tailnet devices.

Without the public endpoint, you can still use a chat app by hand: paste the
output of `labmon describe` and `labmon dashboard get` into the chat, ask for
a new spec, then run `labmon dashboard propose` with the reply yourself.
