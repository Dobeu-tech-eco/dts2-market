#!/usr/bin/env bash
# SessionStart: remind the session which agents are cooling down after a usage limit, and say when the guards cannot run. Never fails the session.
set -uo pipefail
PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:-$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." 2>/dev/null && pwd)}"
[ -n "$PLUGIN_ROOT" ] || exit 0
# shellcheck source-path=SCRIPTDIR source=lib-settings.sh
source "${PLUGIN_ROOT}/hooks/lib-settings.sh"
[[ "$(setting enabled true)" == "true" ]] || exit 0
# Without python3 the merge guard and the policy gate cannot read a command, so they let everything through. Say so once per session.
warn_guards_off() {
  [[ "$(setting merge_guard true)" == "true" || "$(setting policy_gate true)" == "true" ]] || return 0
  local input="" text="dts2: Python 3 was not found, so the merge guard and the policy gate are off in this session: pushes and merges are not checked. Install Python 3 and restart the session to turn them on."
  [[ -t 0 ]] || read -r -t 1 -d '' input || true
  [[ "$input" =~ \"source\"[[:space:]]*:[[:space:]]*\"compact\" ]] && return 0
  printf '{"systemMessage": "%s", "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "%s"}}\n' "$text" "$text"
}
if ! command -v python3 >/dev/null 2>&1; then
  warn_guards_off
  exit 0
fi
timeout 4 python3 -I "${PLUGIN_ROOT}/scripts/cooldowns.py" session-note 2>/dev/null || true
exit 0
