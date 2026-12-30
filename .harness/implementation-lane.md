# Autonomous-run implementation lane

Date: 2026-12-30. Status: parked. Frozen scope: `docs/superpowers/specs/2026-12-30-autonomous-run-design.md` at `e8bd6fc`. This file does not start a run.

The Cursor surface blocked `approvals.py`, `lanes.py`, `loop_guard.py`, and `unattended.py`. Those scripts were not imitated. `.harness/end-state.md` stays pending approval. The six pull requests in `.harness/plan.md` are outside this lane.

Stage 2 does nothing on this repository: there is no non-default integration branch. Stage 3 stays with the human merge owner. A local full-auto flag is not that decision.

## Parked before any item runs

- The end state is not approved, so no integration-branch merge.
- `max_usd` is unset. A missing dollar cost stays unknown. No execution, pilot, or build.
- `sandbox.opt_in` is false. An unattended launch needs that opt-in with default-deny egress, or an isolated disposable machine with a scoped non-admin token.
- The file loop cap is 3 and unattended code overwrites it with 1000000. No unattended run starts until the owner sets a finite cap or accepts the 200-pass, 24-hour outer bound.
- Server-side protection of the default branch is a precondition, and it is absent. On 2026-12-30 GitHub returned `Branch not protected` for `main`, and the only active rules cover repository names and transfers. This lane does not change it.
- `merge.target` in `.harness/config.yaml` is `dev`, and the remote has no `dev` branch. The comment on that key says a run then merges into the default branch. Section 3 of the spec says to park instead. Settle this before any unattended run.
- This repository does not gain `.github/workflows/ci.yml`. `test.yml` and `release-gate.yml` stay as they are.

## Items

Ready means a later docs or test change that does not merge, spend, or change permissions. Nothing below is started.

| Item | Mark | Why |
|---|---|---|
| 1. Uncovered repo with no `ci.yml` gains one on `pull_request` and `merge_group` | parked | Writes a workflow. The Cursor surface does not hand-write it. This repo is not that case. |
| 2. This repo does not gain `ci.yml`; existing workflow files stay | ready | Assertion only. No workflow edit. |
| 3. Unparseable command becomes an action item and blocks Stage 2 and Stage 3 | parked | Merge block. End state is not approved. |
| 4. Fewer than two existing successful runs opens no optimisation pull request | ready | Record only. Do not invent a duration. |
| 5. Two successful runs record before durations, median, and mean; merge only if the after median is lower | parked | Needs two existing successes and a merge rule. No rerun and no manual trigger. |
| 6. A path filter keeps a required check; pruning does not empty `ci.yml` | parked | Workflow edit. |
| 7. Exact-head `success`, a recorded applicability decision, and an approved end state | parked | Merge refusal. A skip from a missing tool blocks. Another commit does not count. |
| 8. Default-branch merge needs `/dts2:fullauto` for that head, every council seat, and the human merge owner | parked | A timeout, error, or abstention blocks. The flag is not the decision. |
| 9. This repo does not call Mobbin | ready | No screens. An app with screens cites matches and does not rehost images. |
| 10. Add required deny entries without removing one | parked | Edits `.claude/settings.json`. |
| 11. Refuse optimisation and unattended merge when any required deny entry is missing | parked | The settings file has to be denied to the agent. |
| 12. Refuse an unattended launch without sandbox opt-in or an isolated scoped machine | parked | Sandbox is off and `max_usd` is unset. |

## Stops recorded

`lanes.py shutdown`, `lanes.py report`, and `loop_guard.py sweep` returned `BLOCKED unsupported-runtime-script`. The lane stops here. No pull request from this lane is merged by the lane.
