# Implementation plan: lead-decides autonomy

Status: approved by the owner on 2026-12-30. This plan does not build. The roadmap is `.harness/end-state.md`. Check-in reads its sections as tasks and its acceptance boxes as subtasks.

The five seats accepted this shape and rejected the raw builder prompt. Grok 4.7, Claude Opus 5.6, GPT-6.3 Astra, and Muse Wonder 1.0 said agree with changes. Mistral Large 4 said agree, with the same required edits.

## Order

Six stacked pull requests, from `plugins/dts2-runtime` only. After each runtime edit, regenerate in order: `directory_edition.py`, then `cursor_surface.py`. Each shipped runtime pull request raises the version and adds a matching changelog heading.

Approval or lock logic is a one-way door. It lands alone and gets a review from a second model family. Ordinary fixes do not change who may approve, so they stay a two-way door and land first.

1. Ordinary gate fixes. Two-way door. Distinct seats, a check-status allowlist, one `FOLD INTO` target, and the budget check before a ballot spend.
2. Approval gate. One-way door, alone, with a second model family on the diff. Split-vote routing, `check_decision` refusing `APPROVE` against a rejecting majority, the SHA-bound decision record on both merge paths, and the hard-coded 3-0 for the default branch and `merge.deploys_production`.
3. Credit-pool router, committed disabled. Two-way door. It does not turn on in this stack.
4. Falsifier, opt-in cross-exam, shadow scores, one research slot. Two-way door. No change to who may approve, and no change to the roadmap lock.
5. Roadmap lock. One-way door, alone, with a second model family on the diff. `gap_research.py apply` refuses to edit a locked end state.
6. Opt-in decision ladder. One-way door. Last, and alone, with a second model family on the diff.

## Pull request 1

Files: `scripts/council.py` (`round_outcomes` only), `scripts/checks.py`, `scripts/ask_expert.py`, `scripts/ballot_dispatch.py`, the tests those files already have, `CHANGELOG.md`, and the version.

- `round_outcomes` counts distinct seats. A passed build ballot does not count as a later risk ballot.
- `checks.gate` accepts a check only when it is `success` on the exact head. Skipped or neutral counts only with a recorded applicability decision. A skip from a missing tool or an unreadable diff blocks. An unknown head does not accept a record from another commit.
- `panel_tally` requires the same `FOLD INTO` target. Update `tests/test_ask_expert_botfixes.py` where different targets currently count as one FOLD.
- `ballot_dispatch` calls `budget_refusal` before `invoke`. A Codex JSON transcript is not saved as the ballot body.
- Each of these bugs gets a test that fails on the current tree, then the fix. This pull request does not change who may `APPROVE`.

## Pull request 2

Files: `scripts/council.py` (`route` and `check_decision`), `scripts/decision_record.py` (new), `scripts/lanes/merge.py`, and the tests for those paths.

- `route` returns fix on a 2-1 REJECT and on the first 2-1 APPROVE. It escalates only on a second consecutive 2-1 APPROVE. A tiebreak APPROVE does not pass a round that is not that split.
- `check_decision` refuses APPROVE when the majority is REJECT, including a 0-5. Empty dissenters are not a free pass.
- The decision record binds run, step, head sha, base sha, and policy hash. Both merge-go paths refuse without it, and without a vote-eligible check gate for that head.
- merge-go refuses a diff that hits `do_not_touch` or `sensitive_paths`. Those names are not council triggers.
- A default-branch merge and `merge.deploys_production` each require a 3-0 panel written in the merge gate. A YAML list cannot remove it.
- A second model family reviews this diff before merge.

## Pull request 3

Files: `scripts/credit_pool.py` (new), `scripts/roster.py`, `scripts/council.py`, `profiles/agents/codex-api.json`, `docs/API-AGENTS.md`, `PRIVACY.md`, `GLOSSARY.md`.

The router exists and stays disabled. `~/.dts2/credit-pools.json` is mode 0600. Reserve and settle take a lock, and a crashed call keeps its reservation. HTTP 402 closes the pool. HTTP 429 falls back for that call only and does not add a seat. `codex` and `codex-api` are one logical provider. `leadEligible` stays false. The forced denials stay. `gpt-6.3-astra` stays blocked from a reviewer seat and allowed for second-opinion. Nothing in this pull request reads an expiry, because `12/5` is not a date.

## Pull request 4

- Add a nullable required `falsifier` and keep it through `ballot_from_structured`.
- Ask-expert cross-exam stays on unless `--no-cross-exam` is passed. Autopilot `decision.cross_exam` defaults to false. Round 1 ballots are stored before any cross-exam text is added.
- `seat_preference` defaults to shadow. Shadow does not change who votes. Votes stay unweighted, and a tie stays REJECT. The key is provider, model, role, and task class. The file is gitignored. Only the head writes it. `PRIVACY.md` names it.
- Background research takes one slot, or zero when `max_model_calls` is 1 or less, and only when no foreground call is queued. Proposals queue for the head. `skills/fullauto/SKILL.md` stays at five lines. The words go in `skills/autopilot/full-auto.md` and `skills/loop/SKILL.md`. This pull request does not change `gap_research.py apply`.

## Pull request 5

Files: `scripts/gap_research.py` and the tests for `apply`.

- `apply` refuses to write `.harness/end-state.md` when the roadmap scope is locked.
- A second model family reviews this diff before merge.

## Pull request 6

Add `decision:` with `checkpoints: vote | risk-tiered | head`. The omitted key keeps vote, including after `unattended.py ensure-run` writes `autonomy: unattended`. Freeze the parsed decision block from the base commit, not from the working tree. Unknown risk goes to a vote. Recompute risk on the real diff. Head mode cannot write a default-branch grant. It still needs green checks, the verifier, and a reviewer from another provider. `do_not_touch` stays outside the trigger list.

## Verification for every pull request

From the repository root, after the two generators:

- `python3 -m pytest` in `plugins/dts2-runtime`
- `ruff check plugins/dts2-runtime`
- `python3 plugins/dts2-runtime/scripts/context-tax.py` when a skill or role description changes
- `directory_edition.py --check` and `cursor_surface.py --check`

## What this plan does not do

It does not merge, lock the roadmap, turn the credit pool on, install skills, or mark a section done. The owner approved the end state on 2026-12-30. The lanes for these six pull requests are drafted in `.harness/lanes-draft.json`.

---

## Feature stack: `dh-rename-and-agy-surface` (Sections 14–18, approved 2026-12-31)

Five stacked pull requests separating two-way doors from one-way doors. After each runtime edit, regenerate in order: `directory_edition.py`, `cursor_surface.py`, and (from Section 17 onward) `agy_surface.py`. Each shipped runtime pull request runs `bump-version.py <X.Y.Z>` and adds a matching changelog heading.

1. **Section 14 (`7.9.0`) — Port T3 Code connector (`#182`, `#183`).** Two-way door. `scripts/t3_connector.py`, `docs/T3-CONNECTOR.md`, `tests/test_t3_connector.py`, `profiles.py`, `settings_cache.py` (`SCHEMA_VERSION` 4), `profiles/agents/gemini.json`, skills, templates, docs, `PRIVACY.md`. All `.harness/` paths go through `state_io.py`.
2. **Section 15 (`7.10.0`) — Port typed chat PR merge approval (`#184`).** One-way door, alone, second-model review before merge. `hooks/merge-approval.sh`, `scripts/merge_approval.py`, `tests/test_merge_approval.py`, `hooks/hooks.json`, `approvals.py`, `guard.py`, `policy_gate.py`, `templates/dts2-harness.local.md`, `templates/policy.json`, docs, `PRIVACY.md`, `tests/test_intake.py`, `tests/test_hook_early_exits.py`.
3. **Section 16 (`8.0.0`) — Rename plugin and command prefix to `dh` (`/dh:`, `/dh-*`).** One-way door, alone, second-model review before merge. Plugin `name` becomes `dh`, commands become `/dh:<skill>` and `/dh-<skill>`, subagent types become `dh:<role>`, all 30 skills kept, `skills/fullauto/SKILL.md` keeps its exact line count, `cursor_surface.py` prunes stale `dts2-*` files, legacy migration lists updated (`state_io.py`, `composio-setup.py`, `agent-memory.py`, `lead_skills.py`), internal `dts2` branch/env/config names kept backward-compatible.
4. **Section 17 (`8.1.0`) — Add Antigravity surface generator (`agy_surface.py` -> `plugins/dts2-agy/`).** Two-way door. Generates `plugins/dts2-agy/` with all 30 skills + 28 phase files, runtime scripts/templates/profiles/docs, 8 `dh-*` agents with valid Antigravity tool names (`view_file`, `write_to_file`, `replace_file_content`, `grep_search`, `find_by_name`, `list_dir`, `run_command`, `send_message`), cross-platform Python hook bridge (`scripts/agy_hooks.py` -> `hooks/agy_dispatch.py`, exit-0 invariant, PascalCase arg normalization, `PreInvocation` warning flush) for `SessionStart`/`PreInvocation`/`PreToolUse`/`PostToolUse`/`Stop`, `bootstrap.sh`/`bootstrap.ps1` with legacy `plugins/dts2` migration, `GLOSSARY.md` row, `PRIVACY.md`, `tests/test_agy_surface.py`, and CI `--check` + portable matrix coverage.
5. **Section 18 (workflow-only PR) — Automated CI mirror to `Dobeu-tech-eco/dts2-agy-plugin`.** One-way door, alone, second-model review before merge. Adds `.github/workflows/mirror-agy-plugin.yml` (SHA-pinned, `concurrency`, `actions/checkout` token via `AGY_MIRROR_TOKEN`, `rsync --delete --exclude=.git`, `dry_run` dispatch input) and updates root `AGENTS.md`.
6. **Post-verification external step (only after PRs 1–5 merge and pass live verification on Claude Code, Cursor, and Antigravity):** Switch `Dobeu-tech-eco/dts2-marketplace` to private and transfer it from `Dobeu-tech-eco` to personal account `dobeutech`.

