# Autonomous run — Design

Date: 2026-12-30. Status: pending file review of the corrected revision. Repo: Dobeu-tech-eco/dts2-market.

The conversation approved five sections: autonomy, security, delivery, performance, and UI. This file is that design, corrected after review. It does not copy the T3 connector and it does not archive the predecessor repo. It does not authorize a run, a permission change, a merge, or an implementation.

## 1. Intent

An autonomous run can finish a review-ready pull request. A merge is a later decision, with evidence bound to one head.

Stage 2 may merge only into a named non-default integration branch. It never targets `merge.default_branch`, `main`, or `master`. On a repository whose only branch is the default branch, Stage 2 does nothing: the run stops at the review-ready pull request. Stage 3 merges into the default branch only after the preconditions in section 3, and the human merge owner still decides.

Setup inventories the workflows that already exist. It creates `.github/workflows/ci.yml` only when no current workflow covers the configured commands. This repository already covers them with `test.yml` and `release-gate.yml`, so setup does not add `ci.yml` here. Onboard opens an optimisation pull request only from runs that already succeeded. The Cursor surface prepares the pull request. It does not merge, install hooks, or hand-write the workflow.

## 2. Goals and non-goals

Goals

1. A run has three finish stages, in order: a review-ready pull request, a merge into a non-default integration branch, and a merge into the default branch.
2. Setup writes `.github/workflows/ci.yml` only when that file is missing and no existing workflow already runs the configured commands.
3. Onboard opens one optimisation pull request only when two existing successful runs supply a before time, and that pull request merges only when two existing successful runs of the changed workflow are faster.
4. The deny list, exact-head checks, and an isolation rule bound every stage.
5. Check-in shows progress, the pull request link, and whether optimisation is waiting on two runs.
6. An app that has screens gets a Mobbin review on the UI axis. The review cites screens. It does not rehost them.

Non-goals

- A product dashboard, a design-system install, or screens for this repo.
- Treating a missing dollar cost as zero. A docs-only change may proceed when the cost is logged as unknown. Any execution, pilot, or build stops when the shared quota headroom is unverified.
- Requiring a dollar cap. Spending limits are between each user and their provider. `max_usd` stays an optional setting, and an unset value never blocks a run.
- The loaded-machine test suite. It stays outside this finish line.
- Replacing `.github/workflows/test.yml`, `release-gate.yml`, or any workflow other than a missing `ci.yml` that no current workflow covers.
- Entering production credentials, changing branch protection from the agent, or detecting a deploy provider from inside the Cursor surface.
- Copying the T3 connector or the predecessor ask-expert reports.
- Starting from a slash command as consent for a later head, target, permission set, or cost.

## 3. Finish stages

1. **Review-ready pull request.** The run opens a pull request and stops. A required check passes only when its conclusion is `success` on that exact head. Skipped or neutral counts only with a recorded applicability decision made beforehand. Pending, queued, failed, canceled, timed out, missing, or stale does not pass. A success on a different revision is history, not evidence. The Cursor surface may open this pull request. It does not merge it.
2. **Integration branch.** The runtime outside the Cursor surface may merge only into a non-default integration branch, and only when every required check passes on that head and the end state status is approved. The target is named in the request. The runtime resolves it from a fresh fetch and parks when the target is missing or indeterminate. It does not fall back to the default branch. On this repository there is no such branch, so this stage does nothing.
3. **Default branch.** The same runtime merges into the default branch only when all of the following are true. The owner typed `/dts2:fullauto` for this repository, this head, and this target, and the record names the change, the limits, and the revision. Every council seat agrees. A timeout, an error, or an abstention is a disagreement and blocks the merge. The human merge owner then decides. Those preconditions are not the decision. A local full-auto flag is not the decision either: the current runtime can treat that flag as enough to merge the default branch and to skip the protection check. This design does not.

An approval does not carry to a new head, target, permission set, or cost. The run re-reviews when any of those change.

The loop still stops on a stall, a stop file, or a budget. The file `max_fullauto_loops` is 3. Unattended mode currently overwrites that value in code with 1000000. The other bounds stay: `max_turns` 80, `max_wall_minutes` 90, `max_rounds` 4, `no_progress_limit` 3, `loop.max_passes` 200, and `loop.max_hours` 24. A 200-pass, 24-hour outer bound with the loop cap overwritten is not a bounded run. No unattended run starts until the owner sets a finite loop cap or explicitly accepts that outer bound. The code must not silently replace a YAML cap. The loop guard script is not in the Cursor surface, so that surface cannot run the loop.

No unattended run starts until the default branch is protected on the server: a pull request is required, a direct push is refused, and the required checks are required on the exact head. A project deny list does not replace that rule.

## 4. CI in setup and onboard

Setup inventories `.github/workflows/` before it writes anything. When `test.yml` and `release-gate.yml` already run the configured test, lint, build, and text checks, setup does not add `ci.yml`. That is this repository. Setup writes `.github/workflows/ci.yml` only when that path is absent and no existing workflow covers those commands. The generated workflow triggers on `pull_request` and `merge_group`, with one step per command in `.harness/config.yaml`, plus `.harness/checks.sh` when that file exists. Setup does not overwrite `ci.yml`, `test.yml`, `release-gate.yml`, `RUNBOOK.md`, or anything under `ops/`.

A command that contains `${{`, a newline, or a YAML form the scaffold cannot read is left out of the file. Setup files an action item in `.harness/action-items.md` with the command key and the reason. The check is not treated as present. An unresolved action item for an omitted command blocks a Stage 2 merge and a Stage 3 merge.

Onboard looks for two existing runs whose conclusion is `success`, on comparable revisions of the workflow it would edit. It does not rerun a workflow and it does not add a manual trigger.

- Fewer than two such runs: onboard records the optimisation candidates and does not open a pull request. It does not invent a duration.
- Two or more: onboard opens one pull request on branch `sweep/ci-optimise`. The description records each before duration and their median and mean. The pull request merges only when two existing successful runs of the changed workflow are recorded the same way and the after median is lower than the before median. Otherwise it stays open or closes with a note. Candidates are dependency and tool caching, path filters, test sharding or parallel runs, dropping a job that duplicates another job, and concurrency groups that cancel a superseded run on the same branch. A flaky test stays in the run and is reported. It is not skipped. Faster alone is not enough: coverage and required check names stay.
- A path filter that would leave a required check unreported keeps the job and makes it exit early. Required check names stay stable.
- Where a generated `ci.yml` sits beside an existing workflow, pruning a duplicate job must not remove every job from `ci.yml` and must not drop a job that backs a required check name.
- Coverage of the configured commands is missing, or any required deny entry in section 5 is missing: onboard does not open the optimisation pull request and does not start an unattended merge.

## 5. Security

Setup writes the unattended deny entries into `.claude/settings.json` in the same pass as any workflow it is allowed to add. It does not remove or overwrite a deny entry that is already present. One versioned list is the source for both the writer and the onboard check. Onboard refuses the optimisation pull request and the unattended merge when any one required entry is absent, not only when the list is empty.

The required entries are:

- Force-push, deploy, publish, and printing the environment.
- Edits to `.claude/settings.json`, `.claude/settings.local.json`, `.harness/config.yaml`, and `.github/workflows/**`.
- Reads and edits of `.env`, `.env.*`, `secrets/**`, and `**/credentials*`.
- Branch-protection and repository-setting changes, a direct push to the default branch, and the hosting API calls that change those rules.

With a bare shell allowed and the sandbox off, a prefix deny is defense in depth. It is not the boundary. The boundary is server-side protection of the default branch, an OS sandbox or an isolated machine, and a token scoped to the repository.

An interactive run may leave `sandbox.opt_in` false. An unattended run starts only when `sandbox.opt_in` is true, with default-deny egress, or the run is on an isolated disposable machine with a scoped non-admin token. Otherwise the launch is refused.

The workflow file, the lessons, and the optimisation pull request contain no secrets. The Cursor surface does not install hooks and does not hand-write the permission profile.

## 6. Delivery

This repo's release is the GitHub repository. The deploy provider is none. There is no production URL and no deploy account. Delivery into the default branch follows Stage 3 even when the deploy target is none. Stage 2 does not become that delivery.

For an app the harness builds, setup records the deploy target from the interview answer. The Cursor surface does not detect a provider. A planned deploy is its own run, and it waits until the end state is approved. The agent never enters production credentials and never changes branch protection.

## 7. Performance

The optimisation pull request is the performance change. It opens with the before median from two existing successful runs and merges only when the after median, from two existing successful runs of the changed workflow, is lower. A reported dollar cost is recorded. A missing cost is recorded as unknown, never as zero. A missing cost does not block this docs-only record. It does not block an execution, a pilot, or a build either. Unverified shared quota headroom does. The loaded-machine suite is not a finish-stage check.

## 8. UI

This design adds no product screens. Check-in shows how many items are done, the pull request link, and whether optimisation is waiting on two CI runs.

This repo has no screens. Setup and onboard do not call Mobbin.

For an app that has screens, the UI review starts with a Mobbin search of that flow. The review cites the matching screens and says what the diff matches or misses. It does not copy the images. There is no dashboard and no design-system install.

## 9. Error handling

| Condition | Result |
|---|---|
| `ci.yml` already exists | Setup leaves it. |
| Existing workflows already cover the configured commands | Setup does not add `ci.yml`. |
| A command cannot be written into `ci.yml` | The command is omitted, an action item names it, and Stage 2 and Stage 3 stay blocked while that item is open. |
| Fewer than two existing successful runs | Onboard records candidates and opens no optimisation pull request. |
| The after median is not lower | The optimisation pull request stays open or closes with a note. |
| A path filter would hide a required check | The job stays and exits early. |
| Any required deny entry is missing | No optimisation pull request and no unattended merge. |
| End state is not approved | No integration-branch merge. |
| The integration target is missing, or it is the default branch | Stage 2 does nothing. The run stays at the review-ready pull request. |
| `/dts2:fullauto` is absent, a council seat does not agree, or the human merge owner has not decided | No merge into the default branch. |
| The head, target, permissions, or cost changed after approval | The earlier approval is stale. The run re-reviews. |
| Sandbox is off and the run is not on an isolated machine | The unattended launch is refused. |
| Shared quota headroom is unverified | No execution, pilot, or build. |
| Cursor surface blocks the scaffold script | The surface records the block and does not hand-write the workflow. |

## 10. Tests

1. A repo whose commands are uncovered and that has no `ci.yml` gains one that triggers on `pull_request` and `merge_group`.
2. This repo, and any repo whose current workflows already cover the commands, does not gain `ci.yml`. An existing `ci.yml` or `test.yml` stays byte for byte.
3. A command the scaffold cannot parse is absent from `ci.yml`, present as an action item, and blocks Stage 2 and Stage 3 while that item is open.
4. Onboard with fewer than two existing successful runs opens no optimisation pull request.
5. Onboard with two existing successful runs opens one pull request whose description has both before durations and their median and mean, does not rename a required check, does not rerun a workflow, and is not merged unless two existing successful runs of the changed workflow have a lower after median.
6. A proposed path filter that would hide a required check keeps that job. Pruning duplicates does not empty `ci.yml` or drop a required check name.
7. A merge is refused when a required check is not `success` on the exact head, when a skip has no recorded applicability decision, or when the end state is not approved. A skip from a missing tool or an unreadable diff blocks. A record from another commit does not count.
8. A merge into the default branch is refused without `/dts2:fullauto` for that head, agreement from every council seat, and a decision by the human merge owner. A timeout, an error, or an abstention blocks it.
9. An app with screens has a Mobbin citation in the UI review and does not rehost the images. This repo's setup and onboard do not call Mobbin.
10. Setup adds every required deny entry and does not remove one that was already there.
11. Onboard refuses the optimisation pull request and the unattended merge when any one required deny entry is missing, and the settings file is itself denied to the agent.
12. An unattended launch without `sandbox.opt_in: true`, and without an isolated machine and a scoped non-admin token, is refused.
