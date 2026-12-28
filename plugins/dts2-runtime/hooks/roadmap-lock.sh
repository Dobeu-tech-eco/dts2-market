#!/usr/bin/env bash
# UserPromptSubmit: when the owner types a lock (`lock roadmap <key>`, or a short message in their own words such as "lock it in"
# while the roadmap waits for approval), record the approval. Text Claude Code marks as machine-made is dropped first. The model never writes the approvals file itself (G-63). Prints one confirmation line as context. Never blocks a prompt.
set -uo pipefail
PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:-$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." 2>/dev/null && pwd)}"
[ -n "$PLUGIN_ROOT" ] || exit 0
# shellcheck source-path=SCRIPTDIR source=lib-settings.sh
source "${PLUGIN_ROOT}/hooks/lib-settings.sh"
LOCK_TIMEOUT_SECONDS=5
command -v python3 >/dev/null 2>&1 || exit 0
HOOK_INPUT=""
[[ -t 0 ]] || read -r -t 1 -d '' HOOK_INPUT || true
[[ -n "$HOOK_INPUT" ]] || exit 0
# Every lock says "lock" or "approve", so any other prompt ends here without starting python3.
[[ "$HOOK_INPUT" == *[Ll][Oo][Cc][Kk]* || "$HOOK_INPUT" == *[Aa][Pp][Pp][Rr][Oo][Vv]* ]] || exit 0
[[ "$(setting enabled true)" == "true" ]] || exit 0
# This event also fires on turns nobody typed (a finished background task, a message from another session): those never lock.
HOOK_INPUT="$(printf '%s' "$HOOK_INPUT" | python3 -I "${PLUGIN_ROOT}/scripts/hook_util.py" typed-prompt 2>/dev/null)"
[[ -n "$HOOK_INPUT" ]] || exit 0
printf '%s' "$HOOK_INPUT" | timeout "$LOCK_TIMEOUT_SECONDS" python3 -I "${PLUGIN_ROOT}/scripts/approvals.py" --repo "${CLAUDE_PROJECT_DIR:-$PWD}" grant-from-prompt 2>/dev/null
exit 0
