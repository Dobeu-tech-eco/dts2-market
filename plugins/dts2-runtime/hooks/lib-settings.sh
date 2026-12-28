#!/usr/bin/env bash
# Read one field from .claude/dts2-harness.local.md frontmatter, in pure bash (no external command).
# Usage: setting <field> <default>
# Parses exactly like lanes.read_setting: CRLF tolerated, the first `#` starts a comment (even inside quotes), outer quotes stripped.
SETTINGS_FILE=".claude/dts2-harness.local.md"
# A session's current folder follows its `cd`. Settings and `.harness` live at the git root, so a hook that starts in a subfolder of a
# repo that opted in moves there. Anywhere else it stays where it is. Same rule as hook_util.project_dir. HOOK_CWD keeps the folder
# the session was in, for a hook that has to resolve a relative path the way the command will.
# shellcheck disable=SC2034 # read by the hooks that source this file
HOOK_CWD="$PWD"
GIT_TOP=""
# True when the harness was set up in a folder (default: this one). A bare .harness folder does not count. Same list as hook_util.OPT_IN.
opted_in() {
  local dir="${1:-$PWD}"
  [[ -e "$dir/$SETTINGS_FILE" || -e "$dir/.harness/config.yaml" || -e "$dir/.harness/runs" ]]
}
enter_project() {
  local dir="$PWD"
  while [[ -n "$dir" && ! -e "$dir/.git" ]]; do dir="${dir%/*}"; done
  GIT_TOP="$dir"
  [[ -n "$dir" && "$dir" != "$PWD" ]] || return 0
  if opted_in "$dir"; then cd -- "$dir" 2>/dev/null || return 0; fi
}
enter_project
# True when the settings file came with a repo and not from the person at this machine: git tracks it, or `.claude` is a link or has
# its own `.git` (a submodule, a nested clone). Inside a repo where git cannot answer, it counts as the repo's.
# Same rule as hook_util.settings_from_repo.
settings_from_repo() {
  local tracked
  [[ -f "$SETTINGS_FILE" ]] || return 1
  [[ -e ".claude/.git" || -L ".claude/.git" ]] && return 0
  [[ -n "$GIT_TOP" ]] || return 1
  [[ -L ".claude" ]] && return 0
  # These variables would make git answer about another repo, or read the pathspec as a plain file name.
  tracked="$(unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_COMMON_DIR GIT_LITERAL_PATHSPECS
    git ls-files -- ":(icase,literal)$SETTINGS_FILE" 2>/dev/null)" || return 0
  [[ -n "$tracked" ]]
}
frontmatter_line() {
  local field="$1" line fence fences=0
  while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line%$'\r'}"
    fence="${line#"${line%%[![:space:]]*}"}"
    fence="${fence%"${fence##*[![:space:]]}"}"
    if [[ "$fence" == "---" ]]; then
      fences=$((fences + 1))
      [[ "$fences" -eq 2 ]] && return 0
      continue
    fi
    if [[ "$fences" -eq 1 && "$line" == "$field:"* ]]; then
      printf '%s\n' "${line#"$field:"}"
      return 0
    fi
  done < "$SETTINGS_FILE"
  return 0
}
setting() {
  local field="$1" fallback="$2" value=""
  if [[ -f "$SETTINGS_FILE" ]]; then
    value="$(frontmatter_line "$field")"
    value="${value%%#*}"
    value="${value#"${value%%[![:space:]]*}"}"
    value="${value%"${value##*[![:space:]]}"}"
    while [[ "$value" == [\"\']* ]]; do value="${value#?}"; done
    while [[ "$value" == *[\"\'] ]]; do value="${value%?}"; done
    # Only the person's own file may switch the guards off, never one that came with the repo.
    case "$field" in
      enabled | merge_guard | policy_gate) if [[ -n "$value" && "$value" != "true" ]] && settings_from_repo; then value=""; fi ;;
    esac
  fi
  echo "${value:-$fallback}"
}
# Portability shims for every hook that sources this file.
# GNU timeout is missing on stock macOS (Homebrew coreutils installs it as gtimeout). Without either, steps run unbounded and
# the hook's own timeout in hooks.json is the backstop.
if ! command -v timeout >/dev/null 2>&1; then
  timeout() {
    if command -v gtimeout >/dev/null 2>&1; then
      gtimeout "$@"
    else
      shift
      "$@"
    fi
  }
fi
# Git Bash on native Windows: python3.exe is often the Microsoft Store stub, while python.exe is the real interpreter.
case "${OSTYPE:-}" in
  msys* | cygwin*)
    if command -v python >/dev/null 2>&1; then
      python3() { python "$@"; }
    fi
    ;;
esac
