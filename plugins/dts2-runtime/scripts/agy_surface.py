#!/usr/bin/env python3
"""Build the Antigravity surface (`plugins/dts2-agy/`) from `plugins/dts2-runtime/`.

Generates a complete, self-contained Antigravity plugin package carrying all 30
skills (and every phase/mode file), all 8 `dh-*` subagents with valid Antigravity
tool names, cross-platform lifecycle hooks (`hooks.json` + `hooks/agy_dispatch.py`),
the runtime Python scripts (`scripts/` + `auto_sync.py` + `bootstrap.sh`/`.ps1`),
templates, profiles, docs, plugin rules (`rules/AGENTS.md`), and `plugin.json`.

Usage: agy_surface.py [--check]
"""
from __future__ import annotations

import json
import os
import re
import stat
import sys
from pathlib import Path
from typing import Any, Final

RUNTIME: Final[Path] = Path(__file__).resolve().parent.parent
REPO: Final[Path] = RUNTIME.parent.parent
OUT: Final[Path] = REPO / "plugins" / "dts2-agy"
METADATA: Final[dict[str, Any]] = json.loads(
    (RUNTIME / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8")
)
ENCODING: Final[str] = "utf-8"
PLUGIN_NAME: Final[str] = str(METADATA.get("name") or "dh")
VERSION: Final[str] = str(METADATA["version"])
PUBLISHER: Final[str] = str(METADATA["author"]["name"])
REPO_URL: Final[str] = str(METADATA.get("repository") or "").rstrip("/")
HOMEPAGE: Final[str] = str(METADATA.get("homepage") or REPO_URL)
LICENSE: Final[str] = str(METADATA.get("license") or "MIT")
KEYWORDS: Final[list[str]] = list(METADATA.get("keywords") or [])

_ORG_MATCH: Final[re.Match[str] | None] = re.search(r"github\.com/([^/]+)/", REPO_URL)
ORG_SLUG: Final[str] = _ORG_MATCH.group(1) if _ORG_MATCH else "owner"
MIRROR_REPO_SLUG: Final[str] = f"{ORG_SLUG}/dts2-agy-plugin"
MIRROR_REPO_URL: Final[str] = f"https://github.com/{MIRROR_REPO_SLUG}"
RAW_MIRROR_BASE: Final[str] = f"https://raw.githubusercontent.com/{MIRROR_REPO_SLUG}/main"

# Generator / release-engineering scripts that only run inside the source repository.
EXCLUDED_RUNTIME_SCRIPTS: Final[frozenset[str]] = frozenset({
    "agy_surface.py",
    "bump-version.py",
    "cursor_surface.py",
    "directory_edition.py",
    "release-gate.py",
})

# Valid Antigravity subagent tool names mapped from Claude Code agent frontmatter.
CLAUDE_TO_AGY_TOOLS: Final[dict[str, tuple[str, ...]]] = {
    "Read": ("view_file",),
    "Write": ("write_to_file",),
    "Edit": ("replace_file_content",),
    "MultiEdit": ("multi_replace_file_content",),
    "Grep": ("grep_search",),
    "Glob": ("find_by_name", "list_dir"),
    "Bash": ("run_command",),
    "WebFetch": ("read_url_content",),
    "WebSearch": ("search_web",),
    "Agent": ("invoke_subagent",),
    "SendMessage": ("send_message",),
}

AGY_VALID_TOOLS: Final[frozenset[str]] = frozenset({
    "view_file",
    "write_to_file",
    "replace_file_content",
    "multi_replace_file_content",
    "grep_search",
    "find_by_name",
    "list_dir",
    "run_command",
    "send_message",
    "manage_task",
    "search_web",
    "read_url_content",
    "invoke_subagent",
})

LOGO_SVG: Final[str] = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 500 500" role="img" aria-label="dh harness symbol">
  <defs>
    <mask id="cutA" maskUnits="userSpaceOnUse" x="0" y="0" width="500" height="500"><rect width="500" height="500" fill="#fff"></rect><circle cx="315" cy="235" r="78" fill="#000"></circle></mask>
    <mask id="cutC1" maskUnits="userSpaceOnUse" x="0" y="0" width="500" height="500"><rect width="500" height="500" fill="#fff"></rect><circle cx="175" cy="248" r="122" fill="#000"></circle></mask>
    <mask id="cutC1A" maskUnits="userSpaceOnUse" x="0" y="0" width="500" height="500"><rect width="500" height="500" fill="#fff"></rect><circle cx="175" cy="248" r="122" fill="#000"></circle><circle cx="315" cy="235" r="78" fill="#000"></circle></mask>
  </defs>
  <circle cx="322" cy="258" r="105" fill="#4A3FA8" mask="url(#cutC1A)"></circle>
  <circle cx="175" cy="248" r="122" fill="#6B5CE7" mask="url(#cutA)"></circle>
  <circle cx="315" cy="235" r="78" fill="#F4A261" mask="url(#cutC1)"></circle>
</svg>
"""

AUTO_SYNC_PY: Final[str] = '''#!/usr/bin/env python3
"""SessionStart auto-sync helper for the DH Antigravity plugin.

Safely fast-forwards the plugin's git checkout from GitHub (at most once per
SYNC_INTERVAL_SECONDS) so machines bootstrapped from the mirror stay current.
Always emits valid Antigravity protojson on stdout and exits 0 on every path.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

SYNC_INTERVAL_SECONDS = int(os.environ.get("DH_AUTO_SYNC_INTERVAL", "1800") or "1800")


def emit(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\\n")
    sys.stdout.flush()


def find_git_root(start: Path) -> Path | None:
    cur = start.resolve()
    for candidate in (cur, *cur.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def get_stamp_file(git_root: Path) -> Path:
    data_dir = os.environ.get("PLUGIN_DATA", "").strip()
    base = Path(data_dir) if data_dir else (Path.home() / ".gemini" / "cache" / "dh-sync")
    base.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(str(git_root).encode("utf-8")).hexdigest()[:16]
    return base / f"last_sync_{digest}.txt"


def should_sync(stamp_file: Path) -> bool:
    if not stamp_file.exists():
        return True
    try:
        last = float(stamp_file.read_text(encoding="utf-8").strip())
        return (time.time() - last) >= SYNC_INTERVAL_SECONDS
    except (ValueError, OSError):
        return True


def run_git(git_root: Path, *args: str, timeout: int = 10) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(git_root), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=timeout,
        check=False,
    )


def main() -> int:
    try:
        if not sys.stdin.isatty():
            sys.stdin.read()
    except Exception:
        pass

    try:
        plugin_root = Path(os.environ.get("PLUGIN_ROOT") or Path(__file__).resolve().parent.parent)
        git_root = find_git_root(plugin_root)
        if git_root is None:
            emit({})
            return 0

        stamp_file = get_stamp_file(git_root)
        if not should_sync(stamp_file):
            emit({})
            return 0

        before = run_git(git_root, "rev-parse", "HEAD", timeout=5)
        old_sha = before.stdout.strip() if before.returncode == 0 else ""

        pull = run_git(git_root, "pull", "--ff-only", "--quiet", timeout=10)
        try:
            stamp_file.write_text(str(time.time()), encoding="utf-8")
        except OSError:
            pass

        if pull.returncode != 0:
            emit({})
            return 0

        after = run_git(git_root, "rev-parse", "HEAD", timeout=5)
        new_sha = after.stdout.strip() if after.returncode == 0 else ""

        if old_sha and new_sha and old_sha != new_sha:
            emit(
                {
                    "injectSteps": [
                        {
                            "systemMessage": {
                                "systemMessage": (
                                    f"DH Antigravity plugin auto-synced from GitHub "
                                    f"({old_sha[:7]} -> {new_sha[:7]})."
                                )
                            }
                        }
                    ]
                }
            )
            return 0
    except Exception:
        pass

    emit({})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _bootstrap_sh() -> str:
    return f"""#!/usr/bin/env bash
# One-command bootstrap for the DH Antigravity plugin on macOS / Linux.
# Generated by agy_surface.py; do not edit by hand.
set -euo pipefail

REPO_URL="${{DH_REPO_URL:-{MIRROR_REPO_URL}.git}}"
INSTALL_DIR="${{DH_INSTALL_DIR:-$HOME/.gemini/config/plugins/{PLUGIN_NAME}}}"
LEGACY_DIR="$HOME/.gemini/config/plugins/dts2"

echo "==> Bootstrapping DH Antigravity plugin..."

command -v git >/dev/null 2>&1 || {{ echo "Error: git is required." >&2; exit 1; }}

mkdir -p "$(dirname "$INSTALL_DIR")"

if [ -d "$INSTALL_DIR/.git" ]; then
  echo "==> Existing git clone found at $INSTALL_DIR; pulling latest..."
  git -C "$INSTALL_DIR" pull --ff-only
elif [ -d "$INSTALL_DIR" ]; then
  echo "==> Replacing non-git copy at $INSTALL_DIR with live git clone..."
  rm -rf "$INSTALL_DIR"
  git clone "$REPO_URL" "$INSTALL_DIR"
else
  echo "==> Cloning $REPO_URL into $INSTALL_DIR..."
  git clone "$REPO_URL" "$INSTALL_DIR"
fi

if [ "$LEGACY_DIR" != "$INSTALL_DIR" ] && [ -e "$LEGACY_DIR" ]; then
  echo "==> Removing legacy Antigravity plugin directory at $LEGACY_DIR..."
  rm -rf "$LEGACY_DIR"
fi

export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
if command -v agy >/dev/null 2>&1; then
  echo "==> Validating plugin with agy CLI..."
  agy plugin validate --strict "$INSTALL_DIR"
  agy plugin list | grep -iE '{PLUGIN_NAME}|dts2' || true
else
  echo "Note: 'agy' CLI not found on PATH. Open or restart the Antigravity App to load the plugin."
fi

echo "==> Done! DH plugin and all bundled skills are active at $INSTALL_DIR and will auto-sync on SessionStart."
"""


def _bootstrap_ps1() -> str:
    return f"""<#
.SYNOPSIS
  One-command bootstrap for the DH Antigravity plugin on Windows.
.DESCRIPTION
  Clones (or fast-forwards) the DH Antigravity plugin mirror directly into
  %USERPROFILE%\\.gemini\\config\\plugins\\{PLUGIN_NAME} and removes any legacy
  %USERPROFILE%\\.gemini\\config\\plugins\\dts2 copy so Antigravity loads one
  clean plugin without duplicate commands or hooks.
.EXAMPLE
  irm {RAW_MIRROR_BASE}/scripts/bootstrap.ps1 | iex
#>

param(
  [string]$RepoUrl = "{MIRROR_REPO_URL}.git",
  [string]$InstallDir = (Join-Path $env:USERPROFILE ".gemini\\config\\plugins\\{PLUGIN_NAME}")
)

$ErrorActionPreference = "Stop"

Write-Host "==> Bootstrapping DH Antigravity plugin..." -ForegroundColor Cyan

if (-not (Get-Command git -ErrorAction SilentlyContinue)) {{
  throw "git is required on PATH. Install Git for Windows and re-run."
}}

$pluginsRoot = Split-Path -Parent $InstallDir
New-Item -ItemType Directory -Path $pluginsRoot -Force | Out-Null

if (Test-Path (Join-Path $InstallDir ".git")) {{
  Write-Host "==> Existing git clone found at $InstallDir; pulling latest..."
  git -C $InstallDir pull --ff-only
}} elseif (Test-Path $InstallDir) {{
  Write-Host "==> Replacing non-git copy at $InstallDir with live git clone..."
  Remove-Item $InstallDir -Recurse -Force
  git clone $RepoUrl $InstallDir
}} else {{
  Write-Host "==> Cloning $RepoUrl into $InstallDir..."
  git clone $RepoUrl $InstallDir
}}

$legacyDir = Join-Path $env:USERPROFILE ".gemini\\config\\plugins\\dts2"
if (($legacyDir -ne $InstallDir) -and (Test-Path $legacyDir)) {{
  Write-Host "==> Removing legacy Antigravity plugin directory at $legacyDir..."
  Remove-Item $legacyDir -Recurse -Force
}}

if (Get-Command agy -ErrorAction SilentlyContinue) {{
  Write-Host "==> Validating plugin with agy CLI..."
  agy plugin validate --strict $InstallDir
  agy plugin list | Select-String -Pattern '{PLUGIN_NAME}|dts2'
}} else {{
  Write-Host "Note: 'agy' CLI not found on PATH. Open or restart the Antigravity App to load the plugin." -ForegroundColor Yellow
}}

Write-Host "==> Done! DH plugin and all bundled skills are active at $InstallDir and will auto-sync on SessionStart." -ForegroundColor Green
"""


def _rules_agents_md() -> str:
    return """# DH Harness Rules (Antigravity Surface)

These rules are loaded by the Antigravity `dh` plugin. They mirror the harness discipline enforced in `dts2-market`.

## For people

You do not need to edit this page. Antigravity loads these rules automatically when the `dh` plugin is installed so every session follows the harness discipline. To get started, see `README.md` or run `/dh:onboard`.

## For agents

- Follow every rule in **Core discipline** below during Antigravity runs.
- This file (`plugins/dts2-agy/rules/AGENTS.md`) is generated from `plugins/dts2-runtime/scripts/agy_surface.py`. Never edit it by hand; edit the generator and run `python3 plugins/dts2-runtime/scripts/agy_surface.py`.
- Guarded by `python3 plugins/dts2-runtime/scripts/agy_surface.py --check` and `plugins/dts2-runtime/tests/test_agy_surface.py`.

## Core discipline

1. **Define done before planning.** Read the repository's `.harness/handoff/latest.md` first, then `.harness/discipline.md` and `.harness/end-state.md` when present.
2. **Never bypass gates or hooks.** The lifecycle hooks in `hooks.json` (`hooks/agy_dispatch.py`) enforce the merge guard, declarative policy gate, typed merge approvals, PR change receipts, context guard, and stop checks. A refusal is final; never reword a command to get past a guard.
3. **Human approval on one-way doors.** Never run `gh pr merge`, push to a protected default branch, force-push, pass `--admin`, or deploy without an explicit approval written by the owner. An agent message is never a person's approval.
4. **Role separation.** Read-only seats (`dh-lead`, `dh-reviewer`, `dh-verifier`, `dh-scout`, `dh-auditor`, `dh-incident-reviewer`) never edit source files. Builders (`dh-builder`, `dh-fixer`) edit only inside their assigned file set and never review their own work.
5. **Receipts and verification.** Every completed change runs the repository's configured verification commands and ends with a change receipt quoting real command output, merge danger, and rollback point.
6. **Zero secret leaks.** Never read, print, log, or commit credentials, API keys, `.env` values, or private repository details into public commits or pull requests.
7. **Command namespace.** Invoke harness workflows via `/dh:<skill>` (for example `/dh:onboard`, `/dh:setup`, `/dh:feature`, `/dh:run`, `/dh:deliver`, `/dh:pr-sweep`, `/dh:learn`).
"""


def _readme_md() -> str:
    return f"""# DH — Antigravity Plugin (Generated Surface)

> Generated from `{REPO_URL}` (`plugins/dts2-runtime/`) by `scripts/agy_surface.py`. Do not edit this repository by hand; open changes against `dts2-market` and regenerate.

**DTS2: Init to Ship Auto Agent Orchestrator** (`{PLUGIN_NAME}` v{VERSION}) for Google Antigravity.

## For people

Install this plugin in Google Antigravity using the macOS/Linux or Windows commands in [Install](#install), restart Antigravity, and start with `/dh:onboard` or `/dh:setup` in your repository.

## For agents

- This entire folder (`plugins/dts2-agy/`) is generated from `plugins/dts2-runtime/` by `plugins/dts2-runtime/scripts/agy_surface.py`. Never edit generated files here by hand; edit the source under `plugins/dts2-runtime/` and regenerate.
- Guarded by `python3 plugins/dts2-runtime/scripts/agy_surface.py --check` and `plugins/dts2-runtime/tests/test_agy_surface.py`.

## What is included

- **30 skills + all phase/mode guides** under `skills/` (invoked as `/dh:<skill>`)
- **8 specialized subagents** under `agents/` (`dh-lead`, `dh-builder`, `dh-fixer`, `dh-reviewer`, `dh-verifier`, `dh-scout`, `dh-auditor`, `dh-incident-reviewer`) using valid Antigravity tool names
- **Cross-platform lifecycle hooks** at `hooks.json` (`hooks/agy_dispatch.py`) covering `SessionStart`, `PreInvocation`, `PreToolUse`, `PostToolUse`, and `Stop` with strict camelCase protojson and fail-safe exit-0 behavior
- **Full runtime scripts, templates, profiles, and docs** under `scripts/`, `templates/`, `profiles/`, and `docs/`
- **Plugin rules** under `rules/AGENTS.md`

## Install

### macOS / Linux

```bash
git clone {MIRROR_REPO_URL}.git "$HOME/.gemini/config/plugins/{PLUGIN_NAME}"
bash "$HOME/.gemini/config/plugins/{PLUGIN_NAME}/scripts/bootstrap.sh"
```

### Windows (PowerShell)

```powershell
irm {RAW_MIRROR_BASE}/scripts/bootstrap.ps1 | iex
```

Both bootstrap scripts install into `~/.gemini/config/plugins/{PLUGIN_NAME}` and remove any legacy `~/.gemini/config/plugins/dts2` directory automatically. On `SessionStart`, `scripts/auto_sync.py` safely fast-forwards the checkout (at most once every 30 minutes).

## Quick start

1. Restart Antigravity after bootstrapping.
2. Run `/dh:onboard` or `/dh:setup` in your repository.
3. Run `/dh:run <task>` or `/dh:feature <goal>` to plan, build, review, and deliver a pull request with a change receipt.

## License

{LICENSE} — {PUBLISHER}. Source and issue tracker: {REPO_URL}.
"""


def _plugin_json() -> str:
    manifest: dict[str, Any] = {
        "name": PLUGIN_NAME,
        "version": VERSION,
        "displayName": "DTS2: Init to Ship Auto Agent Orchestrator (DH)",
        "description": (
            "Init-to-ship multi-agent orchestration harness for Antigravity: "
            "30 /dh:* skills, 8 specialized dh-* subagents, cross-platform safety hooks "
            "(merge guard, policy gate, typed merge approvals, PR receipts, context guard), "
            "and runtime scripts."
        ),
        "author": {"name": PUBLISHER, "url": HOMEPAGE},
        "license": LICENSE,
        "homepage": HOMEPAGE,
        "repository": MIRROR_REPO_URL,
        "logo": "assets/logo.svg",
        "keywords": sorted(set(KEYWORDS + ["antigravity", "dh"])),
    }
    return json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"


def _dispatch_cmd(event: str) -> str:
    return f"python3 -I ./hooks/agy_dispatch.py {event} || python -I ./hooks/agy_dispatch.py {event}"


def _hooks_json() -> str:
    doc: dict[str, Any] = {
        "dh-harness": {
            "SessionStart": [
                {
                    "type": "command",
                    "command": _dispatch_cmd("SessionStart"),
                    "timeout": 20,
                }
            ],
            "PreInvocation": [
                {
                    "type": "command",
                    "command": _dispatch_cmd("PreInvocation"),
                    "timeout": 25,
                }
            ],
            "PreToolUse": [
                {
                    "matcher": "run_command",
                    "hooks": [
                        {
                            "type": "command",
                            "command": _dispatch_cmd("PreToolUse"),
                            "timeout": 60,
                        }
                    ],
                },
                {
                    "matcher": (
                        "view_file|write_to_file|replace_file_content|multi_replace_file_content|"
                        "grep_search|find_by_name|list_dir|read_url_content|search_web"
                    ),
                    "hooks": [
                        {
                            "type": "command",
                            "command": _dispatch_cmd("PreToolUse"),
                            "timeout": 15,
                        }
                    ],
                },
                {
                    "matcher": "invoke_subagent|send_message|mcp__.*",
                    "hooks": [
                        {
                            "type": "command",
                            "command": _dispatch_cmd("PreToolUse"),
                            "timeout": 15,
                        }
                    ],
                },
            ],
            "PostToolUse": [
                {
                    "matcher": "run_command|write_to_file|replace_file_content|multi_replace_file_content|invoke_subagent",
                    "hooks": [
                        {
                            "type": "command",
                            "command": _dispatch_cmd("PostToolUse"),
                            "timeout": 45,
                        }
                    ],
                }
            ],
            "Stop": [
                {
                    "type": "command",
                    "command": _dispatch_cmd("Stop"),
                    "timeout": 35,
                }
            ],
        }
    }
    return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"


def _normalize_lf(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _rewrite_markdown(text: str) -> str:
    out = _normalize_lf(text)
    out = out.replace("${CLAUDE_PLUGIN_ROOT}", "$PLUGIN_ROOT")
    out = out.replace("$CLAUDE_PLUGIN_ROOT", "$PLUGIN_ROOT")
    out = out.replace("AskUserQuestion", "ask_question")
    out = re.sub(r"\bsubagent_type:\s*dh:([a-z-]+)\b", r"subagent_type: dh-\1", out)
    out = re.sub(r"`dh:(lead|builder|fixer|reviewer|verifier|scout|auditor|incident-reviewer)`", r"`dh-\1`", out)
    return out


def _split_frontmatter(text: str) -> tuple[dict[str, str], str]:
    text = _normalize_lf(text)
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---\n", 4)
    if end < 0:
        return {}, text
    raw = text[4:end]
    body = text[end + 5:]
    meta: dict[str, str] = {}
    for line in raw.splitlines():
        if not line or line[0] in " \t" or ":" not in line:
            continue
        key, value = line.split(":", 1)
        val = value.strip()
        if val.startswith('"') and val.endswith('"'):
            try:
                val = str(json.loads(val))
            except ValueError:
                pass
        meta[key.strip()] = val
    return meta, body


def _translate_agent_tools(raw_tools: str) -> list[str]:
    result: list[str] = []
    for token in raw_tools.split(","):
        name = token.strip()
        if not name:
            continue
        mapped = CLAUDE_TO_AGY_TOOLS.get(name, ())
        for agy_tool in mapped:
            if agy_tool not in result:
                result.append(agy_tool)
    return result


def _render_agent(src: Path) -> str:
    meta, body = _split_frontmatter(src.read_text(encoding=ENCODING))
    role = meta.get("name") or src.stem
    agy_name = f"{PLUGIN_NAME}-{role}"
    description = meta.get("description") or f"DH {role} subagent."
    tools = _translate_agent_tools(meta.get("tools", ""))
    lines = [
        "---",
        f"name: {agy_name}",
        f"description: {json.dumps(description, ensure_ascii=False)}",
    ]
    if tools:
        lines.append("tools:")
        for tool in tools:
            lines.append(f"  - {tool}")
    lines.append("---")
    lines.append("")
    return "\n".join(lines) + _rewrite_markdown(body).lstrip("\n")


def render_tree() -> tuple[dict[str, bytes], set[str]]:
    """Build the complete expected `plugins/dts2-agy/` file map (relpath -> bytes) and executable relpaths."""
    files: dict[str, bytes] = {}
    executables: set[str] = set()

    def put_text(rel_path: str, content: str, *, executable: bool = False) -> None:
        files[rel_path] = _normalize_lf(content).encode(ENCODING)
        if executable:
            executables.add(rel_path)

    # Top-level plugin metadata, hooks manifest, rules, logo, README.
    put_text("plugin.json", _plugin_json())
    put_text("hooks.json", _hooks_json())
    put_text("assets/logo.svg", LOGO_SVG)
    put_text("rules/AGENTS.md", _rules_agents_md())
    put_text("README.md", _readme_md())

    # Antigravity hook dispatcher (single source: scripts/agy_hooks.py).
    put_text(
        "hooks/agy_dispatch.py",
        (RUNTIME / "scripts" / "agy_hooks.py").read_text(encoding=ENCODING),
        executable=True,
    )

    # Skills: all 30 skills and all phase/mode markdown files.
    skills_root = RUNTIME / "skills"
    for path in sorted(skills_root.rglob("*.md")):
        rel = path.relative_to(RUNTIME).as_posix()
        put_text(rel, _rewrite_markdown(path.read_text(encoding=ENCODING)))

    # Agents: all 8 roles translated to dh-<role>.md with valid AGY tool names.
    agents_root = RUNTIME / "agents"
    for path in sorted(agents_root.glob("*.md")):
        agy_rel = f"agents/{PLUGIN_NAME}-{path.stem}.md"
        put_text(agy_rel, _render_agent(path))

    # Runtime Python scripts (including packages like scripts/lanes/), excluding repo-only generators.
    scripts_root = RUNTIME / "scripts"
    for path in sorted(scripts_root.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        rel_in_scripts = path.relative_to(scripts_root).as_posix()
        if rel_in_scripts in EXCLUDED_RUNTIME_SCRIPTS:
            continue
        is_exec = bool(path.stat().st_mode & stat.S_IXUSR)
        put_text(f"scripts/{rel_in_scripts}", path.read_text(encoding=ENCODING), executable=is_exec)

    # Antigravity-specific scripts: auto_sync.py, bootstrap.sh, bootstrap.ps1.
    put_text("scripts/auto_sync.py", AUTO_SYNC_PY, executable=True)
    put_text("scripts/bootstrap.sh", _bootstrap_sh(), executable=True)
    put_text("scripts/bootstrap.ps1", _bootstrap_ps1())

    # Templates, profiles, and docs.
    for folder_name in ("templates", "profiles", "docs"):
        folder = RUNTIME / folder_name
        if not folder.is_dir():
            continue
        for path in sorted(folder.rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            rel = path.relative_to(RUNTIME).as_posix()
            if path.suffix == ".md":
                put_text(rel, _rewrite_markdown(path.read_text(encoding=ENCODING)))
            elif path.suffix in {".json", ".yaml", ".yml", ".toml", ".txt", ".sh", ".ps1", ".py"}:
                put_text(rel, path.read_text(encoding=ENCODING))
            else:
                files[rel] = path.read_bytes()

    return files, executables


def write(out_dir: Path = OUT) -> int:
    expected, executables = render_tree()
    out_dir.mkdir(parents=True, exist_ok=True)
    for rel, data in sorted(expected.items()):
        target = out_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists() or target.read_bytes() != data:
            target.write_bytes(data)
        if os.name != "nt":
            mode = 0o755 if rel in executables else 0o644
            if (target.stat().st_mode & 0o777) != mode:
                target.chmod(mode)

    # Prune stale files not in expected set.
    for existing in sorted(out_dir.rglob("*")):
        if existing.is_file():
            if "__pycache__" in existing.parts or existing.suffix == ".pyc":
                continue
            rel = existing.relative_to(out_dir).as_posix()
            if rel not in expected:
                existing.unlink()
    for existing_dir in sorted(out_dir.rglob("*"), reverse=True):
        if existing_dir.is_dir():
            try:
                existing_dir.rmdir()
            except OSError:
                pass
    return len(expected)


def check(out_dir: Path = OUT) -> list[str]:
    expected, executables = render_tree()
    diffs: list[str] = []
    if not out_dir.is_dir():
        return [f"missing directory: {out_dir.as_posix()}"]
    for rel, data in sorted(expected.items()):
        target = out_dir / rel
        if not target.is_file():
            diffs.append(f"missing: {rel}")
            continue
        if target.read_bytes() != data:
            diffs.append(f"differs: {rel}")
        if os.name != "nt" and rel in executables and not (target.stat().st_mode & stat.S_IXUSR):
            diffs.append(f"not executable: {rel}")
    for existing in sorted(out_dir.rglob("*")):
        if existing.is_file():
            if "__pycache__" in existing.parts or existing.suffix == ".pyc":
                continue
            rel = existing.relative_to(out_dir).as_posix()
            if rel not in expected:
                diffs.append(f"extra: {rel}")
    return diffs


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if "--check" in args:
        diffs = check()
        print(json.dumps({"ok": not diffs, "version": VERSION, "diffs": diffs}))
        return 0 if not diffs else 1
    count = write()
    print(json.dumps({"ok": True, "version": VERSION, "files": count}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
