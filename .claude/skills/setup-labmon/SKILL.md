---
name: setup-labmon
description: Set up, install, update or check LabMon (the self-hosted Tailscale homelab dashboard in this repository) on the user's machines. Use when the user asks to set up LabMon, install the hub, add a node or machine to LabMon, or asks whether their machines are compatible.
---

# Set up LabMon

Follow `SETUP.md` in the repository root, step by step. It is the full
procedure; this skill only points to it.

Start with the compatibility check, which changes nothing:

```sh
python3 scripts/labmon.py setup check --json
```

- `incompatible`: tell the user each blocker and its fix, then stop.
- `compatible_with_warnings`: explain each warning and ask whether to go on.
- `compatible`: ask the questions in the output, then install
  (`deploy/install-hub.sh`).

Rules: never use `sudo` or type passwords yourself (give the user the
command); install nothing on a machine the user did not pick; never print
notification secrets; register a node with `--yes` only after the user
approved its summary; report only what you checked (`labmon status`).
