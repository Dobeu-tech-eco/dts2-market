# DH — Antigravity Plugin (Generated Surface)

> Generated from `https://github.com/Dobeu-tech-eco/dts2-market` (`plugins/dts2-runtime/`) by `scripts/agy_surface.py`. Do not edit this repository by hand; open changes against `dts2-market` and regenerate.

**DTS2: Init to Ship Auto Agent Orchestrator** (`dh` v8.1.0) for Google Antigravity.

## What is included

- **30 skills + all phase/mode guides** under `skills/` (invoked as `/dh:<skill>`)
- **8 specialized subagents** under `agents/` (`dh-lead`, `dh-builder`, `dh-fixer`, `dh-reviewer`, `dh-verifier`, `dh-scout`, `dh-auditor`, `dh-incident-reviewer`) using valid Antigravity tool names
- **Cross-platform lifecycle hooks** at `hooks.json` (`hooks/agy_dispatch.py`) covering `SessionStart`, `PreInvocation`, `PreToolUse`, `PostToolUse`, and `Stop` with strict camelCase protojson and fail-safe exit-0 behavior
- **Full runtime scripts, templates, profiles, and docs** under `scripts/`, `templates/`, `profiles/`, and `docs/`
- **Plugin rules** under `rules/AGENTS.md`

## Install

### macOS / Linux

```bash
git clone https://github.com/Dobeu-tech-eco/dts2-agy-plugin.git "$HOME/.gemini/config/plugins/dh"
bash "$HOME/.gemini/config/plugins/dh/scripts/bootstrap.sh"
```

### Windows (PowerShell)

```powershell
irm https://raw.githubusercontent.com/Dobeu-tech-eco/dts2-agy-plugin/main/scripts/bootstrap.ps1 | iex
```

Both bootstrap scripts install into `~/.gemini/config/plugins/dh` and remove any legacy `~/.gemini/config/plugins/dts2` directory automatically. On `SessionStart`, `scripts/auto_sync.py` safely fast-forwards the checkout (at most once every 30 minutes).

## Quick start

1. Restart Antigravity after bootstrapping.
2. Run `/dh:onboard` or `/dh:setup` in your repository.
3. Run `/dh:run <task>` or `/dh:feature <goal>` to plan, build, review, and deliver a pull request with a change receipt.

## License

MIT — Dobeu Tech Solutions LLC. Source and issue tracker: https://github.com/Dobeu-tech-eco/dts2-market.
