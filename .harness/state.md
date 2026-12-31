# Harness state

Append entries as `- <date> <text>`.

## Decisions

- 2026-12-30 autonomous-run implementation lane recorded in .harness/implementation-lane.md and parked: end state still pending approval, no merge, no spend, no permission change
- 2026-12-30 unattended fullauto lane configured: autonomy unattended in .harness/config.yaml and .claude/dts2-harness.local.md, loop file at .claude/loop.md
- 2026-12-29 shipped PR #9 (docs: record the lead-decides autonomy roadmap), receipt .harness/runs/ship-20261229-roadmap/receipt.md; cleanup 0 branches, 0 PRs closed, 0 folded
- 2026-12-30 owner approved the end state as written and chose: lanes merge into dev only, sandbox on, loop cap 3, no launch yet. Six lanes are drafted in .harness/lanes-draft.json
- 2026-12-30 owner ruled that no dollar cap is required: spending limits are between each user and their provider. max_usd stays optional, and the design no longer requires it. This replaces the max_usd stop in .harness/implementation-lane.md
- 2026-12-31 feature dh-rename-and-agy-surface added: sections 14, 15, 16, 17, 18 (owner approved plan)

## Failures and escalations

- 2026-12-30 fullauto implementation lane: Cursor blocked approvals.py, lanes.py, loop_guard.py, and unattended.py. The outside seat could not reach the repository, so the lane file was written in this checkout and left unmerged
- 2026-12-29 fullauto parked: lanes.py and loop_guard.py are not in the Cursor package

## Done

- 2026-12-29 roadmap recorded in .harness/end-state.md and .harness/plan.md, PR #9

## Open items

- Council split routing is edited in the working tree and not in PR #9
