---
title: Watch your coding agents
description: The Agents page shows what each Claude Code or Codex session on your machines is doing, and how often it updates.
---

The **Agents** page lists every Claude Code and Codex session that reports to
the hub, so you can see at a glance which agents need you, which are working
and which finished. Leave its wall view (`#agents/wall`) open on a spare
monitor.

![The Agents page in the demo: tiles for 3 agents working, 1 needing you, 1 finished and 35 turns, then the Working group with three cards (one of them in the background) and the Needs you group; each card has a status, a running clock, the project, branch, machine and folder, an activity strip and its model, turns, tools and context](../../../assets/screens/agents.jpg)

Each agent reports through its own hooks. To set them up, run
`python3 scripts/labmon.py hooks install --claude --codex --url http://hub.<tailnet>:8187/mcp`
in a LabMon checkout on the machine where the agent runs (`labmon` itself is
installed only on the hub); see
[Install the agent hooks](/agents/hooks/), which also covers Windows. A
session shows up within a second of its first report.

## What a card shows

| State | Meaning |
|---|---|
| **Working** | The agent is in a turn. The clock shows how long the turn has run. |
| **Background** | The turn ended, but a command the agent started in the background still runs (Claude Code). It becomes Finished when the command exits, or Working when the agent picks up again. |
| **Needs you** | A permission prompt or a question, shown on the card. |
| **Finished** | The turn ended. The card shows the first line of the agent's last message. |
| **Idle**, **Ended** | Waiting for a prompt, or closed. |

Within each group, the most recent change comes first. Each card also shows
the Git branch and changed files, the model and effort, turns, tool calls and
context size.

The strip under the title shows what the agent did, from its first action (or
the start of the window) to now. Hover a stretch to see the turn, when and for
how long, the tool calls made, and the question or last message.

![An agent card that needs you, with the pointer on its activity strip; the hover card reads Working, turn 5, 03:04 to 03:31, 27 minutes, 9 tool calls: Bash, Read](../../../assets/screens/agents-hover-closeup.jpg)

Click a card to open a panel with everything the agent reported and its
history, newest first.

![An agent's side panel: the question it asks, its activity strip, details such as machine, folder, branch, model, context, turns and tool calls, and its history of states, each with its turn, length, tool calls or message and time](../../../assets/screens/agents-panel.jpg)

## How far back it looks

**Last** sets the window: 1 hour, 6 hours (the default), 12 hours, 24 hours or
3 days. The page lists the agents heard from within it, plus any agent that
needs you, however old. The hub keeps three days of history.

## How often it updates

**Updates every** sets how often the page asks the hub for news: 1, 2, 5 (the
default), 10, 15 or 30 seconds. The choice is saved in each browser, and is
also under **Customize**.

| Interval | Good for | Cost |
|---|---|---|
| 1–2 s | A wall monitor on a fast tailnet path | Most requests and redraws |
| 5 s (default) | Most people | Small |
| 10–30 s | Laptops and phones on battery, or many open tabs | Changes show up later |

What a shorter interval buys:

- Running clocks (time this turn, waiting for) tick every second instead of
  jumping.
- A change of state (needs you, finished) shows up sooner: on average after
  half the interval.

What it costs:

- One request per open page per interval: at 1 s, 3,600 an hour for each
  browser tab or monitor that has the page open. Each fetches the agent list
  (about 12 KB, 3 KB compressed) and takes the hub about 2 ms, so the hub
  itself barely notices, but a laptop or phone spends network and battery.
- The page redraws its cards on every update.
- When the hub is slow to reach (a relayed Tailscale path can add a few
  hundred milliseconds), an update can take longer than the interval. The page
  then skips updates rather than stacking them, so it updates as fast as the
  path allows, not faster.

What it does not change:

- Tool counts and the last tool reach the hub at most every 15 seconds,
  whatever the interval. State changes are sent as they happen.
- Updates stop while the tab is hidden and when refresh is paused.
