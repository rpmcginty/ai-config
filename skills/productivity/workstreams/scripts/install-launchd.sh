#!/bin/bash
# Install (or remove) the weeknight launchd job for the workstreams skill on this Mac.
# Usage: install-launchd.sh [--hour 23] [--minute 0] [--dry-run] | --uninstall
# --dry-run prints the plist instead of installing it.
# launchd jobs do not inherit your shell's environment, so any of these that are set now are written
# into the job: AGENT_THREADS_HOME, AGENT_THREADS_HOST, CLAUDE_CONFIG_DIR, XDG_CONFIG_HOME.
set -euo pipefail

LABEL=local.workstreams.nightly
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG="$HOME/Library/Logs/workstreams-nightly.log"
HOUR=23
MINUTE=0
DRY_RUN=0

xml() { local s=$1; s=${s//&/&amp;}; s=${s//</&lt;}; s=${s//>/&gt;}; printf '%s' "$s"; }

while [[ $# -gt 0 ]]; do
    case "$1" in
        --hour) HOUR="$2"; shift 2 ;;
        --minute) MINUTE="$2"; shift 2 ;;
        --dry-run) DRY_RUN=1; shift ;;
        --uninstall)
            launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
            rm -f "$PLIST"
            echo "removed $LABEL"
            exit 0 ;;
        *) echo "unknown argument: $1" >&2; exit 2 ;;
    esac
done

# Point launchd at the synced skill link, not wherever this script was run from (a worktree can vanish).
NIGHTLY="$HOME/.claude/skills/workstreams/scripts/nightly.sh"
if [[ ! -e "$NIGHTLY" ]]; then
    NIGHTLY="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)/nightly.sh"
    echo "warning: $HOME/.claude/skills/workstreams is not linked yet (draft skills need bin/sync --include-drafts);" >&2
    echo "         using $NIGHTLY instead" >&2
fi

CLAUDE_BIN="$(command -v claude || true)"
[[ -n "$CLAUDE_BIN" ]] || { echo "claude not found on PATH" >&2; exit 1; }
PATH_FOR_JOB="$(dirname "$CLAUDE_BIN"):$(dirname "$(command -v gh || echo /opt/homebrew/bin/gh)"):/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"

[[ "$HOUR" =~ ^[0-9]+$ && "$MINUTE" =~ ^[0-9]+$ ]] || { echo "--hour and --minute must be numbers" >&2; exit 2; }

days=""
for d in 1 2 3 4 5; do
    days+="    <dict><key>Weekday</key><integer>$d</integer><key>Hour</key><integer>$HOUR</integer><key>Minute</key><integer>$MINUTE</integer></dict>
"
done

env_xml="    <key>PATH</key><string>$(xml "$PATH_FOR_JOB")</string>
    <key>CLAUDE_BIN</key><string>$(xml "$CLAUDE_BIN")</string>
"
for var in AGENT_THREADS_HOME AGENT_THREADS_HOST CLAUDE_CONFIG_DIR XDG_CONFIG_HOME; do
    if [[ -n "${!var:-}" ]]; then
        env_xml+="    <key>$var</key><string>$(xml "${!var}")</string>
"
    fi
done

render() {
cat <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>/bin/bash</string><string>$(xml "$NIGHTLY")</string></array>
  <key>EnvironmentVariables</key>
  <dict>
$env_xml  </dict>
  <key>StartCalendarInterval</key>
  <array>
$days  </array>
  <key>StandardOutPath</key><string>$(xml "$LOG")</string>
  <key>StandardErrorPath</key><string>$(xml "$LOG")</string>
</dict>
</plist>
EOF
}

if [[ $DRY_RUN == 1 ]]; then
    render
    exit 0
fi

mkdir -p "$(dirname "$PLIST")" "$(dirname "$LOG")"
render > "$PLIST"
plutil -lint "$PLIST" >/dev/null
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "installed $LABEL: weekdays at $(printf '%02d:%02d' "$HOUR" "$MINUTE"), runs $NIGHTLY"
echo "log: $LOG"
echo "run it now with: launchctl kickstart gui/$(id -u)/$LABEL"
