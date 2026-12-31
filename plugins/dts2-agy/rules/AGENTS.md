# DH Harness Rules (Antigravity Surface)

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
