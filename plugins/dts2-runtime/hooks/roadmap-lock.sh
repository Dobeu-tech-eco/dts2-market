#!/usr/bin/env bash
# UserPromptSubmit: when the owner types a lock (`lock roadmap <key>`, or a short message in their own words such as "lock it in"
# while the roadmap waits for approval) or `/dts2:fullauto`, record the approval. Text Claude Code marks as machine-made is dropped first. The model never writes the approvals file itself (G-63). Prints one confirmation line as context. Never blocks a prompt.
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
# Every lock says "lock" or "approve" and full auto is one exact command, so any other prompt ends here without starting python3.
FULL_AUTO_TYPED=false
FULL_AUTO_PROMPT='"[[:space:]]*/[Dd][Tt][Ss]2:[Ff][Uu][Ll][Ll][Aa][Uu][Tt][Oo]'
[[ "$HOOK_INPUT" =~ $FULL_AUTO_PROMPT ]] && FULL_AUTO_TYPED=true
[[ "$FULL_AUTO_TYPED" == true || "$HOOK_INPUT" == *[Ll][Oo][Cc][Kk]* || "$HOOK_INPUT" == *[Aa][Pp][Pp][Rr][Oo][Vv]* ]] || exit 0
# A lock needs a roadmap. Go to the project that has one: the session's project first, then the folder the session is in now, each
# seen from its git root. Being set up is not asked for: setup writes the roadmap, and the owner may lock it, before its config.
enter_roadmap() {
  local start
  for start in "${CLAUDE_PROJECT_DIR:-$HOOK_CWD}" "$HOOK_CWD"; do
    cd -- "$start" 2>/dev/null || continue
    enter_project
    if [[ -n "$GIT_TOP" && -f "$GIT_TOP/.harness/end-state.md" ]]; then cd -- "$GIT_TOP" 2>/dev/null || continue; fi
    [[ -f ".harness/end-state.md" ]] && return 0
  done
  return 1
}
# Full auto needs a repo that was set up: the session's project first, then the folder the session is in now.
enter_set_up() {
  local start
  for start in "${CLAUDE_PROJECT_DIR:-$HOOK_CWD}" "$HOOK_CWD"; do
    cd -- "$start" 2>/dev/null || continue
    enter_project
    opted_in "$PWD" && return 0
  done
  return 1
}
if [[ "$FULL_AUTO_TYPED" == true ]]; then enter_set_up || exit 0; else enter_roadmap || exit 0; fi
[[ "$(setting enabled true)" == "true" ]] || exit 0
# This event also fires on turns nobody typed (a finished background task, a message from another session): those never lock.
HOOK_INPUT="$(printf '%s' "$HOOK_INPUT" | python3 -I "${PLUGIN_ROOT}/scripts/hook_util.py" typed-prompt 2>/dev/null)"
[[ -n "$HOOK_INPUT" ]] || exit 0
printf '%s' "$HOOK_INPUT" | timeout "$LOCK_TIMEOUT_SECONDS" python3 -I "${PLUGIN_ROOT}/scripts/approvals.py" --repo "$PWD" grant-from-prompt 2>/dev/null
exit 0
