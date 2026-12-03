# LabMon: notes for coding agents

## If the user asks you to set up, install, update or check LabMon

Follow [SETUP.md](SETUP.md) step by step. Start with:

```sh
python3 scripts/labmon.py setup check --json
```

It tells you whether this machine can be the hub, what is blocking it, which
devices on the tailnet can be monitored, and what to ask the user. Never use
`sudo` yourself, never print secrets, and install nothing on a machine the
user did not pick.

## If the user asks you to change or use a running LabMon

Read [docs/agent-guide.md](docs/agent-guide.md): layout changes are
proposals the user approves, and the MCP tools (`labmon mcp`) read live state.

## If you are changing LabMon's code

- The hub and the node readers use the Python standard library only (3.9+).
  The dashboard is plain ES modules with no build step. Keep it that way.
- Node readers only read: they never start, stop or change anything.
- Tests: `python3 -m unittest discover -s tests` and
  `node --test tests/js/*.test.mjs` (Node 18+). Both must pass.
- `labmon demo` runs a hub with made-up nodes on 127.0.0.1 for trying changes.
- The user guide is in `guide/` (Astro Starlight); see `guide/README.md`.
