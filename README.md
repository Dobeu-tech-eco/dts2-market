# dts2: a Claude Code harness for planned, reviewed pull requests

`dts2` is a free Claude Code plugin that turns one task into a planned, built, reviewed and tested pull request, on its own once you have set it up, or with your yes at each step.

[<img src="brand/dobeu-horizontal.png" alt="Dobeu Tech Solutions LLC" width="180">](https://dobeu.net)

![License: MIT](https://img.shields.io/badge/license-MIT-5A4FAB)
![Version 8.1.0](https://img.shields.io/badge/version-8.1.0-6B5CE7)

## For people

**Use it if** you are a developer or small team already on Claude Code, and you want larger changes (several files, several steps) done the same careful way each time.

**Skip it if** your task fits in one prompt, you do not use Claude Code or GitHub, you do not want a plugin that can refuse a git command, or the built-in `/code-review` and pull request features of Claude Code already do what you need.

Begin with [Quick start](#quick-start). After that, the [guide](plugins/dts2-runtime/docs/GUIDE.md) says which command to use when, and the [plugin README](plugins/dts2-runtime/README.md) is the full manual.

## Quick start

You need Claude Code with plugin support, `git` 2.38 or newer, Python 3.10 or newer, and the `gh` CLI signed in to GitHub. On Linux, WSL and Docker, `/dh:run` also needs `bubblewrap` and `socat` (Debian or Ubuntu: `sudo apt install bubblewrap socat`).

Type these inside Claude Code, one at a time:

```
/plugin marketplace add Dobeu-tech-eco/dts2-market
```

```
/plugin install dh@dts2-market
```

Restart Claude Code. **Your next step is one command:**

```
/dh:onboard
```

It explains the roles and commands, then tells you where to start. It asks before it adds anything to your project. If you also have other AI coding tools installed, it offers to copy the current `dts2` skills to them and asks first ([details](#what-it-changes-on-your-machine)).

Then set a project up and let it work:

| Step | Type | What happens |
|---|---|---|
| 1. Once per project | `/dh:setup` | It asks what "done" means for this project and writes it down. This is the part that needs you. |
| 2. From then on | `/dh:fullauto` | It plans, builds, reviews, tests and merges everything on that list, without stopping to ask. |
| When you want to watch | `/dh:run <task>` | One task. You approve the plan and the result. |

**Typing `/dh:fullauto` is your approval.** In that project it uses every tool without asking, and merges its own pull requests when every check is green, into your main branch too. If a merge there puts your site live, it will go live. It never force-pushes, runs deploy commands, reads GitHub secrets or merges a failing change. Anything it cannot do is left for you in a list. Unattended runs are not sandboxed by default: a command can reach anything your user account can. To turn Claude Code's sandbox on, set `opt_in: true` under `sandbox:` in `.harness/config.yaml`. `/dh:fullauto off` ends it.

## See real output

This is what three of the scripts inside `dts2` print. No AI model ran, so this shows the checks around the work, not a full session. It was captured on 2026-12-28, from the root of a clone of this repository.

```console
# 1. How far along is the project? This is the script behind /dh:check-in.
$ python3 plugins/dts2-runtime/scripts/check-in.py --from docs/assets/demo/end-state.md
3 of 7 complete (42%)
[x] section 1: data model
[x] section 2: create a short link
[x] acceptance: a long link returns a short code
[ ] section 3: redirect to the long link
[ ] section 4: rate limit
[ ] acceptance: an unknown code returns 404
[ ] acceptance: the 11th request in a minute returns 429

# 2. The agent tries `git push --force origin main`. The hook answers.
$ python3 plugins/dts2-runtime/scripts/policy_gate.py --cwd . < docs/assets/demo/force-push.json \
    | jq -r .hookSpecificOutput.permissionDecisionReason
dts2-harness policy: force-push: force-push is denied; add a normal commit instead

# 3. Do the pipeline rules hold? Five fixtures, with fake claude and gh programs.
$ python3 plugins/dts2-runtime/evals/run.py | grep PASS
clean-fix: PASS tokens 1600 (+0) wall_ms 1861 (+1367)
lane-overlap: PASS tokens 1050 (+0) wall_ms 838 (+442)
one-fix-round: PASS tokens 3300 (+0) wall_ms 1270 (+597)
split-vote: PASS tokens 1350 (+0) wall_ms 1108 (+531)
stale-lease: PASS tokens 900 (+0) wall_ms 1263 (+669)
```

The sample project is made up and lives in [docs/assets/demo](docs/assets/demo). The token numbers in part 3 are scripted, and the times change from machine to machine. Part 2 also adds a line to `.harness/policy-gate.log`, which you can delete. You can also [play this output as a 34-second animation](docs/assets/demo.svg). It plays once and has the same text.

## What it changes on your machine

| When | What changes |
|---|---|
| You install it | Its hooks run in every project. They check git and deploy commands, and run your type check and lint on changed files when a turn ends. In a repo where someone set up `dts2` they also save a handoff note, and log the reason for each refused command, in `.harness/`. If version 7.0.0 or older turned the sandbox on in `.claude/settings.local.json`, the next session turns it off, after a backup. Some state goes in `~/.dts2/`. |
| You run `/dh:onboard` | It copies the `dts2` plugin and your personal skills to other AI coding tools it finds, in `~/.codex/` for Codex and `~/.dts2/agent-plugins/` for the rest. It asks first, and moves any skill it replaces into that tool's `skills-archive` folder. |
| You run `/dh:setup` in a repo | The first time, it installs a code review skill and shows what it finds. After you approve the end state, it writes `.harness/`, `.claude/dts2-harness.local.md`, lines in `.gitignore`, a marked block in `CLAUDE.md` or `AGENTS.md`, and starter CI and runbook files where none exist. |
| You run `/dh:run` | It installs companion skills into the project with `npx`, if you have Node.js. About once a day it checks for a new `dts2` version and installs it. It also writes a permission profile to `.claude/settings.local.json`, so nothing in this repo asks for permission any more: every tool is allowed, and a short list of dangerous commands is refused. Commands are not sandboxed by default, so one can reach anything your user account can; `opt_in: true` under `sandbox:` in `.harness/config.yaml` turns Claude Code's sandbox on. It keeps a backup next to it. |
| You type `/dh:fullauto` in a repo | It also saves your approval in `.claude/settings.local.json`: runs may merge green pull requests, into the default branch too. `/dh:fullauto off` removes it and puts the permission prompts back. |

It does not send your code, prompts or usage to Dobeu ([privacy](PRIVACY.md)). To turn the hooks off in one repo, set `enabled: false` in `.claude/dts2-harness.local.md`. That works only while git does not track the file.

### Update

```
/plugin marketplace update dts2-market
claude plugin update dh@dts2-market
/reload-plugins
```

The first line refreshes the catalog. The second one, typed in a terminal, moves the installed plugin. For a project-scope install, run it from the project directory.

### Undo

```
/plugin uninstall dh@dts2-market
/plugin marketplace remove dts2-market
```

This removes the plugin and its hooks. The files in the table above stay until you delete them. In `CLAUDE.md` and `AGENTS.md`, delete the block between `<!-- dts2:start -->` and `<!-- dts2:end -->`.

Uninstalling does not remove the permission profile that `/dh:run` wrote. In each repo where you ran it, copy the `.claude/settings.local.json.bak-<time>` file from before your first run back over `.claude/settings.local.json` (use the oldest one; this drops anything added to the file since), or delete the `permissions` and `sandbox` entries the run added. If there is no backup, the run created the file. Also remove the line `autonomy: unattended` from `.claude/dts2-harness.local.md` and from `.harness/config.yaml`.

### Next to `dt` from dts2-marketplace

Both plugins can be installed. The commands do not clash: here they are `/dh:<command>`, there `/dt:<command>`. They share the `.harness/` folder, `.claude/dts2-harness.local.md` and `~/.dts2/`. While both are enabled, the hooks of both run. To use only this one in a repo, run `claude plugin disable dt@dts2 --scope local` there.

## What it costs

`dts2` is free. The AI usage is not: every run uses your own Claude plan or API account, and a run starts several agents, so expect it to use more than a single chat on the same task. We have not published measured costs per run.

Builders use the cheapest capable model, and the most expensive models are kept for planning, advice and sign-off. For parallel runs you can set a dollar cap (`max_usd`) in `.harness/config.yaml`. It counts Claude spend only.

## From Jeremy

This started as a passion project and became the orchestrator I use to take work from init to ship. I was not planning to release it. It paid off in my own productivity, so I am putting it out. I hope it helps. Edits are welcome.

I tested it on T3. The roster also marks these as verified in my use: Claude Code, OpenAI Codex, and OpenCode. I have also run the Grok review and builder commands, but I have not confirmed their model ids yet. Parallel runs are set up for Linux, macOS, WSL, and Docker.

This repository is the Claude Code plugin marketplace for that product. It carries one plugin: `dts2`, the harness. It is for developers and small teams who already use Claude Code and want a repeatable way to run larger changes.

You approve an end state once. Separate roles plan, build, review and verify the work, and every run ends with a receipt and a pull request. Single-file fixes do not need it.

## For agents

If you are an AI coding assistant working in this repository, read [AGENTS.md](AGENTS.md) before you change anything. The short version:

- Edit `plugins/dts2-runtime`. `plugins/dts2-harness`, `.cursor/` and the skills and commands under `plugins/dt-cursor` are generated from it. Regenerate them; do not edit them by hand.
- Run the tests and both generator checks before you commit.
- Branch from `main` and open a pull request to `main` with the template. Only roadmap lanes use `dev`. `/dh:deliver` picks `dev` when it exists, so name the base for other work: `/dh:deliver main`.
- Merge by merge commit only. Never force-push.
- This repository is public. Keep private repository names, client names and credentials out of files, commit messages and pull request text.

Most documentation pages also have a "For agents" section with the rules that apply to that page.

## How it works

1. **Agree what done means.** `/dh:setup` interviews you and writes the end state, the description of done that you approve once per repo.
2. **Plan.** `/dh:run <task>` sizes the job, and a lead splits it into sections with separate files. You answer `approve`, `edit` or `stop`.
3. **Build.** Builders work on their own files, at the same time when the job is big enough.
4. **Check.** Reviewers read the change and a verifier runs your build, type, lint and test commands. Builders never review their own work.
5. **Commit.** You see a receipt: what was tested, what could break, and how to roll back. It commits only on your yes, and it does not push.
6. **Open the pull request.** `/dh:deliver` checks the branch again, scans for secrets, pushes it and opens the pull request with the receipt. It never merges.

With `/dh:run`, merging stays with you: the hooks refuse a merge until you have approved it. With `/dh:fullauto`, a vote of three AI models replaces your answers at the plan and before the merge, and typing the command was the approval. `/dh:autopilot` and `/dh:dpp` work the same way on the steps you name.

If a session closes, `/dh:run resume` continues from the handoff file. `/dh:check-in` shows `N of M complete` at any time and changes nothing.

There are 8 roles: lead, builder, fixer, reviewer, verifier, scout, auditor and incident-reviewer. There are 29 commands. The `skills/` folder holds 30, because `/dh:ship`, the old name of `/dh:deliver`, still works for one more release. The [glossary](GLOSSARY.md) explains the words.

## Known limits

- The hooks help an honest agent avoid mistakes. They are not a lock. Protect your main branch on GitHub too.
- `/dh:fullauto` is as good as your list of what "done" means and your tests. Start with a project that has both, and that you can roll back.
- The vote is strongest with three AI providers signed in. With fewer, the seats go to different models of the ones you have.
- In a new, empty repo, do the first push yourself in your own terminal (`git push -u origin main`). The hooks can refuse it, and no approval covers it.
- The hooks need `python3`. If it is missing, the merge and command checks do not run, and `dts2` says so when a session starts.
- Unattended and parallel runs are not sandboxed by default: a command can reach anything your user account can. `opt_in: true` under `sandbox:` in `.harness/config.yaml` turns the sandbox on (Linux, macOS, WSL or Docker; native Windows has none, so parallel runs there then need your written approval).
- Login state for gemini, grok, muse and opencode is self-reported by you. The harness cannot verify it.
- Impeccable and marketing-skills are external plugins. The harness uses them when installed and does not bundle them.
- If your WSL `claude` command wraps the Windows `claude.exe`, install once from Windows. Install inside WSL only when you run the native Linux CLI there.

## Other editions

- **Cursor:** [plugins/dt-cursor](plugins/dt-cursor/README.md) is a separate, smaller package. Commands are written `/dh-<name>` there, not `/dh:<name>`. It does not merge, install hooks or start paid runs.
- **Antigravity:** [plugins/dts2-agy](plugins/dts2-agy/README.md) is the generated Antigravity surface (`agy_surface.py`). It ships all 30 `/dh:<name>` skills, 8 `dh-*` subagents, cross-platform lifecycle hooks (`hooks.json` + `hooks/agy_dispatch.py`), runtime scripts, and `bootstrap.sh` / `bootstrap.ps1`.
- **Instruction edition:** `plugins/dts2-harness` is a generated copy for the Claude plugin directory, where the plugin is listed as DTS2: Init to Ship Auto Agent Orchestrator. It has the skills and roles, without hooks or scripts.

## Where to go next

| Read | For |
|---|---|
| [Guide](plugins/dts2-runtime/docs/GUIDE.md) | Which command to use when, and how to talk to the harness |
| [Plugin README](plugins/dts2-runtime/README.md) | The manual: settings, all commands, safety, troubleshooting |
| [Command reference](plugins/dts2-runtime/docs/COMMANDS.md) | Exact invocation of every command |
| [Architecture](plugins/dts2-runtime/ARCHITECTURE.md) | How the parts fit together, for maintainers |
| [Glossary](GLOSSARY.md) | One meaning for each word the harness uses |
| [Plugin changelog](plugins/dts2-runtime/CHANGELOG.md) | Every release, newest first |
| [Marketplace changelog](CHANGELOG.md) | Marketplace-level changes |
| [Roadmap](ROADMAP.md) | What is still to do, and why |
| [Contributing](CONTRIBUTING.md) | What is wanted, how to set up and test |
| [Security](SECURITY.md) | How to report a security problem privately |

## Acknowledgements

dts2 builds on patterns from these projects. We learned from them and wrote our own implementation. No code was copied. The full credit register, with each publisher's repository and license, is in [skills-bundled](skills-bundled/README.md).

- [oh-my-claudecode](https://github.com/Yeachan-Heo/oh-my-claudecode) (MIT, Yeachan Heo): the deep-interview pattern behind the end-state interview.
- [Impeccable](https://github.com/pbakaus/impeccable) (Apache-2.0, Paul Bakaus): the critique and polish pattern behind the finish pass.
- [marketingskills](https://github.com/coreyhaines31/marketingskills) (MIT, Corey Haines): the go-to-market sequence behind `gtm`.
- [mattpocock/skills](https://github.com/mattpocock/skills) (MIT, Matt Pocock): companion skills installed into the project, not copied here.
- [warpdotdev/common-skills](https://github.com/warpdotdev/common-skills) (MIT, Denver Technologies, Inc.): `resolve-merge-conflicts`.
- [obra/superpowers](https://github.com/obra/superpowers) (MIT, Jesse Vincent): the `test-driven-development` skill recommended by slug.
- [wshobson/agents](https://github.com/wshobson/agents) (MIT, Seth Hobson): the database skills recommended by slug.
- [anthropics/skills](https://github.com/anthropics/skills/tree/main/skills/frontend-design) (Apache-2.0 on `frontend-design`): the frontend skill recommended by slug.

## More from Dobeu Tech Solutions

- [StatMiner](https://github.com/dobeutech/statminer): a web app that asks several AI models at once and adds public data.
- [Super RAG MCP](https://github.com/Dobeu-tech-eco/super-rag-mcp): self-hosted search over local and cloud documents, exposed as an MCP server.
- [Claude Harness (minimal)](https://github.com/Dobeu-tech-eco/plugin-claudeharness): a four-role lead, builder, reviewer, verifier pipeline for Claude Code.
- [Dobeu v0 Skills Pack](https://github.com/dobeutech/dobeu-v0-skills-pack-org): a skills pack for v0.

## License and support

`dts2` is open source under the [MIT License](LICENSE). Use it, change it and share it, including in paid work. Keep the copyright line, which credits this original repository. It comes with no warranty.

A credit line you can copy:

```
Based on dts2 by Dobeu Tech Solutions LLC, https://github.com/Dobeu-tech-eco/dts2-market (MIT License)
```

A Dobeu Tech Solutions LLC product, New York, NY. [PRIVACY.md](PRIVACY.md) says what the plugin stores and sends. [LEGAL.md](LEGAL.md) covers the company pages: [privacy](https://dobeu.net/privacy) and [terms](https://dobeu.net/terms).

Bug reports and questions: [open an issue](https://github.com/Dobeu-tech-eco/dts2-market/issues).
