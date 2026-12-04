# Contributing to LabMon

Thank you for helping. A few things keep LabMon easy to install and safe to
run:

- **Standard library only.** The hub and the node readers use Python 3.9+
  and nothing else. The dashboard is plain ES modules with no build step.
- **Nodes are read-only.** A reader may read files and run fixed status
  commands with fixed arguments, never through a shell, and never starts,
  stops or changes anything.
- **No secrets in output.** Notification targets, tokens and command-line
  arguments never reach the dashboard, logs or the API.
- **Tests pass.** Run both suites before you send a change:

  ```sh
  python3 -m unittest discover -s tests
  node --test tests/js/*.test.mjs
  ```

- **Pins are checked.** The Glances collector is the one thing LabMon installs
  from PyPI. After changing `agent/glances-requirements.in`, and before a
  release, run `python3 scripts/check_pins.py`: it lists pinned versions that
  have a known advisory.
- **Try it.** `python3 scripts/labmon.py demo` runs a hub with made-up nodes
  on 127.0.0.1:8190.
- **Docs.** Update the README, `docs/` and the guide (`guide/`, see its
  README) when behaviour changes, and add a line to `CHANGELOG.md`.

Coding agents: see [AGENTS.md](AGENTS.md).
