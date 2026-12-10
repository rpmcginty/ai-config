#!/bin/bash
# Install (or remove) the weeknight launchd job for the workstreams skill on this Mac.
# Usage: install-launchd.sh [--hour 23] [--minute 0] [--dry-run] | --uninstall
# --dry-run prints the plist instead of installing it.
# The merge host defaults to 23:30 instead of 23:00, so iCloud has time to bring over the other hosts' files.
# launchd jobs do not inherit your shell's environment, so any of these that are set now are written
# into the job: AGENT_THREADS_HOME, AGENT_THREADS_HOST, CLAUDE_CONFIG_DIR, XDG_CONFIG_HOME.
set -euo pipefail

LABEL=local.workstreams.nightly
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG="$HOME/Library/Logs/workstreams-nightly.log"
HOUR=23
MINUTE=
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

# Point launchd at this skill inside the registered ai-config checkout. Not the ~/.claude/skills link:
# `bin/sync` removes it if the skill is set back to draft or deprecated. Not this script's own folder either:
# a worktree can vanish.
SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
REPO_HOME="${AI_CONFIG_HOME:-$(head -1 "${XDG_CONFIG_HOME:-$HOME/.config}/ai-config/home" 2>/dev/null || true)}"
TOP="$(git -C "$SELF_DIR" rev-parse --show-toplevel 2>/dev/null || true)"
[[ -n "$REPO_HOME" && -n "$TOP" ]] || { echo "cannot find the ai-config checkout; run its bin/sync once, or set AI_CONFIG_HOME" >&2; exit 1; }
NIGHTLY="$REPO_HOME/${SELF_DIR#"$TOP"/}/nightly.sh"
if [[ ! -f "$NIGHTLY" ]]; then
    echo "not found: $NIGHTLY" >&2
    echo "The skill is not in the registered checkout ($REPO_HOME) yet: merge it, or check out its branch there." >&2
    exit 1
fi

CLAUDE_BIN="$(command -v claude || true)"
[[ -n "$CLAUDE_BIN" ]] || { echo "claude not found on PATH" >&2; exit 1; }
PATH_FOR_JOB="$(dirname "$CLAUDE_BIN"):$(dirname "$(command -v gh || echo /opt/homebrew/bin/gh)"):/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"

if [[ -z "$MINUTE" ]]; then
    ws_py="$(dirname "$NIGHTLY")/ws.py"
    if [[ "$(python3 -I "$ws_py" host)" == "$(python3 -I "$ws_py" merge-host 2>/dev/null)" ]]; then
        MINUTE=30
    else
        MINUTE=0
    fi
fi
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
