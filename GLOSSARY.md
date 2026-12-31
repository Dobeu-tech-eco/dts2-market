# Glossary

The words the harness uses, each with one meaning.

## For people

Use this page when a skill, a plan or a review uses a word you do not recognise. Each row gives the term, what it means in this repository, and the words not to use in its place. The full workflow is in [the guide](plugins/dts2-runtime/docs/GUIDE.md).

## For agents

- Use the **Term** column, spelled as shown, in code, plans, briefs, reviews and pull requests. Do not use a word from the **Avoid** column for the same idea.
- Add a row in the same change that introduces a new harness concept. Keep each meaning to one line.
- `tests/test_metadata_ci.py` checks that every row has all three cells and that `AGENTS.md` links this page.

## Terms

| Term | Meaning | Avoid |
|---|---|---|
| head | The one Claude session that plans lanes, grants merges and talks to the user during `dpp` or `autopilot`. | orchestrator, master, main agent |
| son | A headless `autopilot --son` process that builds one lane in its own worktree and reports to the head, never to the user. | child, worker, subagent |
| lane | One disjoint file set with its tasks, branch, lease and merge order, run by one son. | track, stream, shard |
| lead | The read-only role that slices the end state into tasks with exclusive file ownership. It never writes code. | planner, architect, PM |
| builder | The role that implements one section of the lead's plan inside its owned files. It never reviews its own work. | coder, implementer, dev agent |
| reviewer | The read-only role that rates a diff on its axes and returns a verdict. It never edits. | critic, checker |
| verifier | The read-only role that runs the configured build, type, lint and test commands and collects evidence. It never fixes. | tester, QA agent |
| scout | The read-only role that sizes a repository and recommends a team tier before planning. | explorer, surveyor |
| auditor | The read-only role that inventories a machine's agent tooling against a profile. | inspector, scanner |
| incident-reviewer | The read-only role that finds the root cause of open incidents and proposes lessons. It never edits. | investigator, analyst |
| fixer | The fresh-context role that takes fix round 2 on the same failure with the hypothesis the lead picked. | debugger, patcher |
| seat | One place in a review, vote or build, filled by one provider and model for one run. | slot, position |
| council | Five frontier seats that sit only after three failed rounds of the normal vote in `autopilot` or `ask-expert`, vote blind, and are headed by the Chairman. | panel, jury, committee |
| Chairman | The newest generally available frontier Claude model, looked up at each run. It heads the council and breaks ties, and never holds a voter seat. | judge, president |
| end state | The approved description of done for a project, with numbered sections, kept in `.harness/end-state.md`. | spec, PRD, requirements doc |
| receipt | The record that closes a run: tests run, merge danger, evidence, verdict, approver, open risks and rollback point. | summary, report, changelog |
| stack review | Claude Code's `/code-review --stack`, run at the ship checkpoint before the commit when Claude leads and the run builds on another unmerged branch. It reviews the whole stack in one pass. | chain review, stacked review |
| ledger | An append-only JSON Lines record of checks, decisions or tasks, such as `.harness/runs/<stamp>/ledger.jsonl`. | log, journal, history file |
| handoff | The resume pointer at `.harness/handoff/latest.md` that the next session reads first. | notes, context dump |
| roster | The confirmed list of agents and providers a project may use, and the seats each one fills. | team list, model list |
| keep-set | The plugins and companion skills a profile or `.harness/keep.yaml` says must stay on. | allowlist, whitelist |
| tier | The prune level `machine-prep` applies: light, standard or strict. | mode, level, preset |
| action item | A row in `.harness/action-items.md` that a person must act on, such as a missing secret or a decision. | todo, ticket, task |
| trap | A choice on the roadmap that looks tempting but is probably a mistake, recorded with `gap_research.py trap` and closed before the roadmap locks. | risk, red flag, gotcha |
| Done log | The `## Done` list in `.harness/state.md`: one line per section or item that is already built, so no run builds it twice. | history, logbook, journal |
| gap research | A pass of `/dh:loop` that reads the end state and records missing sections, criteria and useful features as suggestions in `.harness/research/gaps.jsonl`. | audit, brainstorm, backlog |
| companion skill | Another publisher's skill that the harness installs into the project or calls by name. Its text is never stored in this repository. | bundled skill, dependency |
| checkpoint | A point where a run stops and waits for a person: the plan checkpoint and the ship checkpoint. In `autopilot` and `dpp` a vote takes its place. | gate, milestone |
| lesson | A rule learned from a run and stored in `.harness/lessons.md` for every later run to read. | memory, note, insight |
| incident | A recorded harness failure that `incidents.py` tracks until a review finds its root cause. | bug, outage, error |
| one-way door | A change that cannot be undone after it lands, such as a merge to public `main`, a published release or pushed history. | irreversible change, risky change |
| two-way door | A change that can be reverted cheaply, such as a local edit, a draft pull request or a branch. | safe change, minor change |
| merge danger | The pull request line that names the door type and the blast radius: who or what breaks if the change is wrong. | risk level, severity |
| instruction edition | The generated copy of the plugin in `plugins/dts2-harness/`, written by `directory_edition.py`. | lite version, docs build |
| Cursor surface | The generated Cursor files in `.cursor/`, `.cursor-plugin/` and `plugins/dt-cursor/`, written by `cursor_surface.py`. | Cursor port, Cursor build |
| Antigravity surface | The generated Antigravity plugin in `plugins/dts2-agy/`, written by `agy_surface.py`. | Antigravity port, AGY build |
| lane agent | The roster provider that builds one lane, picked by `lanes.py spawn` (a pin, the recorded agent on resume, or roster rotation; Claude is the fallback). | lane provider, lane model |
| read-only seat | A seat that only reads and judges: reviewer, second opinion, a council or panel vote, or any seat whose agent rules say read-only. A model in its profile's `readOnlyBlockedModels` never holds one. | review slot, judge seat |
| credit pool | A pay-as-you-go balance in `~/.dts2/credit-pools.json` that can route `codex` calls to `codex-api`; disabled until a valid RFC 3339 `expires_at` and a remaining balance are supplied. | credit wallet, API budget, token pool |
| decision ladder | The opt-in `decision:` checkpoint selector in `.harness/config.yaml` (`vote`, `risk-tiered`, or `head`), frozen from the base commit and defaulting to `vote`. | autonomy tier, escalation chain |
| decision record | The SHA-bound JSON record (`decision-record.json`) tying run, step, head SHA, base SHA, policy hash, ballot kind, verdict and panel votes that `merge-go` requires. | vote log, approval receipt |
| falsifier | The required-but-nullable ballot field naming one concrete condition that would prove the voter's recommendation wrong. | counterargument, caveat |
| T3 connector | An optional bridge (`t3_connector.py`) that reaches models via T3 Code for second opinions and panel votes only after a live check, honoring owner roster, budget and cooldown limits. | T3 bridge, T3 relay |
