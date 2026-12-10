#!/bin/bash
# Weeknight job for the workstreams skill, started by launchd (see install-launchd.sh).
# Every host writes its own digest. Only the merge host starts an agent, and only when digests are waiting.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
SKILL_DIR="$(dirname "$HERE")"
ws() { python3 -I "$HERE/ws.py" "$@"; }

echo "== $(date '+%Y-%m-%d %H:%M:%S') nightly on $(ws host)"
ws digest || { echo "digest failed"; exit 1; }

if [[ "$(ws host)" != "$(ws merge-host)" ]]; then
    echo "not the merge host ($(ws merge-host)); done"
    exit 0
fi

# Optional long-lived sign-in for unattended runs, made with `claude setup-token` and stored with:
#   security add-generic-password -a "$USER" -s workstreams-claude-token -w '<token>'
if token=$(security find-generic-password -a "$USER" -s workstreams-claude-token -w 2>/dev/null); then
    export CLAUDE_CODE_OAUTH_TOKEN="$token"
fi

pending=$(ws pending)
if [[ -n "$pending" ]]; then
    threads=$(ws threads-dir)
    cd "$threads" || exit 1
    echo "merging: $(echo "$pending" | wc -l | tr -d ' ') digest(s)"
    # The agent only reads and edits files; this script records the merges it reports.
    out=$("${CLAUDE_BIN:-claude}" -p "This is the unattended nightly run on the merge host. You have no shell, and nobody will read a request for permissions or commands: this script records the merges from your MERGED lines and runs \`ws.py index\` itself.
Read $SKILL_DIR/SKILL.md and do its \"Merge digests\" operation for these digest files:
$pending
Reply with a short summary of what you changed, then the MERGED lines." \
        --add-dir "$SKILL_DIR" \
        --permission-mode dontAsk \
        --allowedTools Read Edit Write Glob Grep) || echo "merge agent exited with an error"
    echo "$out"
    merged=$(printf '%s\n' "$out" | sed -n 's/^MERGED: *//p' | while read -r p; do
        [[ -n "$p" ]] && grep -qxF "$p" <<<"$pending" && echo "$p"; done)
    if [[ -n "$merged" ]]; then
        # shellcheck disable=SC2086  # paths are one per line and contain no spaces under hosts/
        while read -r p; do ws mark-merged "$p"; done <<<"$merged"
        echo "marked merged: $(echo "$merged" | wc -l | tr -d ' ') digest(s)"
    else
        echo "no digests reported merged; they stay pending for the next run"
    fi
else
    echo "no digests waiting"
fi

ws index
