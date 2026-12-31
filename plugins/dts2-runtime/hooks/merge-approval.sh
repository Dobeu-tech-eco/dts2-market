#!/usr/bin/env bash
# UserPromptSubmit (no argument): when the owner's whole message is a merge approval that names a PR ("merge PR 42"), record it for
# that PR at its current head; a message that holds the merge back removes it. Never blocks a prompt.
# PreToolUse (`plant`): refuse an agent's tool call that would schedule or send such a message, because a prompt that arrives that
# way fires UserPromptSubmit too. A check that crashes or runs out of time refuses the call. Off with `merge_from_chat: false` in the project's .claude/dts2-harness.local.md.
set -uo pipefail
MODE="${1:-grant}"
PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:-$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." 2>/dev/null && pwd)}"
[ -n "$PLUGIN_ROOT" ] || exit 0
PROJECT="${CLAUDE_PROJECT_DIR:-$PWD}"
cd -- "$PROJECT" 2>/dev/null || exit 0
# shellcheck source-path=SCRIPTDIR source=lib-settings.sh
source "${PLUGIN_ROOT}/hooks/lib-settings.sh"
APPROVAL_TIMEOUT_SECONDS=25  # under the 30 seconds hooks.json gives the prompt hook
PLANT_TIMEOUT_SECONDS=8      # under the 10 seconds hooks.json gives the tool hook, so the refusal below still goes out
PLANT_FAILED='{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": "dts2-harness guard: this call mentions a merge and could not be checked, so it is refused. Shorten or flatten it and try again"}}'
APPROVALS_FILE=".claude/settings.local.json"
[[ "$(setting enabled true)" == "true" ]] || exit 0
[[ "$(setting merge_from_chat true)" == "true" ]] || exit 0
command -v python3 >/dev/null 2>&1 || exit 0
HOOK_INPUT=""
[[ -t 0 ]] || HOOK_INPUT="$(cat)"
# The cheap test first: python runs only for text that mentions a merge, or for a prompt while a typed approval could be withdrawn.
shopt -s nocasematch
if [[ "$HOOK_INPUT" != *merg* ]]; then
  [[ "$MODE" == "grant" && -f "$APPROVALS_FILE" ]] || exit 0
  RECORDED="$(<"$APPROVALS_FILE")"
  [[ "$RECORDED" == *'"merge"'* && "$RECORDED" == *'#'*'@'* ]] || exit 0
fi
shopt -u nocasematch
CHECK=(python3 -I "${PLUGIN_ROOT}/scripts/merge_approval.py" --repo "$PROJECT" "$MODE")
if [[ "$MODE" == "plant" ]]; then
  DECISION="$(printf '%s' "$HOOK_INPUT" | timeout "$PLANT_TIMEOUT_SECONDS" "${CHECK[@]}" 2>/dev/null)" || DECISION="$PLANT_FAILED"
  [[ -z "$DECISION" ]] || printf '%s\n' "$DECISION"
  exit 0
fi
printf '%s' "$HOOK_INPUT" | timeout "$APPROVAL_TIMEOUT_SECONDS" "${CHECK[@]}" 2>/dev/null
exit 0
