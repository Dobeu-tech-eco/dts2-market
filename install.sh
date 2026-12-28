#!/usr/bin/env bash
# Install the dts2 marketplace on Linux, macOS, or WSL.
set -euo pipefail
SRC="$(cd "$(dirname "$0")" && pwd)"
DEST="${DTS2_INSTALL_DIR:-$HOME/.dts2/marketplace}"
# DTS2_HOME is the state folder. Older installs used it for the copy, so keep that only where a copy already is.
if [[ -z "${DTS2_INSTALL_DIR:-}" && -n "${DTS2_HOME:-}" && -f "$DTS2_HOME/.claude-plugin/marketplace.json" ]]; then
  DEST="$DTS2_HOME"
  echo "Note: using the copy in DTS2_HOME ($DEST). Set DTS2_INSTALL_DIR to choose the install folder."
fi
for tool in git python3 claude; do
  command -v "$tool" >/dev/null 2>&1 || echo "Warning: $tool is not on PATH. The plugin needs git 2.38 or newer, Python 3.10 or newer and the claude CLI." >&2
done
# Running the installed copy would move the source away before the copy, so stop there.
if [[ -d "$DEST" && "$SRC" -ef "$DEST" ]]; then
  echo "This is already the installed copy: $DEST"
  echo "Nothing copied. To update it, run install.sh from a fresh clone."
  exit 0
fi
case "$DEST/" in
  "$SRC"/*) echo "The install folder ($DEST) is inside this folder ($SRC). Choose a folder outside it." >&2; exit 1 ;;
esac
mkdir -p "$(dirname "$DEST")"
if [[ -d "$DEST" ]]; then
  BACKUP="$DEST.bak-$(date +%Y%m%d-%H%M%S)"
  mv "$DEST" "$BACKUP"
  echo "The previous copy was moved to: $BACKUP (delete it once the new one works)"
fi
cp -R "$SRC" "$DEST"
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
