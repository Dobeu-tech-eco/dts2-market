#!/usr/bin/env bash
# PreToolUse (Bash, head and sons): the declarative policy gate (G-70). scripts/policy_gate.py evaluates templates/policy.json:
# force-push, --admin, deploy CLIs, gh secret, vercel env, a bare env, repo deletes are refused; gh pr merge and a push to the
# default branch need a human approval in .claude/settings.local.json; staging everything without a secret scanner is red in an
# unattended run; a command that writes the approvals or switches a guard off is refused. Denials are printed as PreToolUse JSON and appended to the policy-gate log.
# Per-agent rules: with DTS2_AGENT set the same script also judges file tools (hooks.json passes `files`); without it those
# calls return at once. Fails open only when python3 is missing; every other path is decided by the script.
set -uo pipefail
# --deny-exit-code=2 (written by hooks_install.py for Muse, which blocks only on exit 2) is passed on to the gate.
mode=""
deny_exit=0
for arg in "$@"; do
  case "$arg" in
    --deny-exit-code=2) deny_exit=2 ;;
    files) mode=files ;;
  esac
done
PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:-$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." 2>/dev/null && pwd)}"
[ -n "$PLUGIN_ROOT" ] || exit 0
[[ "$mode" != "files" || -n "${DTS2_AGENT:-}" ]] || exit 0
# shellcheck source-path=SCRIPTDIR source=lib-settings.sh
source "${PLUGIN_ROOT}/hooks/lib-settings.sh"
[[ "$(setting enabled true)" == "true" ]] || exit 0
[[ "$(setting policy_gate true)" == "true" ]] || exit 0
command -v python3 >/dev/null 2>&1 || exit 0
payload="$(cat)"
# Every rule in policy.json is about a tool in POLICY_WORDS (tests/test_hook_early_exits.py checks the list). A command made only of
# plain characters runs exactly the words it shows, so without one of those names no rule can match and python is not started.
POLICY_WORDS='(git|gh|vercel|vc|wrangler|fly|netlify|ntl|supabase|env)'
# The approvals and the guard switches live in two files of .claude; a command that names that folder or a `local.` file is judged too.
OWN_FILES='[.][Cc][Ll][Aa][Uu][Dd][Ee]|[Ll][Oo][Cc][Aa][Ll][.]'
PLAIN_COMMAND='"command"[[:space:]]*:[[:space:]]*"([A-Za-z0-9 _./:=@,+-]*)"'
if [[ -z "${DTS2_AGENT:-}" && "$payload" =~ $PLAIN_COMMAND ]]; then
  plain="${BASH_REMATCH[1]}"
  rest="${payload/\"command\"/}"
  [[ "$rest" == *'"command"'* || "$plain" =~ $POLICY_WORDS || "$plain" =~ $OWN_FILES ]] || exit 0
fi
printf '%s' "$payload" | python3 -I "${PLUGIN_ROOT}/scripts/policy_gate.py" --cwd "$HOOK_CWD" --deny-exit-code "$deny_exit"
