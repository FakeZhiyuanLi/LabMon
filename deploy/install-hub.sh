#!/bin/sh
# Install the LabMon hub as a background service for the current user:
# a systemd user unit on Linux, a LaunchAgent on macOS.
# Safe to re-run: existing config and registry files are never overwritten.
set -eu

LABMON_DIR=$(cd "$(dirname "$0")/.." && pwd)
CONFIG_DIR="$HOME/.config/labmon"
STATE_DIR="$HOME/.local/state/labmon"

fail() { echo "install-hub: $*" >&2; exit 1; }

case "$LABMON_DIR$HOME" in
  *[\"\\\|\&\<\>]*) fail "the LabMon and home paths must not contain quotes, backslashes, | & < or >" ;;
esac
PYTHON=$(command -v python3) || fail "python3 (3.9+) is required"

umask 077
mkdir -p "$CONFIG_DIR" "$STATE_DIR"
fresh_config=0
if [ ! -e "$CONFIG_DIR/config.json" ]; then
  # Fill the config from `tailscale status`; fall back to the example when that is not possible.
  if ! "$PYTHON" "$LABMON_DIR/scripts/labmon_config.py" init "$CONFIG_DIR/config.json"; then
    cp "$LABMON_DIR/config/labmon.example.json" "$CONFIG_DIR/config.json"
    fresh_config=1
  fi
fi
[ -e "$CONFIG_DIR/nodes.json" ] || cp "$LABMON_DIR/config/nodes.example.json" "$CONFIG_DIR/nodes.json"

mkdir -p "$HOME/.local/bin"
ln -sf "$LABMON_DIR/bin/labmon" "$HOME/.local/bin/labmon"
echo "Linked the labmon command into ~/.local/bin (make sure it is on your PATH)."

install_systemd() {
  command -v systemctl >/dev/null || fail "systemd not found; run scripts/serve.py another way"
  unit_dir="$HOME/.config/systemd/user"
  mkdir -p "$unit_dir"
  sed "s|@LABMON_DIR@|$LABMON_DIR|g" "$LABMON_DIR/deploy/labmon-hub.service" > "$unit_dir/labmon-hub.service"
  chmod 644 "$unit_dir/labmon-hub.service"
  systemctl --user daemon-reload
  start="systemctl --user enable --now labmon-hub"
  if [ "$fresh_config" -eq 0 ]; then
    $start
    systemctl --user --no-pager status labmon-hub | head -n 5
  fi
  echo "To keep the hub running after you log out: loginctl enable-linger \"\$(id -un)\""
}

install_launchd() {
  agent_dir="$HOME/Library/LaunchAgents"
  plist="$agent_dir/local.labmon.hub.plist"
  mkdir -p "$agent_dir" "$HOME/Library/Logs"
  sed -e "s|@PYTHON@|$PYTHON|g" -e "s|@LABMON_DIR@|$LABMON_DIR|g" \
      -e "s|@CONFIG@|$CONFIG_DIR/config.json|g" -e "s|@LOG@|$HOME/Library/Logs/labmon-hub.log|g" \
      "$LABMON_DIR/deploy/labmon-hub.plist" > "$plist"
  chmod 644 "$plist"
  plutil -lint "$plist" >/dev/null || fail "generated $plist is not a valid property list"
  start="launchctl bootstrap gui/$(id -u) $plist"
  if [ "$fresh_config" -eq 0 ]; then
    launchctl bootout "gui/$(id -u)/local.labmon.hub" 2>/dev/null || true
    $start
    echo "Started local.labmon.hub; log: ~/Library/Logs/labmon-hub.log"
  fi
  echo "The hub runs while you are logged in on this Mac."
}

case "$(uname -s)" in
  Linux) install_systemd ;;
  Darwin) install_launchd ;;
  *) fail "unsupported system $(uname -s); run scripts/serve.py another way" ;;
esac

if [ "$fresh_config" -eq 1 ]; then
  echo "Created $CONFIG_DIR/config.json from the example."
  echo "Edit tailnet_domain, hub_node and node_user, then start the hub:"
  echo "  $start"
else
  echo "Next: add a node with scripts/node_enroll.py (see the README), or try 'labmon demo' first."
fi
