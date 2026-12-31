> Directory edition: do not run bundled scripts or hooks, a package launcher, or a download piped into a shell. Do not read tokens or credential files from the machine. Carry out the step with Read, Edit, Grep, Glob, and git or gh, and write the files the step names. Do not install outside skills: where a step says to install one, use it only if it is already installed, and otherwise do that work yourself.

# autopilot - full auto

`/dts2:fullauto off` and `/dts2:fullauto status`: the hook has done it; print its line and stop. No `.harness/` in this repo: run `/dts2:setup` first, the one part that needs the owner.

`python3 -I "${CLAUDE_PLUGIN_ROOT}/scripts/approvals.py" full-auto status` says `on`: this page applies. It says `off`: print the reason the hook gave, or `Full auto is off: type /dts2:fullauto in Claude Code, or run approvals.py full-auto on in your own terminal`, and run with the one upfront confirmation of section 0.

The owner turned it on for this repo by typing `/dts2:fullauto`. That one act is the approval for every plan, build, pull request and merge of the run, the default branch included.

Never ask, wait or end the turn for an answer. Where another file of this plugin says ask, confirm, show and wait, or fall back to a person, do what this table says.

| Moment | Do this |
|---|---|
| Upfront confirmation (section 0 step 5), merge target is the default branch | Ask nothing. `merge-go` and `merge-go-step` accept the default branch without the recorded yes. |
| Plan checkpoint, ship checkpoint, a new lane | The vote decides (section 1). |
| The start, and each time a lane, step or review ends | Start every ready item at once: `${CLAUDE_PLUGIN_ROOT}/templates/discipline.md` Rule 9.10. |
| Newer plugin version, newer or missing companion skill | Stay on the installed version and go on: with full auto on, `skills-check.py --fix` starts no upgrade. List it in the final report. |
| Uncommitted changes at the start (`ensure-run` makes one itself, in `.harness/config.yaml`) | Leave them alone: never stash, commit, reset or edit them. Lanes build in their own worktrees from the fetched base. Name the files in the report. |
| Fewer than three frontier providers | Keep three seats; the rule of three providers does not apply. Fill the empty seats with other models of the usable providers, each resolved to its full model id first. No two seats may resolve to one id, and none to the Chairman's (`chairman-resolution.json`) or an alias of it. Print `Panel: <seats> (<n> provider(s))`. |
| A voter fails and no other provider is left | Seat another model by the same rule. No distinct model left: park the step. |
| The base requires no checks | Merge when every check on the head is green. The merge gate verifies it. A repo with no CI for pull requests merges on the run's own checks and vote, ten minutes after the PR last changed when it has other workflows. A PR that starts no workflow in a repo that has PR CI is parked for the owner. |
| Pull request checks are red | Fix rounds as usual. Never merge red. |
| Third send-back, review or fix cap reached, `team_charter.py review-cap` says escalate | Get the second opinion, then park the lane with the reason. The other lanes go on. |
| `deploy.status: planned` in the end state | Build the production target as one of the steps, up to the pull request. The deploy itself parks. Do not ask before the next step. |
| `stop-check` lists `deferred` items (added after the first plan) | Finish the frozen set, then start one new run (new stamp) for the items the owner or the end state added. Items this run added itself go in the report, not into another run. |
| Context guard message, or the context is getting full | Write the handoff, then go on with `autopilot resume`. Do not re-run setup unless `scope-check.py` says the folder is wrong. |
| No pull request can be opened (`gh` missing or signed out, or `origin` is not on GitHub) | Say it before the first build and file one action item. Build, vote and commit every item anyway, and end with the branches ready to merge. Never merge without a pull request. |
| A value only the owner has | Section 4: wire it by name, mock it in tests, file the item, go on. |
| A step would run a deploy command, delete data, spend money, force-push or touch `do_not_touch` | Park that step with an action item and go on with the rest. |
| Gap research wants a model call while a foreground call is queued or running | Background research gets at most one slot (`model_call.py`: zero when `max_model_calls` is 1 or less) and never waits. Not admitted means the proposal queues for the head as a later entry, not that the run blocks. |
| The repo opted in to the OS sandbox and it cannot start | `ensure-run` turns it off for this repo and prints why. Go on, and put that line in the report. Without the opt-in there is no sandbox. |
| A tool, guard or merge is refused | Never route around it. Do it another allowed way, or park the step and go on. |

The run ends only when every item is done or parked, `loop_guard.py` returns a stall or STOP, or the owner stops it. Then print the final report (section 5), parked items first, each with the one thing the owner has to do.

The owner turns it off with `/dts2:fullauto off`.
