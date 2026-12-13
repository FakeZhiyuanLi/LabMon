#!/usr/bin/env python3
"""Agent hook: tell the LabMon hub what this coding agent is doing, for its Agents page.

Claude Code and Codex run this on their hook events. It maps each event to a state and sends it to
the hub's agent_report tool:

  session starts          -> idle        user sends a prompt     -> working
  a tool ran              -> working     permission prompt       -> needs you
  the agent asks a question -> needs you turn finished           -> finished
  session ends            -> ended       turn finished, but a background command still runs -> background

A Claude Code turn can end while a command it started in the background still runs (and the agent
picks up again when it finishes). At Stop the hook looks for those: Bash shells that are children of
this session's Claude Code process. If there are any it reports background, then a background
process watches them and reports finished once they have all exited, unless the agent did something
new first.

Only the state, one short line (the question, the permission asked for, or the first line of the
agent's last message) and a few numbers are sent, never the conversation: the model, Git branch and
number of changed files, the context size, tokens used, tool calls so far and the last tool's name.
While the agent works, tool calls are counted locally (~/.cache/labmon-agent-state) and sent at most
every 15 seconds. The report goes out from a background process, so the agent never waits for the
hub; problems are silent.

    labmon_agent_state.py --tool claude --url http://hub.<tailnet>:8187/mcp
    labmon_agent_state.py --tool codex  --url http://hub.<tailnet>:8187/mcp

$LABMON_MCP_URL can replace --url. $LABMON_HOST_NAMES (comma-separated) names this machine: the first
name is shown on the page (for example ms1 instead of the macOS computer name). Standard library only.
"""
from __future__ import annotations

# Only light modules here: this runs on every tool call, so the quick path must start fast. Everything
# else (Git, the transcript, the web client) is imported in the background process that reports.
import json
import os
import sys
import time

CACHE = os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache"), "labmon-agent-state")
TIMEOUT_SECONDS = 5
HEARTBEAT_SECONDS = 15  # while working, tool counts reach the hub at most this often
WATCH_SECONDS = 15      # how often a background command is looked at
WATCH_GRACE_SECONDS = 20  # after the last one exits, time for the agent to pick up again before "finished"
WATCH_LIMIT_SECONDS = 24 * 3600
SHELL_MARK = "shell-snapshots"  # in the command line of every Bash shell Claude Code starts
TAIL_BYTES = 400_000
SAFE_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._:@-")


def safe_id(value):
    return "".join(c if c in SAFE_CHARS else "-" for c in str(value or ""))[:128]


def host_names():
    import re
    import socket
    names = [n.strip() for n in os.environ.get("LABMON_HOST_NAMES", "").split(",") if n.strip()]
    names.append(socket.gethostname().split(".")[0])
    return [re.sub(r"[^A-Za-z0-9._-]", "-", n)[:64] for n in dict.fromkeys(names)]


def first_line(text, limit=200):
    import re
    for line in str(text or "").splitlines():
        line = re.sub(r"^[#>*\-\s`]+", "", line).replace("**", "").replace("`", "").strip()
        if line:
            return line if len(line) <= limit else line[: limit - 1].rstrip() + "…"
    return ""


def last_message(event):
    """The agent's last words for a finished turn: from the hook input, else the end of its transcript."""
    for key in ("last_assistant_message", "lastAssistantMessage", "last-assistant-message"):
        if isinstance(event.get(key), str) and event[key].strip():
            return first_line(event[key])
    path = event.get("transcript_path")
    if not isinstance(path, str) or not os.path.isfile(path):
        return ""
    try:
        with open(path, "rb") as handle:
            handle.seek(max(0, os.path.getsize(path) - 200_000))
            lines = handle.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return ""
    for raw in reversed(lines):
        try:
            item = json.loads(raw)
        except ValueError:
            continue
        message = item.get("message") if isinstance(item.get("message"), dict) else item.get("payload") if isinstance(item.get("payload"), dict) else item
        if not isinstance(message, dict) or message.get("role", item.get("type")) not in ("assistant",):
            continue
        content = message.get("content")
        texts = [content] if isinstance(content, str) else [c.get("text", "") for c in content or [] if isinstance(c, dict) and c.get("type") in ("text", "output_text")]
        text = first_line("\n".join(t for t in texts if t))
        if text:
            return text
    return ""


def transcript_stats(path):
    """Model, effort, branch and token numbers from the end of a Claude Code or Codex transcript."""
    stats = {}
    if not isinstance(path, str) or not os.path.isfile(path):
        return stats
    try:
        with open(path, "rb") as handle:
            handle.seek(max(0, os.path.getsize(path) - TAIL_BYTES))
            lines = handle.read().decode("utf-8", "replace").splitlines()[1:]
    except OSError:
        return stats
    for raw in reversed(lines):
        try:
            item = json.loads(raw)
        except ValueError:
            continue
        payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
        message = item.get("message") if isinstance(item.get("message"), dict) else {}
        if item.get("type") == "assistant" and message.get("usage") and "contextTokens" not in stats:  # Claude Code
            usage = message["usage"]
            stats["contextTokens"] = sum(int(usage.get(k) or 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
            stats.setdefault("model", message.get("model"))
            stats.setdefault("effort", item.get("effort") if isinstance(item.get("effort"), str) else None)
            stats.setdefault("branch", item.get("gitBranch"))
        elif payload.get("type") == "token_count" and isinstance(payload.get("info"), dict) and "contextTokens" not in stats:  # Codex
            info = payload["info"]
            last, total = info.get("last_token_usage") or {}, info.get("total_token_usage") or {}
            stats["contextTokens"] = int(last.get("input_tokens") or 0) + int(last.get("output_tokens") or 0)
            stats["contextWindow"] = info.get("model_context_window")
            stats["tokensUsed"] = total.get("total_tokens")
        elif item.get("type") == "turn_context" and "model" not in stats:
            stats["model"] = payload.get("model")
            stats["effort"] = payload.get("effort") or payload.get("reasoning_effort")
        if "contextTokens" in stats and stats.get("model"):
            break
    return {k: v for k, v in stats.items() if v not in (None, "")}


def classify(event):
    """(state event, detail) for a hook event, or None when it changes nothing worth showing."""
    name = str(event.get("hook_event_name") or "")
    if event.get("agent_id") or name in ("SubagentStart", "SubagentStop", "PreCompact"):
        return None  # a subagent's events are not the session's
    tool = str(event.get("tool_name") or "")
    if name == "SessionStart":
        return None if event.get("source") == "compact" else ("session_start", "")
    if name == "UserPromptSubmit":
        return ("prompt", "")
    if name == "PreToolUse":
        if tool == "AskUserQuestion":
            questions = (event.get("tool_input") or {}).get("questions") or [{}]
            return ("question", first_line(questions[0].get("question", "") if isinstance(questions[0], dict) else ""))
        return None
    if name in ("PostToolUse", "PostToolUseFailure"):
        return ("tool", "")
    if name == "PermissionRequest":
        return ("permission", first_line(f"Permission to use {tool}" if tool else "Permission requested"))
    if name == "Notification":
        kind, message = str(event.get("notification_type") or ""), str(event.get("message") or "")
        if kind == "permission_prompt" or (not kind and "permission" in message.lower()):
            return ("permission", first_line(message))
        if kind == "elicitation_dialog":
            return ("question", first_line(message))
        return None  # "waiting for your input" comes after Stop, which already said finished
    if name == "Stop":
        if event.get("stop_hook_active"):
            return None
        given = event.get("last_assistant_message")
        return ("stop", first_line(given) if isinstance(given, str) else "")  # else read from the transcript, in the background
    if name == "SessionEnd":
        return ("session_end", "")
    return None


def find_background_shells(table, start):
    """Bash tool shells under the agent process that ran this hook: ``table`` is (pid, ppid, command) rows, ``start`` the hook's parent."""
    parent = {pid: ppid for pid, ppid, _ in table}
    mine, pid = set(), start
    while pid and pid not in mine and pid != 1:  # the hook's own ancestors, up to the agent and beyond
        mine.add(pid)
        pid = parent.get(pid)
    return sorted(pid for pid, ppid, command in table if SHELL_MARK in command and ppid in mine and pid not in mine)


def background_shells(start):
    """Running Bash shells of this Claude Code session, at the end of a turn. Empty when ps is unavailable."""
    import subprocess
    try:
        out = subprocess.run(["ps", "-axo", "pid=,ppid=,command="], capture_output=True, text=True, timeout=2).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    table = []
    for line in out.splitlines():
        parts = line.split(None, 2)
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            table.append((int(parts[0]), int(parts[1]), parts[2] if len(parts) > 2 else ""))
    return find_background_shells(table, start)


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True  # it exists, owned by someone else
    return True


def watch(args, event, detail, session, memory, shells, cache, clock=time.time, sleep=time.sleep):
    """After a background report: once the shells have exited and the agent did nothing new, report finished."""
    began, mark = clock(), memory.get("sent")

    def unchanged():
        try:
            with open(cache, encoding="utf-8") as handle:
                now = json.load(handle)
        except (OSError, ValueError):
            return False
        return isinstance(now, dict) and now.get("state") == "background" and now.get("sent") == mark

    while any(alive(pid) for pid in shells):
        if clock() - began > WATCH_LIMIT_SECONDS or not unchanged():
            return False
        sleep(WATCH_SECONDS)
    sleep(WATCH_GRACE_SECONDS)
    if not unchanged():
        return False
    memory.update(state="finished", sent=clock())
    memory.pop("background", None)
    try:
        with open(cache, "w", encoding="utf-8") as handle:
            json.dump(memory, handle)
    except OSError:
        pass
    report(args, event, "stop", detail, session, memory)
    return True


def git(folder, *args):
    import subprocess
    try:
        out = subprocess.run(["git", "-C", folder, *args], capture_output=True, text=True, timeout=2)
        return out.stdout.strip() if out.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def send(url, arguments):
    import urllib.request
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": "agent_report", "arguments": arguments}}).encode()
    request = urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": "application/json", "Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-06-18",
        **({"Authorization": "Bearer " + os.environ["LABMON_TOKEN"].strip()} if os.environ.get("LABMON_TOKEN") else {})})
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        response.read(65536)


def parse_args(argv):
    """--tool, --url and --foreground, without argparse: it costs time on every tool call."""
    args = {"tool": "claude", "url": os.environ.get("LABMON_MCP_URL", ""), "foreground": False}
    items = list(argv)
    if any(a in ("-h", "--help") for a in items):
        print(__doc__)
        raise SystemExit(0)
    while items:
        item = items.pop(0)
        if item == "--foreground":
            args["foreground"] = True
        elif item in ("--tool", "--url") and items:
            args[item[2:]] = items.pop(0)
        elif item.startswith(("--tool=", "--url=")):
            key, _, value = item[2:].partition("=")
            args[key] = value
    if args["tool"] not in ("claude", "codex", "other"):
        args["tool"] = "other"
    return args


def build(args, event, kind, detail, session, memory):
    """The agent_report arguments: Git, the transcript's numbers and the project hints. Runs in the background."""
    import re
    names = host_names()
    if kind in ("stop", "background") and not detail:
        detail = last_message(event)
    arguments = {"event": kind, "tool": args["tool"], "host": names[0], "session": session, "detail": detail}
    stats = transcript_stats(event.get("transcript_path"))
    if event.get("model") and isinstance(event.get("model"), str):
        stats.setdefault("model", event["model"])
    stats.update({k: memory[k] for k in ("tools", "lastTool") if memory.get(k) is not None})
    if kind == "background":
        stats["backgroundTasks"] = len(memory.get("background") or [])
    folder = event.get("cwd") or os.getcwd()
    if kind in ("session_start", "prompt", "stop", "background") and isinstance(folder, str):
        top = git(folder, "rev-parse", "--show-toplevel")
        if top:
            stats.setdefault("branch", git(top, "rev-parse", "--abbrev-ref", "HEAD"))
            changed = git(top, "status", "--porcelain", "--untracked-files=normal")
            stats["changedFiles"] = len([line for line in changed.splitlines() if line.strip()])
        if kind not in ("stop", "background"):
            remote = git(top or folder, "config", "--get", "remote.origin.url")
            arguments.update({"cwd": os.path.realpath(folder), "home": os.path.realpath(os.path.expanduser("~"))})
            if top:
                arguments["repo_root"] = os.path.realpath(top)
            if remote:
                arguments["remote"] = re.sub(r"^([a-z][a-z0-9+.-]*://)[^@/]+@", r"\1", remote, flags=re.I)
    if stats:
        arguments["stats"] = {k: v for k, v in stats.items() if v not in (None, "")}
    return arguments


def report(args, event, kind, detail, session, memory):
    try:
        send(args["url"], build(args, event, kind, detail, session, memory))
    except Exception as error:  # noqa: BLE001 - never disturb the agent
        if args["foreground"]:
            print(f"labmon_agent_state: {error}", file=sys.stderr)


def main(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        raw = sys.stdin.read() if not sys.stdin.isatty() else ""
        event = json.loads(raw) if raw.strip() else {}
    except (ValueError, OSError):
        return 0
    if not isinstance(event, dict):
        return 0
    session = safe_id(event.get("session_id"))
    found = classify(event)
    if not args["url"] or not session or not found:
        return 0
    kind, detail = found
    shells = background_shells(os.getppid()) if kind == "stop" and args["tool"] == "claude" else []
    if shells:
        kind = "background"
    state = {"session_start": "idle", "prompt": "working", "tool": "working", "permission": "needs-you",
             "question": "needs-you", "stop": "finished", "background": "background", "session_end": "ended"}[kind]
    cache = os.path.join(CACHE, f"{args['tool']}-{session}")
    try:
        with open(cache, encoding="utf-8") as handle:
            memory = json.load(handle)
        memory = memory if isinstance(memory, dict) else {}
    except (OSError, ValueError):
        memory = {}
    now = time.time()
    if kind == "tool":
        memory["tools"] = int(memory.get("tools") or 0) + 1
        if event.get("tool_name"):
            memory["lastTool"] = str(event["tool_name"])[:64]
    quiet = kind == "tool" and memory.get("state") == "working" and now - float(memory.get("sent") or 0) < HEARTBEAT_SECONDS
    memory["state"] = state
    if shells:
        memory["background"] = shells
    else:
        memory.pop("background", None)
    if not quiet:
        memory["sent"] = now
    try:
        os.makedirs(CACHE, mode=0o700, exist_ok=True)
        if kind == "session_end":
            if os.path.exists(cache):
                os.unlink(cache)
        else:
            with open(cache, "w", encoding="utf-8") as handle:
                json.dump(memory, handle)
    except OSError:
        pass
    if quiet:
        return 0  # counted; the next heartbeat carries it
    if not args["foreground"] and hasattr(os, "fork"):
        try:
            if os.fork() != 0:
                return 0  # the agent goes on; the child gathers the numbers and reports
            os.setsid()
            # Let go of the hook's pipes, so Claude Code or Codex does not wait for this process.
            devnull = os.open(os.devnull, os.O_RDWR)
            for fd in (0, 1, 2):
                os.dup2(devnull, fd)
        except OSError:
            pass
        else:
            report(args, event, kind, detail, session, memory)
            if shells:
                watch(args, event, detail, session, memory, shells, cache)
            os._exit(0)
    report(args, event, kind, detail, session, memory)
    return 0


if __name__ == "__main__":
    sys.exit(main())
