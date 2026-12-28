#!/usr/bin/env bash
# UserPromptSubmit: capture each prompt typed mid-run into the intake queue and tell the agent how to fold it in. Never blocks a prompt.
set -uo pipefail
PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:-$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." 2>/dev/null && pwd)}"
[ -n "$PLUGIN_ROOT" ] || exit 0
# shellcheck source-path=SCRIPTDIR source=lib-settings.sh
source "${PLUGIN_ROOT}/hooks/lib-settings.sh"
INTAKE_TIMEOUT_SECONDS=5
[[ "$(setting enabled true)" == "true" ]] || exit 0
[[ "$(setting intake true)" == "true" ]] || exit 0
# Only where there is harness work to fold a prompt into. A personal settings file alone is not that: chat there is just chat.
[[ -e ".harness/config.yaml" || -e ".harness/runs" ]] || exit 0
command -v python3 >/dev/null 2>&1 || exit 0
HOOK_INPUT=""
[[ -t 0 ]] || read -r -t 1 -d '' HOOK_INPUT || true
[[ -n "$HOOK_INPUT" ]] || exit 0
# intake.py fences the person's words as untrusted content (council.untrusted) and prints only the context text.
printf '%s' "$HOOK_INPUT" | timeout "$INTAKE_TIMEOUT_SECONDS" python3 -I "${PLUGIN_ROOT}/scripts/intake.py" hook --root "$PWD" 2>/dev/null
exit 0
