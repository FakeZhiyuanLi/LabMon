---
title: Set it up with your agent
description: Clone LabMon, open your coding agent in the folder and say "Set up LabMon". It checks your machines first and asks before it changes anything.
---

The quickest way to install LabMon is to let your coding agent do it. It
works with Claude Code, Codex, Gemini CLI, Cursor and other agents that can
run commands.

## 1. Clone LabMon on the hub

Pick the machine that will run the dashboard: one that is always on, on your
tailnet, with Linux or macOS. A small Linux box or a Raspberry Pi is enough.

```sh
git clone https://github.com/FakeZhiyuanLi/LabMon.git ~/LabMon
cd ~/LabMon
```

The dashboard runs from this folder, so keep it there.

## 2. Ask your agent

Open your agent in that folder and say **"Set up LabMon"**. The repository
tells agents what to do (`AGENTS.md`, `CLAUDE.md` and a Claude Code skill
point to
[SETUP.md](https://github.com/FakeZhiyuanLi/LabMon/blob/main/SETUP.md)).

## What the agent does

1. **Checks first.** It runs `labmon setup check`, which changes nothing. If
   this machine cannot be the hub (for example Windows, Python older than
   3.9, or Tailscale not logged in), it tells you what is in the way and how
   to fix it, and stops.
2. **Asks you.** It lists the devices on your tailnet that LabMon can watch
   (Linux and macOS) and the ones it cannot (phones, Windows, BSD,
   appliances), then asks which to add, whether alerts should go to your
   phone, and who else may see the dashboard.
3. **Installs the hub** with `deploy/install-hub.sh`.
4. **Adds each machine you picked**, one at a time. For each one it shows you
   the verification summary and registers the machine only after you say yes.
   Machines without Tailscale are checked over your SSH access first.
5. **Sets up alerts** if you want them, and sends a test.
6. **Checks that every machine reports**, then tells you the dashboard
   address and anything left for you to do.

## What the agent will not do

- Use `sudo` or type your passwords. When a step needs root (installing
  Python's `venv` package, starting Tailscale), it gives you the command.
- Install anything on a machine you did not pick.
- Show your notification secrets (an ntfy topic or a bot token) in the chat;
  they go only into the config file on the hub.
- Change your Tailscale settings.

## Check a machine yourself

```sh
python3 scripts/labmon.py setup check                # this machine, and your tailnet
python3 scripts/labmon.py setup ssh-check user@host  # a machine without Tailscale
```

Prefer to do it by hand? Follow [Install the hub](/start/install/) and
[Add nodes](/start/add-nodes/).
