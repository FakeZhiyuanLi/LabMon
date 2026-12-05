---
title: Projects and tasks
description: Track what runs where, with tasks, notes, an activity feed, and sunset candidates for things that have gone quiet.
---

LabMon has a small tracker for the things you run: **projects**, their
**tasks** and **notes**, and an **activity** feed. People edit it in the
dashboard; agents edit it with the `labmon` command or MCP tools. Every change
is in the activity feed with who made it.

## Projects

A project has a name, a status, the node it runs on, links (for example its
web address and repository), the services it depends on, a next action and
notes.

![The Projects page: two sunset candidates quiet for 90 days or more, a search box and status filters, then projects grouped by status, each with its node, description, next action, last activity, open tasks and a link](../../../assets/screens/projects.jpg)

Click a project to open its panel: its links, next action, latest handoff,
where the work happens, its catalog cards, open tasks, and notes and history.

![A project's side panel for Family photo backup: its status and node, a link, the next action, the latest handoff from an agent, where the work happens, a catalog card, two open tasks and its notes](../../../assets/screens/project-panel.jpg)

| Status | Meaning |
|---|---|
| `planned` | Not started |
| `active` | Running or being worked on |
| `review` | Waiting for a check |
| `blocked` | Cannot go on; listed under **needs attention** |
| `paused` | Stopped on purpose |
| `done` | Finished |
| `archived` | Retired; kept with its history and can be restored |

When a project link changes, the activity feed lists the added and removed
addresses in full, so a swapped link shows up.

## Tasks

Tasks belong to a project and have a status (`todo`, `in_progress`,
`review`, `done`) and a priority. The **Tasks** page shows a board across
projects; a `task-list` widget shows the most urgent open tasks on any page.
Overdue tasks are listed under needs attention.

## Last activity and sunsetting

LabMon records when each project was last active (changes to it, its tasks and
its notes), and when each service and container first appeared, last changed
state and last ran.

- A project quiet for `quiet_days` (default 30) gets a **Quiet** tag.
- Projects, containers and services quiet for `sunset_days` (default 90) are
  listed as **sunset candidates** on the Projects page, where you can archive a
  project in one click.

LabMon never stops or deletes anything on a node. Change the thresholds on the
**Settings** page; see
[Last activity and sunsetting](/operations/running/#last-activity-and-sunsetting).

## From the command line

On the hub (agents use the same commands, or the matching MCP tools):

```sh
labmon projects
labmon tasks
labmon project add '{"name": "Backups", "node": "nas", "status": "active"}'
labmon project update <id> '{"nextAction": "Rotate the old snapshots"}'
labmon task add '{"projectId": "<id>", "title": "Check retention", "priority": "high"}'
labmon task update <id> '{"status": "done"}'
labmon note add <project-id> "Backup ran 42 min; disk at 62%"
```

Every command prints one JSON document. See [Commands](/reference/commands/).

## Who can edit

With an access policy, only logins with the `write` role can edit projects,
tasks and notes. Without one, anyone on your tailnet can. See the
[security model](/reference/security/).
