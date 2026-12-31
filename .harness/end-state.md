# End state: lead-decides autonomy

- rounds: 5
- clarity: 80
- threshold: 80
- thresholdSource: five-seat review
- roster: grok, claude-api, codex-api, muse, mistral
- status: approved
- continuedAnyway: no

## Deploy

```
deploy:
  provider: none
  productionUrl: null
  checkCommand: null
```

## Related repos

| url | role | tag | note |
|---|---|---|---|
| https://github.com/Dobeu-tech-eco/dts2-market | plugin source | context | The change ships from plugins/dts2-runtime |

## Other harnesses

| folder | decision |
|---|---|
| plugins/dts2-runtime | coexist |

## Skills

| skill | source | installed | serves component | phase | order |
|---|---|---|---|---|---|
| multi-reviewer-patterns | plugin | yes | panel | review | 1 |
| grill-me | mattpocock | yes | plan | plan | 2 |
| threat-model | plugin | yes | hard stops | review | 3 |
| writing-for-agents | mattpocock | yes | ladder text | build | 4 |

## Topology

plugins/dts2-runtime is the source. directory_edition.py writes the instruction edition. cursor_surface.py writes the Cursor package. The decision ladder, the credit pool, and the score file are new. Hard stops stay in code.

## Blueprint

| layer | choice | status |
|---|---|---|
| data model | SHA-bound decision record plus gitignored model-scores.json | |
| api surface | unchanged | n/a |
| screens/routes | unchanged | n/a |
| auth | keyring keys stay out of the repo | n/a |
| infra/deploy | none | n/a |
| observability | spend ledger and credit-pool settlement | |
| background jobs | one research slot, zero when the call cap is 1 | |

## Sections

| # | section | serves component | files / area | depends on | complexity | status |
|---|---|---|---|---|---|---|
| 1 | Fix council split routing and distinct seats | Council routing | plugins/dts2-runtime/scripts/council.py | - | normal | done |
| 2 | Fix the Chairman override and the check allowlist | Chairman and checks | plugins/dts2-runtime/scripts/council.py, checks.py | 1 | normal | done |
| 3 | Require one FOLD target | Fold target | plugins/dts2-runtime/scripts/ask_expert.py | - | mechanical | done |
| 4 | Bind merge-go to a decision record | Decision record | plugins/dts2-runtime/scripts/lanes/merge.py | 2 | normal | done |
| 5 | Hard-code the production merge gate | Production gate and spend | plugins/dts2-runtime/scripts/lanes/merge.py | 4 | design | done |
| 6 | Check the budget before a ballot | Production gate and spend | plugins/dts2-runtime/scripts/ballot_dispatch.py | - | mechanical | done |
| 7 | Prove the gate fixes and regenerate | Release of the gate fixes | plugins/dts2-runtime/tests, CHANGELOG.md | 1, 2, 3, 4, 5, 6 | mechanical | done |
| 8 | Ship the credit-pool router disabled | Credit pool, disabled | plugins/dts2-runtime/scripts/credit_pool.py | 7 | design | done |
| 9 | Add the falsifier and opt-in cross-exam | Falsifier and cross-exam | plugins/dts2-runtime/scripts/ballot_dispatch.py | 7 | normal | done |
| 10 | Add shadow scores with equal votes | Shadow scores | plugins/dts2-runtime/scripts/model_scores.py | 7 | normal | done |
| 11 | Admit one non-blocking research slot | Research slot | plugins/dts2-runtime/scripts/model_call.py | 7 | normal | done |
| 12 | Add the opt-in decision ladder | Decision ladder | plugins/dts2-runtime/templates/config-supervisor.yaml | 7, 8, 9, 10, 11 | design | done |
| 13 | Refuse edits to a locked end state | Roadmap lock | plugins/dts2-runtime/scripts/gap_research.py | - | design | done |

## Production readiness

appType: library

| row | kind | evidence | status |
|---|---|---|---|
| ci | gate | .github/workflows/test.yml | done |
| release-gate | gate | .github/workflows/release-gate.yml | done |

## Goal

Ship the five-seat plan for lead-decides autonomy. Routine work can stay with the head only after an explicit opt-in. Existing autopilot runs keep a three-provider vote. The five gate bugs are fixed first. The credit pool stays off until the owner supplies a real expiry and a balance. The ladder is the last pull request and stands alone.

## Constraints

- Do not ship the raw builder prompt. do_not_touch is not a council trigger.
- Omitting decision: keeps checkpoints at vote. autonomy: unattended does not select the ladder.
- A model cannot merge to the default branch, rotate a secret, change an account permission, or override a red check.
- The head rung needs green checks, the verifier, and a reviewer from another provider.
- skills/fullauto/SKILL.md stays at five lines.
- codex and codex-api are one logical provider. gpt-6.3-astra stays blocked from a reviewer seat.
- Ranked-choice aggregation waits. Each pair in a three-seat ranking has one voter.
- 12/5 is not an expiry date.

## Non-goals

- No vote weights.
- No ranked-choice tally in this stack.
- No credit-pool activation in this stack.
- No change to secret rotation or account-permission walls.
- No new lines in skills/fullauto/SKILL.md.

## Acceptance criteria

### Council routing

- [x] route returns fix on a 2-1 REJECT
- [x] route returns fix on the first 2-1 APPROVE
- [x] route escalates only on a second consecutive 2-1 APPROVE
- [x] round_outcomes counts distinct seats
- [x] a passed build ballot does not satisfy a later risk ballot

### Chairman and checks

- [x] check_decision refuses APPROVE when the majority is REJECT, including 0-5
- [x] a tiebreak APPROVE does not pass a round that is not a 2-1 split
- [x] checks.gate accepts only pass and skip as green
- [x] an unknown head does not accept a check record from another commit

### Fold target

- [x] panel_tally requires the same FOLD INTO target for unanimous and for pass
- [x] test_ask_expert_botfixes.py no longer treats different fold targets as one FOLD

### Decision record

- [x] the record binds run, step, head sha, base sha, and policy hash
- [x] merge-go refuses without that record
- [x] merge-go-step refuses without that record
- [x] merge-go refuses unless checks.gate allows votes for that head
- [x] merge-go refuses a diff that hits do_not_touch
- [x] merge-go refuses a diff that hits sensitive_paths

### Production gate and spend

- [x] a default-branch merge requires a hard-coded 3-0 panel
- [x] merge.deploys_production requires that same hard-coded 3-0 panel
- [x] a YAML escalate list cannot remove either 3-0
- [x] ballot_dispatch consults budget_refusal before invoke
- [x] Codex JSON output is not stored as the ballot body

### Release of the gate fixes

- [x] each gate bug has a test that fails before the fix
- [x] the version and the changelog heading move together
- [x] directory_edition.py and cursor_surface.py are regenerated in that order

### Credit pool, disabled

- [x] the router is present and disabled by default
- [x] the pool file is ~/.dts2/credit-pools.json at mode 0600
- [x] reserve and settle are locked, and a crash keeps the reservation
- [x] HTTP 402 closes the pool
- [x] HTTP 429 falls back for that call only
- [x] codex and codex-api cannot take two seats
- [x] leadEligible stays false and the forced denials stay
- [x] the pool stays off until an RFC 3339 expires_at and a remaining balance are supplied

### Falsifier and cross-exam

- [x] falsifier is a nullable required ballot field
- [x] ballot_from_structured keeps the falsifier
- [x] ask-expert cross-exam stays on unless --no-cross-exam is passed
- [x] autopilot decision.cross_exam defaults to false

### Shadow scores

- [x] seat_preference shadow does not change who votes
- [x] votes stay unweighted, and a tie stays REJECT
- [x] scores are keyed by provider, model, role, and task class
- [x] model-scores.json is gitignored and only the head writes it
- [x] PRIVACY.md names the score file

### Research slot

- [x] background research uses at most one slot
- [x] the research slot is zero when max_model_calls is 1 or less
- [x] research is admitted only when no foreground call is queued
- [x] gap research queues proposals for the head
- [x] skills/fullauto/SKILL.md stays at five lines

### Roadmap lock

- [x] gap_research apply refuses to edit a locked end state
- [x] a second model family reviews the roadmap-lock diff before merge

### Decision ladder

- [x] omitting decision keeps checkpoints at vote
- [x] writing autonomy unattended does not select the ladder
- [x] the decision hash is frozen from the base commit
- [x] the opt-in modes are vote, risk-tiered, and head
- [x] unknown risk in risk-tiered goes to a vote
- [x] risk is recomputed on the real diff before merge
- [x] head mode cannot create a default-branch grant
- [x] do_not_touch is not a council trigger
- [x] a second model family reviews the approval-gate diff before merge
- [x] a second model family reviews the ladder diff before merge

## Assumptions

- The worktree is feat/lead-decides-autonomy at 545d9eb, the same tree the five seats reviewed.
- Pull request 1 is the ordinary gate fixes and does not change who may approve. Pull request 2 is the approval gate, a one-way door with a second model family review. Pull request 3 is the disabled pool. Pull request 4 is the falsifier, the shadow scores, and the research slot, and it does not change the roadmap lock. Pull request 5 is the roadmap lock, a one-way door with a second model family review. Pull request 6 is the ladder and stands alone.
- The five seats agreed: Grok 4.7, Claude Opus 5.6, GPT-6.3 Astra, Muse Wonder 1.0, and Mistral Large 4.

## Open questions

- What is the RFC 3339 expires_at for the OpenAI credit pool, and what balance remains? 12/5 is not a date.
- Which of research, ask-matt, and improve-codebase-architecture should be installed? None are installed by this plan.
