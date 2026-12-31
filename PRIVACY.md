# Privacy

**dts2** and this repository are a product of **Dobeu Tech Solutions LLC**, New York, NY.

The controlling privacy policy is the live page:

https://dobeu.net/privacy

Last updated there: October 27, 2026. That page is the company policy for dobeu.net, the Dobeu client portal, and related company services. If this file and that page ever differ, the live page wins for those services.

## This product

The `dts2` plugin sends nothing to Dobeu Tech Solutions LLC: no prompts, no code, no usage data. It has no Dobeu analytics tag, cookie or account.

It does keep notes on your computer, and some of them hold your words. It also uses services such as GitHub and your AI provider. Both lists follow.

## What it stores on your computer

### In a project you set up

A project is set up when it has `.claude/dts2-harness.local.md`, `.harness/config.yaml` or `.harness/runs`. There the plugin writes under `.harness/`:

- **Your prompts.** The text you type, and your answers to its questions, in `intake.jsonl` and `intake.md`. This starts once `.harness/config.yaml` or `.harness/runs` exists.
- **Refused commands.** In `policy-gate.log` and `merge-guard.log`: the reason and the command's name, not the rest of the command line.
- **Errors and agent activity.** In `agents.jsonl`, `briefs/`, `action-items.md` and `handoff/`: agent and session ids, error messages, refused tools, and sometimes part of the agent's last reply.
- **Your work records.** Plans, reports, check results, receipts, approvals, lessons, spend and counts.
- **Model scores.** In `.harness/model-scores.json`: the head's private record of how each model did, keyed by provider, model, role and task class. It is gitignored, only the head writes it, and it never changes who votes.
- **T3 connector cache.** In `.harness/cache/t3-connector.json`: live-check timestamps, request ids, and seat availability for models reached through a T3 Code connector (`t3_connector: none` turns it off).

### In your home folder

- A record of each Claude Code session, in **any** project: the folder, repository and branch, where the transcript is, the process id, the number of turns and the times. It is under `~/.dts2/fleet/`, with the messages you send between sessions.
- A small cache for the end-of-turn checks, under `~/.dts2/cache/`.
- If you use the feature: agent cooldowns, your Composio choice and tool list, lessons, your knowledge store, repository backups you ask for, your own agent profiles and their private folders, and copies of the plugin and your skills for other AI tools (under `~/.dts2/` and `~/.codex/`).
- If you use the credit pool: `~/.dts2/credit-pools.json` (mode 0600, in a 0700 folder). It holds only pool balances and reservations in micro-USD, an expiry timestamp and a route name. It never holds a raw API key; keys stay where section 2 of `plugins/dts2-runtime/docs/API-AGENTS.md` puts them, and receipts record only where a key is kept, never its value.
- If you install the Antigravity surface (`plugins/dts2-agy/`): a timestamp stamp file under `$PLUGIN_DATA` (or `~/.gemini/cache/dh-sync/`) for the 30-minute auto-sync interval, and a transient pending-notice file under `$PLUGIN_DATA/pending-notices/` (or `~/.gemini/cache/dh-hooks/pending-notices/`) cleared on the next model invocation.

### Elsewhere

- Some commands change settings or instruction files, such as `.claude/settings.local.json`, `.gitignore`, `CLAUDE.md`, `AGENTS.md` and files under `~/.claude/`. Some keep a dated backup first. The [README](README.md#what-it-changes-on-your-machine) lists the main ones.
- Short-lived working files and markers go in your temp folder. Some markers stay until your system clears it.

For an API key, the plugin records where the key is kept (for example your system keychain), not the key itself.

### Who can read these files, and how long they stay

- The prompt files and the two refusal logs can be read by your user account only. `~/.dts2/fleet/` is closed to other users. Most other files get your system's normal permissions.
- The plugin keeps the prompt files out of git. `/dh:setup` adds ignore rules for the logs and agent records. Check `git status` before you commit `.harness/`.
- Ended session records are removed after 14 days. Most other files stay until you delete them. You can delete `.harness/` and `~/.dts2/` at any time. You lose the history and backups in them.
- To stop some of the recording, set `intake: false` (prompts), `fleet: false` (session records) or `incident_capture: false` (agent records) in `.claude/dts2-harness.local.md`.

Some commands, such as `/dh:fleet logs`, read Claude Code transcripts already on your computer. What they show becomes part of your conversation.

## What leaves your computer

### Without you asking for it by name

- **GitHub, when a merge is attempted or approved in chat.** In any project, the merge checks (and `merge-approval.sh` when you type `merge PR <n>` as a whole message) may look up the pull request and its head commit with your `gh` login, and record `owner/repo#<n>@<sha>:<base>` under `dts2_approvals.merge` in `.claude/settings.local.json` (`merge_from_chat: false` turns this off).
- **GitHub, after a pull request is opened or edited** in a project you set up. The plugin reads it and adds a receipt to its description if there is none. It may also look up your organization's pull request template. It pushes a template change only if you set `pr_receipt_template_push: true`.
- **GitHub and npm, during `/dh:run`.** It installs companion skills with `npx`. About once a day it checks for updates, and it can update this plugin and the plugins on your keep list.
- **GitHub, on Antigravity `SessionStart` (Antigravity surface only).** When installed from a git clone, `scripts/auto_sync.py` runs `git pull --ff-only` against the plugin's git remote at most once every 30 minutes (controlled by `DH_AUTO_SYNC_INTERVAL`) and sends no prompt, repository, or user data.

### When you run commands

- **Your AI provider.** Prompts, code, diffs and test output go to the provider you signed in to. If a command uses another provider (a second opinion, a council vote or a builder), that provider gets them too.
- **GitHub.** Commands that ship, review or clean up use your `gh` and `git` logins. They can push branches and write pull requests and comments.
- **Package sites.** Installing skills or your project's packages contacts npm, PyPI, GitHub or similar.

### Only if you set it up

- **Composio**, through its own command line tool.
- **Your knowledge store**, on your own Cloudflare Worker or git remote. Saved entries carry your computer's name unless you give another. The Worker also gets the repository name and the token you set as `DTS2_KNOWLEDGE_TOKEN`.
- **Your password manager** (system keychain, 1Password or Doppler), to fetch a key you pointed to.
- **Web pages** you list for the walkthrough after a merge.

These services, and the other tools the plugin starts, have their own privacy rules. This file does not cover them.

## Your rights

To exercise a privacy right with Dobeu Tech Solutions LLC, email jeremyw@dobeu.net with the subject “Data Request — [your right]”. The live privacy policy states the rights, the 30-day response, and the California terms.

Related live pages:

- [Cookie Policy](https://dobeu.net/cookies)
- [Marketing opt-out](https://dobeu.net/marketing-opt-out)
- [SMS opt-in](https://dobeu.net/optin/sms)
- [Terms of Service](https://dobeu.net/terms)

Dobeu Tech Solutions LLC · New York, NY · jeremyw@dobeu.net · (848) 318-7664
