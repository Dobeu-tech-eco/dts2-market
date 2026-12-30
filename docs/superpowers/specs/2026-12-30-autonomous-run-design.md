# Autonomous run — Design

Date: 2026-12-30. Status: pending file review. Repo: Dobeu-tech-eco/dts2-market.

The conversation approved five sections: autonomy, security, delivery, performance, and UI. This file is that design. It does not copy the T3 connector and it does not archive the predecessor repo.

## 1. Intent

An autonomous run can finish. It opens a green pull request, merges that feature branch when the checks are green and the end state is approved, and merges the default branch only after the owner types `/dts2:fullauto` and every seat on the panel agrees.

Setup creates CI when `.github/workflows/ci.yml` is missing. Onboard opens the optimisation pull request after two finished runs of that workflow. The Cursor package prepares the pull request. It does not merge, install hooks, or hand-write the workflow.

## 2. Goals and non-goals

Goals

1. A run has three finish stages, in order: green pull request, feature-branch merge, default-branch merge.
2. Setup writes `.github/workflows/ci.yml` from the repo commands when that file is missing.
3. Onboard opens one optimisation pull request after two finished runs, with a before-and-after wall clock.
4. The deny list, the required checks, and the sandbox opt-in rule bound every stage.
5. Check-in shows progress, the pull request link, and whether optimisation is waiting on two runs.
6. An app that has screens gets a Mobbin review on the UI axis.

Non-goals

- A product dashboard, a design-system install, or screens for this repo.
- A dollar-cost gate. A missing cost does not block a pull request or a feature-branch merge.
- The loaded-machine test suite. It stays outside this finish line.
- Replacing `.github/workflows/test.yml` or any workflow other than a missing `ci.yml`.
- Entering production credentials, changing branch protection, or detecting a deploy provider from inside the Cursor package.
- Copying the T3 connector or the predecessor ask-expert reports.

## 3. Finish stages

1. **Green pull request.** The run opens a pull request. A required check is green only when its result is pass or skip. The Cursor package may open this pull request. It stops there.
2. **Feature branch.** The runtime harness, outside the Cursor package, merges the feature branch when every required check is green and the end state status is approved. The default branch is not the target.
3. **Default branch.** That same runtime merges the default branch only after the owner types `/dts2:fullauto` and every seat on the panel agrees. The agent does not turn full-auto on.

The loop guard still stops the run on a stall, a stop file, or the loop budget. Unattended mode lifts only the fullauto loop cap. Turn, wall-clock, and round caps stay.

## 4. CI in setup and onboard

Setup writes `.github/workflows/ci.yml` when that path is absent. The workflow triggers on `pull_request` and `merge_group`, with one step per command in `.harness/config.yaml`, plus `.harness/checks.sh` when that file exists. Setup does not overwrite `ci.yml`, `test.yml`, `RUNBOOK.md`, or anything under `ops/`.

A command that contains `${{`, a newline, or a YAML form the scaffold cannot read is left out of the file. Setup files a Decisions action item with the command key and the reason. The CI check is not treated as present for that command.

Onboard looks for two finished runs of the workflow it would edit.

- Fewer than two runs: onboard records the optimisation candidates and does not open a pull request. It does not invent a duration.
- Two or more runs: onboard opens one pull request on branch `sweep/ci-optimise`. The description includes the wall clock of those runs as the before time. The pull request merges only after two finished runs of the changed workflow are written into the description as the after time. Until then it stays open. Candidates are dependency and tool caching, path filters, test sharding or parallel runs, dropping a job that duplicates another job, and concurrency groups that cancel a superseded run on the same branch. A flaky test stays in the run and is reported. It is not skipped.
- A path filter that would leave a required check unreported keeps the job and makes it exit early. Required check names stay stable.
- `ci.yml` or the deny list is missing: onboard does not open the optimisation pull request and does not start an unattended merge.

## 5. Security

Setup writes the unattended deny list into `.claude/settings.json` in the same pass as the workflow. The deny list covers force-push, deploy, publish, and printing the environment. It does not overwrite a deny entry that is already present. Onboard refuses the optimisation pull request and the unattended merge when `ci.yml` or the deny list is missing.

The sandbox stays off unless `.harness/config.yaml` sets `sandbox.opt_in` true. The workflow file, the lessons, and the optimisation pull request contain no secrets. The Cursor package does not install hooks and does not hand-write the permission profile.

## 6. Delivery

This repo's release is the GitHub repository. The deploy provider is none. There is no production URL and no deploy account.

For an app the harness builds, setup records the deploy target from the interview answer. The Cursor package does not detect a provider. When the target is none, delivery is stage 1 and stage 2 of this design. A planned deploy is its own run, and it waits until the end state is approved. The agent never enters production credentials and never changes branch protection.

## 7. Performance

The optimisation pull request is the performance change. It opens with the before wall clock from two real runs and merges only after two real runs of the changed workflow supply the after wall clock. A run that reports a dollar cost records that cost. A run that does not report one leaves the cost empty. The loaded-machine suite is not a finish-stage check.

## 8. UI

This design adds no product screens. Check-in shows how many items are done, the pull request link, and whether optimisation is waiting on two CI runs.

This repo has no screens. Setup and onboard do not call Mobbin.

For an app that has screens, the UI review starts with a Mobbin search of that flow. The review cites the matching screens and says what the diff matches or misses. There is no dashboard and no design-system install.

## 9. Error handling

| Condition | Result |
|---|---|
| `ci.yml` already exists | Setup leaves it. |
| Another workflow, such as `test.yml`, exists | Setup does not replace it. It writes `ci.yml` only when that exact path is missing. |
| A command cannot be written into `ci.yml` | The command is omitted and a Decisions item names it. |
| Fewer than two finished runs | Onboard records candidates and opens no optimisation pull request. |
| A path filter would hide a required check | The job stays and exits early. |
| Deny list or `ci.yml` missing | No optimisation pull request and no unattended merge. |
| End state is not approved | No feature-branch merge. |
| Owner has not typed `/dts2:fullauto`, or a panel seat disagrees | No default-branch merge. |
| Cursor gate blocks the scaffold script | The package records the block and does not hand-write the workflow. |

## 10. Tests

1. A repo with no `ci.yml` gains one that triggers on `pull_request` and `merge_group`.
2. A repo that already has `ci.yml` or `test.yml` keeps those files byte for byte. A missing `ci.yml` may still be added beside `test.yml`.
3. A command the scaffold cannot parse is absent from `ci.yml` and present as a Decisions item.
4. Onboard with one finished run opens no optimisation pull request.
5. Onboard with two finished runs opens one pull request whose description has the before wall clock, does not rename a required check, and is not merged until two runs of the changed workflow supply the after wall clock.
6. A proposed path filter that would hide a required check keeps that job.
7. Feature-branch merge is refused when a required check is not pass or skip, or when the end state is not approved.
8. Default-branch merge is refused without `/dts2:fullauto` and agreement from every panel seat.
9. An app with screens has a Mobbin citation in the UI review. This repo's setup and onboard do not call Mobbin.
