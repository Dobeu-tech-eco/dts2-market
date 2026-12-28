#!/usr/bin/env bash
# Install the dts2 marketplace on Linux, macOS, or WSL.
set -euo pipefail
SRC="$(cd "$(dirname "$0")" && pwd -P)"
DEST="${DTS2_INSTALL_DIR:-$HOME/.dts2/marketplace}"
# DTS2_HOME is the state folder. Older installs used it for the copy, so keep that only where a copy already is.
if [[ -z "${DTS2_INSTALL_DIR:-}" && -n "${DTS2_HOME:-}" && -f "$DTS2_HOME/.claude-plugin/marketplace.json" ]]; then
  DEST="$DTS2_HOME"
  echo "Note: using the copy in DTS2_HOME ($DEST). Set DTS2_INSTALL_DIR to choose the install folder."
fi
for tool in git python3 claude; do
  command -v "$tool" >/dev/null 2>&1 || echo "Warning: $tool is not on PATH. The plugin needs git 2.38 or newer, Python 3.10 or newer and the claude CLI." >&2
done

refuse() {
  echo "$1" >&2
  echo "Nothing was changed. Set DTS2_INSTALL_DIR to a new folder, or one that holds only an earlier dts2 copy." >&2
  exit 1
}

# The absolute path with links and ".." resolved. Fails on ".." below a folder that does not exist yet.
canonical() {
  local path="$1" tail="" name
  [[ "$path" == /* ]] || path="$PWD/$path"
  while [[ ! -d "$path" ]]; do
    while [[ "$path" == */ ]]; do path="${path%/}"; done
    name="${path##*/}"
    [[ "$name" == ".." ]] && return 1
    [[ "$name" == "." ]] || tail="/$name$tail"
    path="${path%/*}"
    path="${path:-/}"
  done
  path="$(cd -P "$path" && pwd -P)"
  path="${path%/}$tail"
  printf '%s\n' "${path:-/}"
}

# True when $1, or a folder above it, is the same folder as $2.
within() {
  local path="$1"
  while :; do
    [[ "$path" == "$2" || "$path" -ef "$2" ]] && return 0
    [[ "$path" == "/" ]] && return 1
    path="${path%/*}"
    path="${path:-/}"
  done
}

while [[ "$DEST" == ?*/ ]]; do DEST="${DEST%/}"; done
REAL="$(canonical "$DEST")" || refuse "The install folder ($DEST) has \"..\" below a folder that does not exist."
# A link keeps its own name, so an update renames the link and not the folder it points to.
if [[ -L "$DEST" ]]; then
  [[ "$DEST" == /* ]] || DEST="$PWD/$DEST"
else
  DEST="$REAL"
fi
# Running the installed copy would move the source away before the copy, so stop there.
if [[ -d "$DEST" && "$SRC" -ef "$DEST" ]]; then
  echo "This is already the installed copy: $DEST"
  echo "Nothing copied. To update it, run install.sh from a fresh clone."
  exit 0
fi
within "$REAL" "$SRC" && refuse "The install folder ($DEST) is inside this folder ($SRC)."
within "$SRC" "$REAL" && refuse "The install folder ($DEST) contains this folder ($SRC)."

# Only an earlier copy of this marketplace is moved aside, and only when nothing else lives in it.
foreign_entries() {
  local entry name
  shopt -s nullglob dotglob
  for entry in "$DEST"/*; do
    name="${entry##*/}"
    case "$name" in
      .claude | .claude-plugin | .cursor | .cursor-plugin | .git | .github | .gitignore | .harness | brand | docs | plugins | skills-bundled) ;;
      AGENTS.md | CHANGELOG.md | CONTRIBUTING.md | GLOSSARY.md | LEGAL.md | LICENSE | Makefile | PRIVACY.md | README.md) ;;
      ROADMAP.md | SECURITY.md | WORK-ORDER-REPORT.md | command-sweep.json | install.ps1 | install.sh | llms.txt | skills-lock.json) ;;
      .DS_Store | .pytest_cache | .ruff_cache) ;;
      knowledge | fleet | cache | repo-backups) printf ' %s' "$name" ;;
      *) [[ -e "$SRC/$name" ]] || printf ' %s' "$name" ;;
    esac
  done
}

EMPTY=""
if [[ -e "$DEST" || -L "$DEST" ]]; then
  [[ -d "$DEST" ]] || refuse "$DEST exists and is not a folder."
  if [[ -z "$(ls -A "$DEST")" ]]; then
    EMPTY=1
  else
    grep -Eq '"name"[[:space:]]*:[[:space:]]*"dts2"' "$DEST/.claude-plugin/marketplace.json" 2>/dev/null ||
      refuse "$DEST is not empty and is not a dts2 copy."
    OTHER="$(foreign_entries)"
    [[ -z "$OTHER" ]] || refuse "$DEST also holds files that are not part of the dts2 copy:$OTHER"
  fi
fi

mkdir -p "$(dirname "$DEST")"
if [[ -n "$EMPTY" ]]; then
  cp -R "$SRC/." "$DEST"
else
  if [[ -d "$DEST" ]]; then
    BASE="$DEST.bak-$(date +%Y%m%d-%H%M%S)"
    BACKUP="$BASE"
    number=1
    while [[ -e "$BACKUP" || -L "$BACKUP" ]]; do
      BACKUP="$BASE-$number"
      number=$((number + 1))
    done
    mv "$DEST" "$BACKUP"
    echo "The previous copy was moved to: $BACKUP (delete it once the new one works)"
  fi
  cp -R "$SRC" "$DEST"
fi
chmod +x "$DEST"/plugins/dts2-runtime/hooks/*.sh "$DEST"/plugins/dts2-runtime/scripts/*.py "$DEST"/plugins/dts2-runtime/sdk/*.py
python3 "$DEST/plugins/dts2-runtime/scripts/env-detect.py" || true
cat <<MSG

Copied to: $DEST

If the env report above says claudeWrapsWindows is true, your WSL 'claude' runs the
Windows app and uses the Windows home. Install from Windows with install.ps1 instead,
unless you have a native Linux Claude CLI.

Inside Claude Code, run:
  /plugin marketplace add $DEST   (offline copy; normally: /plugin marketplace add Dobeu-tech-eco/dts2-marketplace)
  /plugin install dt@dts2
Only if you installed an older version (harness, harness-ops, dts2 or dts2-harness), disable it:
  /plugin -> Installed -> Disable
  (or run /dt:machine-prep, which does it with a settings backup)
Restart Claude Code, then run /dt:onboard
MSG
