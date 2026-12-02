#!/bin/sh
# Install the LabMon hub as a systemd user service for the current user.
# Safe to re-run: existing config and registry files are never overwritten.
set -eu

LABMON_DIR=$(cd "$(dirname "$0")/.." && pwd)
CONFIG_DIR="$HOME/.config/labmon"
UNIT_DIR="$HOME/.config/systemd/user"
STATE_DIR="$HOME/.local/state/labmon"

case "$LABMON_DIR" in
  *[\"\\]*) echo "install-hub: the LabMon path must not contain quotes or backslashes" >&2; exit 1 ;;
esac
command -v python3 >/dev/null || { echo "install-hub: python3 (3.9+) is required" >&2; exit 1; }
command -v systemctl >/dev/null || { echo "install-hub: systemd not found; run scripts/serve.py another way" >&2; exit 1; }

umask 077
mkdir -p "$CONFIG_DIR" "$STATE_DIR" "$UNIT_DIR"
fresh_config=0
if [ ! -e "$CONFIG_DIR/config.json" ]; then
  cp "$LABMON_DIR/config/labmon.example.json" "$CONFIG_DIR/config.json"
  fresh_config=1
fi
[ -e "$CONFIG_DIR/nodes.json" ] || cp "$LABMON_DIR/config/nodes.example.json" "$CONFIG_DIR/nodes.json"

sed "s|@LABMON_DIR@|$LABMON_DIR|g" "$LABMON_DIR/deploy/labmon-hub.service" > "$UNIT_DIR/labmon-hub.service"
chmod 644 "$UNIT_DIR/labmon-hub.service"
systemctl --user daemon-reload
mkdir -p "$HOME/.local/bin"
ln -sf "$LABMON_DIR/bin/labmon" "$HOME/.local/bin/labmon"
echo "Linked the labmon command into ~/.local/bin (make sure it is on your PATH)."

if [ "$fresh_config" -eq 1 ]; then
  echo "Created $CONFIG_DIR/config.json from the example."
  echo "Edit tailnet_domain, hub_node and node_user, then start the hub:"
  echo "  systemctl --user enable --now labmon-hub"
else
  systemctl --user enable --now labmon-hub
  systemctl --user --no-pager status labmon-hub | head -n 5
fi
echo "To keep the hub running after you log out: loginctl enable-linger \"\$(id -un)\""
