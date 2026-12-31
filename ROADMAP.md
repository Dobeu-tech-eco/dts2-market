# Roadmap

What is still to do, and why. Finished work is in the [plugin changelog](plugins/dts2-runtime/CHANGELOG.md), not here.

## For people

This is a list of open work, not a promise. There are no dates. Items near the top help the most people. To suggest something or say an item matters to you, [open an issue](https://github.com/Dobeu-tech-eco/dts2-market/issues).

## For agents

- List only work that is not done. When an item ships, delete its row in the same pull request and add the change to the changelog.
- Every row needs a reason. Check each row against the code before you add or keep it.
- Never describe an unfixed security problem here. Follow [SECURITY.md](SECURITY.md).

## First use

| Item | Why |
|---|---|
| A shorter first setup | The full interview is a lot to ask before the first result. |
| Offer setup before the optional Composio question in `/dts2:go` | A new repo is asked about an add-on first. |
| Ask before setup installs the code review skill | It is the one thing setup installs before you answer anything. |
| A small practice project | It lets people try a run without risking real code. |
| One question for a teammate who clones a repo that already uses `dts2` | They get the prompt queue and logs, but not the repo's own checks, and nothing tells them why. |
| A repo check in `doctor.py` | It checks the machine only. It could say why a setting or an approval has no effect in this repo. |

## Commands

| Item | Why |
|---|---|
| Replace the `setup-pre-commit` companion skill | Its publisher no longer offers it, so the daily check lists it as failed. |
| Remove `/dts2:ship` | It was kept for one release after `/dts2:deliver` replaced it. |
| Decide whether `dpp`, `dpp-full` and `fullauto` should be one command | They run the same skill with different settings, and the names say little to a new user. |
| Rename plugin and commands from `/dts2:` / `/dts2-*` to `/dh:` / `/dh-*` (`8.0.0`) | Standardizes the command prefix across Claude Code, Cursor, and Antigravity while keeping all 30 skills intact. |

## Trust and data

| Item | Why |
|---|---|
| One command that shows and deletes what `dts2` has stored | Notes and logs stay until you find and delete them. |
| Remove old logs after a set time | Nothing expires today. |
| Publish what a run costs, measured on real tasks | The README cannot answer that question yet. |
| Compare `dts2` with plain Claude Code on the same tasks | There is no measured evidence either way. |
| A CI job that checks for a change receipt | The hooks run only on machines that have `dts2`, so a team cannot require a receipt yet. |
| Ask before the git knowledge store takes over a folder that already holds files | It is meant for a new, empty folder, and setup does not check. |
| Remember deletions in the Cloudflare knowledge store | A deleted entry comes back at the next sync. |

## Hooks

| Item | Why |
|---|---|
| Allow the first push to a remote with no branches | A person has to do it by hand today. |
| One user setting that keeps the check and fleet hooks to repos that use `dts2` | Today you switch them off repo by repo. |

## Platforms

| Item | Why |
|---|---|
| Run each agent profile once and record the result | Some profiles were written from documentation only. [Runtimes](plugins/dts2-runtime/docs/RUNTIMES.md) says which. |
| Test `install.ps1` in the Windows CI job | It has no automated test. |
| Detect GitHub Copilot by its own command | It counts as installed when only `gh` is. |
| Install the released version on a Mac and in the desktop app, and run one command in each | The last full install check ran on Linux only. |
| Generate the Antigravity surface (`plugins/dts2-agy/`) and auto-mirror to `dts2-agy-plugin` | Keeps Antigravity skills, agents, rules, and hooks in lockstep with `plugins/dts2-runtime/` without separate manual updates. |

## Upkeep

| Item | Why |
|---|---|
| Tag releases | The repository has none, so a version cannot be linked or pinned by tag. |
| Move settings and environment variables out of the plugin README | It is both a first page and a full manual, which makes it long for both. |
| Read the new marketing context file name in `/dts2:gtm` | The upstream skills now write `.agents/product-marketing.md` and treat the old name as legacy. |
| Read the date once in `build_receipt` (`sdk/dts2-run.py`) | It reads the date twice, so a receipt written exactly at midnight can show two dates. |
| Run the full test suite on a heavily loaded machine | The tests should no longer depend on speed, but that run was never finished. |
| Start the release gate in a merge queue too | The workflow runs on pull requests only, so a queue that requires it would wait forever. It matters once the repo uses a queue. |
