#!/bin/sh
# Install the LabMon hub as a background service for the current user:
# a systemd user unit on Linux, a LaunchAgent on macOS.
# Safe to re-run: existing config and registry files are never overwritten.
#
#   deploy/install-hub.sh                  on Tailscale (recommended): the config comes from `tailscale status`
#   deploy/install-hub.sh --owner LOGIN    the same on a tagged machine, naming who may change LabMon
#   deploy/install-hub.sh --no-tailscale   without Tailscale: the hub listens on 127.0.0.1 only and you open
#                                          it through an SSH tunnel; add machines with node_enroll.py ssh-add
set -eu

LABMON_DIR=$(cd "$(dirname "$0")/.." && pwd)
CONFIG_DIR="$HOME/.config/labmon"
STATE_DIR="$HOME/.local/state/labmon"

fail() { echo "install-hub: $*" >&2; exit 1; }

owner=""
no_tailscale=0
while [ $# -gt 0 ]; do
  case "$1" in
    --owner) [ $# -ge 2 ] || fail "--owner needs the Tailscale login allowed to change LabMon"; owner=$2; shift 2 ;;
    --owner=*) owner=${1#--owner=}; shift ;;
    --no-tailscale) no_tailscale=1; shift ;;
    -h|--help) sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) fail "unknown option $1 (see --help)" ;;
  esac
done
[ -z "$owner" ] || [ "$no_tailscale" -eq 0 ] || fail "--owner is a Tailscale login, so it does not go with --no-tailscale"

case "$LABMON_DIR$HOME" in
  *[\"\\\|\&\<\>]*) fail "the LabMon and home paths must not contain quotes, backslashes, | & < or >" ;;
esac
PYTHON=$(command -v python3) || fail "python3 (3.9+) is required"
# On a Mac without the Command Line Tools, /usr/bin/python3 is only a stub that offers to install them.
"$PYTHON" -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null ||
  fail "$PYTHON is missing or older than 3.9; install Python 3.9+ (on a Mac: xcode-select --install, or Homebrew's python) and run this again"

umask 077
mkdir -p "$CONFIG_DIR" "$STATE_DIR"
if [ ! -e "$CONFIG_DIR/config.json" ]; then
  set -- init "$CONFIG_DIR/config.json"
  [ -z "$owner" ] || set -- "$@" --owner "$owner"
  [ "$no_tailscale" -eq 0 ] || set -- "$@" --no-tailscale
  status=0
  "$PYTHON" "$LABMON_DIR/scripts/labmon_config.py" "$@" || status=$?
  case $status in
    0) ;;
    3) fail "run this again as: deploy/install-hub.sh --owner you@example.com (the Tailscale login allowed to change LabMon)" ;;
    *) fail "LabMon runs best on Tailscale: install it (https://tailscale.com/download), log in, and run this again.
  To run the hub without Tailscale instead (on 127.0.0.1, opened through an SSH tunnel): deploy/install-hub.sh --no-tailscale" ;;
  esac
elif [ -n "$owner" ] || [ "$no_tailscale" -eq 1 ]; then
  echo "install-hub: $CONFIG_DIR/config.json exists, so --owner and --no-tailscale change nothing; edit the config instead." >&2
fi
[ -e "$CONFIG_DIR/nodes.json" ] || cp "$LABMON_DIR/config/nodes.example.json" "$CONFIG_DIR/nodes.json"

mkdir -p "$HOME/.local/bin"
ln -sf "$LABMON_DIR/bin/labmon" "$HOME/.local/bin/labmon"
echo "Linked the labmon command into ~/.local/bin (make sure it is on your PATH)."

# The hub exits at once on a bad config or a missing Tailscale address, and the service manager then keeps
# retrying; check that it stayed up instead of reporting success.
confirm_running() {
  sleep 5
  if "$@" >/dev/null 2>&1; then
    return 0
  fi
  echo "install-hub: the hub did not stay up. The last lines of its log:" >&2
  show_log >&2 || true
  exit 1
}

install_systemd() {
  command -v systemctl >/dev/null || fail "systemd not found; run scripts/serve.py another way"
  unit_dir="$HOME/.config/systemd/user"
  mkdir -p "$unit_dir"
  sed "s|@LABMON_DIR@|$LABMON_DIR|g" "$LABMON_DIR/deploy/labmon-hub.service" > "$unit_dir/labmon-hub.service"
  chmod 644 "$unit_dir/labmon-hub.service"
  systemctl --user daemon-reload
  systemctl --user enable labmon-hub
  systemctl --user restart labmon-hub
  show_log() { journalctl --user -u labmon-hub -n 8 --no-pager 2>/dev/null || systemctl --user --no-pager status labmon-hub; }
  confirm_running systemctl --user is-active --quiet labmon-hub
  echo "Started labmon-hub (systemctl --user status labmon-hub)."
  echo "To keep the hub running after you log out: loginctl enable-linger \"\$(id -un)\""
  echo "  (if that says Access denied: sudo loginctl enable-linger \"\$(id -un)\")"
}

install_launchd() {
  agent_dir="$HOME/Library/LaunchAgents"
  plist="$agent_dir/local.labmon.hub.plist"
  log="$HOME/Library/Logs/labmon-hub.log"
  mkdir -p "$agent_dir" "$HOME/Library/Logs"
  sed -e "s|@PYTHON@|$PYTHON|g" -e "s|@LABMON_DIR@|$LABMON_DIR|g" \
      -e "s|@CONFIG@|$CONFIG_DIR/config.json|g" -e "s|@LOG@|$log|g" \
      "$LABMON_DIR/deploy/labmon-hub.plist" > "$plist"
  chmod 644 "$plist"
  plutil -lint "$plist" >/dev/null || fail "generated $plist is not a valid property list"
  launchctl bootout "gui/$(id -u)/local.labmon.hub" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$plist"
  show_log() { tail -n 8 "$log"; }
  hub_running() { launchctl print "gui/$(id -u)/local.labmon.hub" | grep -q "state = running"; }
  confirm_running hub_running
  echo "Started local.labmon.hub; log: ~/Library/Logs/labmon-hub.log"
  echo "The hub runs while you are logged in on this Mac."
}

case "$(uname -s)" in
  Linux) install_systemd ;;
  Darwin) install_launchd ;;
  *) fail "unsupported system $(uname -s); run scripts/serve.py another way" ;;
esac

"$PYTHON" "$LABMON_DIR/scripts/labmon_config.py" where "$CONFIG_DIR/config.json"
echo "Next: add a node with scripts/node_enroll.py (see the README), or try 'labmon demo' first."
