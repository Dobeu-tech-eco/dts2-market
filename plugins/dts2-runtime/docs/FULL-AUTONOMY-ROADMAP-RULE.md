# Standing rule — full-autonomy roadmap completion

## For people

This page is the owner's standing rule for how a roadmap gets finished
under this harness: deliver each item, merge it when its checks are
green, keep the autonomy lane running until nothing is left, then prove
the result — visually, for performance, for accessibility, for
security, and with an independent second model — before anyone calls
the roadmap done. If you run roadmaps with this plugin, this is the
finish line every one of them is held to.

## For agents

This rule binds every full-autonomy roadmap run (see
`skills/fullauto/SKILL.md`, which points here). Apply it as written;
where another skill's finish procedure differs from this page on
roadmap completion, this page governs the finish. Edits to this page
are shipped files: they need the version bump, changelog entry, and
generated-edition refresh the release gate checks, like any other
change under `plugins/dts2-runtime/`.

Set by the owner on Dec 31, 2026. This rule binds every future build run
under this harness, in every repo whose roadmap is executed with full
autonomy enabled. Where a phase names a live web surface (browser
verification, Lighthouse, GTM), it applies to roadmaps that ship one;
the rest of the rule applies to every roadmap.

## 1. Deliver, merge when green, confirm the autonomy lane

`$dts2-deliver` ships each finished item as a pull request. Merging
happens immediately once the PR's CI is fully green, through the
autonomy merge gate — the autopilot consensus gate, or the owner's
typed merge approval where that gate requires it. Deliver itself never
merges. After a deliver-and-merge cycle, the fullauto terminal command
is run and the autonomy lane is confirmed ON before anything else
proceeds. No gate is weakened by this rule: a red check, a secret-scan
hit, a `do_not_touch` path, or a CRITICAL/HIGH review finding stops
that item, never silently passes it.

## 2. A check-in with unfinished items launches fullauto

Whenever `$dts2-check-in` comes up with unfinished roadmap items,
launch `$dts2-fullauto` lanes on them. First confirm full autonomy is
enabled and that all roadmap items are scoped to be handled under the
full-autonomy settings. An item that cannot be scoped that way is named
and parked in the task ledger — never silently dropped.

## 3. Parallel completion, delegated to subagents

Under `$dts2-fullauto`, launch parallel instances of the skill and
delegate as much as possible to subagents, so all remaining roadmap
items are worked at the same time without conflict: one branch or
worktree per lane, and the lanes reconcile before any PR is created,
merged, or resumed.

## 4. Deliver each item as it completes

As roadmap items are completed, use `$dts2-deliver` on them as quickly
as possible. Confirm each PR passes its tests, and once all CI results
are green, instruct the auto-merge under section 1's gate. No finished
item waits for the rest of the roadmap.

## 5. Completion verification — before a roadmap is called done

Once the entire roadmap is completed, `$dts2-check-in` trues up all
remaining items with the actual items on production, ensuring they
match. Then, independently:

- browser automation visually verifies all functions are working;
- code refactor and performance evaluations pass;
- Lighthouse, SEO, and accessibility tests are best in class;
- the verification above is confirmed independently by at least one
  other model;
- a security review and check passes;
- GitHub documentation and the live documentation on the webpage pass.

A final `$dts2-deliver` and a `$dts2-loop` then confirm everything is
passing, and no best-in-class `$dts2-feature` opportunity remains
unconsidered, before the roadmap is marked completed.

## 6. GTM verification

Once all roadmap items check out, launch parallel `$dts2-gtm` agents
to verify the marketing strategy page by page, in both mobile and
desktop versions, leveraging the Mobbin MCP connector as the baseline
for best-in-class UI/UX benchmarks. Industry standards are the floor,
not the target: the surface must exceed them and be best in class.
Messaging follows one clear GTM strategy; all buttons and verbiage
align; and no automation, impeccable, polish, or scrutinize flag
suggests changes. All results from the GTM pass are committed in a
final finish-roadmap commit.

## 7. Final delivery and independent sign-off

`$dts2-deliver` the final findings in a PR; confirm CI tests pass, and
once green, auto-merge under section 1's gate. The roadmap then gets a
last `$dts2-check-in` verification, and at least one independent,
different frontier agent model must independently review and confirm
before the roadmap is truly finished.

## 8. Learn, then evolve

`$dts2-learn` is updated with all relevant findings. Then
`$dts2-evolve` runs to determine whether the harness itself should have
a PR created with optimization tweaks or added functions.
