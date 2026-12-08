#!/bin/bash
# Install (or remove) the weeknight launchd job for the workstreams skill on this Mac.
# Usage: install-launchd.sh [--hour 23] [--minute 0] | --uninstall
set -euo pipefail

LABEL=local.workstreams.nightly
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG="$HOME/Library/Logs/workstreams-nightly.log"
HOUR=23
MINUTE=0

while [[ $# -gt 0 ]]; do
    case "$1" in
        --hour) HOUR="$2"; shift 2 ;;
        --minute) MINUTE="$2"; shift 2 ;;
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

days=""
for d in 1 2 3 4 5; do
    days+="    <dict><key>Weekday</key><integer>$d</integer><key>Hour</key><integer>$HOUR</integer><key>Minute</key><integer>$MINUTE</integer></dict>
"
done

mkdir -p "$(dirname "$PLIST")" "$(dirname "$LOG")"
cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>/bin/bash</string><string>$NIGHTLY</string></array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key><string>$PATH_FOR_JOB</string>
    <key>CLAUDE_BIN</key><string>$CLAUDE_BIN</string>
  </dict>
  <key>StartCalendarInterval</key>
  <array>
$days  </array>
  <key>StandardOutPath</key><string>$LOG</string>
  <key>StandardErrorPath</key><string>$LOG</string>
</dict>
</plist>
EOF

plutil -lint "$PLIST" >/dev/null
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "installed $LABEL: weekdays at $(printf '%02d:%02d' "$HOUR" "$MINUTE"), runs $NIGHTLY"
echo "log: $LOG"
echo "run it now with: launchctl kickstart gui/$(id -u)/$LABEL"
