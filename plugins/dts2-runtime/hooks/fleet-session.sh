#!/usr/bin/env bash
# SessionStart, UserPromptSubmit, PostToolUse, Stop, SessionEnd: keep this session's fleet registry entry fresh and pick up broadcasts. Never fails a session.
# Usage: fleet-session.sh <event>
set -uo pipefail
PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:-$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." 2>/dev/null && pwd)}"
[ -n "$PLUGIN_ROOT" ] || exit 0
# shellcheck source-path=SCRIPTDIR source=lib-settings.sh
source "${PLUGIN_ROOT}/hooks/lib-settings.sh"
FLEET_TIMEOUT_SECONDS=5
[[ "$(setting enabled true)" == "true" ]] || exit 0
[[ "$(setting fleet true)" == "true" ]] || exit 0
command -v python3 >/dev/null 2>&1 || exit 0
event="${1:-}"
[[ -n "$event" ]] || exit 0
HOOK_INPUT=""
[[ -t 0 ]] || read -r -t 1 -d '' HOOK_INPUT || true
[[ -n "$HOOK_INPUT" ]] || exit 0
# After a tool call there is work only when the heartbeat is a minute old, the session was not marked working, or a broadcast is
# newer than the last one this session read. fleet.py checks the same three things, but only after python has started.
# The seen file is written after the read, so its time says nothing about a broadcast that came in between: its size field does.
all_read() {
  local seen="$1" broadcasts="$2"
  [[ -e "$broadcasts" ]] || return 0
  [[ "$seen" -nt "$broadcasts" && "$(<"$seen")" =~ \"size\":[[:space:]]*([0-9]+) ]] || return 1
  [[ "${BASH_REMATCH[1]}" -eq "$(wc -c <"$broadcasts")" ]]
}
nothing_new() {
  local home="${DTS2_FLEET_HOME:-${DTS2_HOME:-$HOME/.dts2}/fleet}" id entry
  [[ "$HOOK_INPUT" =~ ^\{[[:space:]]*\"session_id\"[[:space:]]*:[[:space:]]*\"([A-Za-z0-9][A-Za-z0-9._-]*)\" ]] || return 1
  id="${BASH_REMATCH[1]}"
  entry="$home/sessions/$id.json"
  [[ -f "$entry" && "$(<"$entry")" == *'"state": "working"'* ]] || return 1
  all_read "$home/delivered/$id.seen.json" "$home/broadcasts.jsonl" || return 1
  [[ -n "$(find "$entry" -mmin -1 2>/dev/null)" ]]
}
if [[ "$event" == "PostToolUse" ]] && nothing_new; then exit 0; fi
# $PPID is Claude or the shell it runs this hook in; fleet.py finds Claude from there. The python child's own parent would be `timeout`.
printf '%s' "$HOOK_INPUT" | timeout "$FLEET_TIMEOUT_SECONDS" python3 -I "${PLUGIN_ROOT}/scripts/fleet.py" hook --event "$event" --pid "$PPID" 2>/dev/null
exit 0
