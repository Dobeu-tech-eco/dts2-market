# Harness lessons

Lessons about the dts2 plugin itself, not this repo. Lives at `.harness/harness-lessons.md`. `learn` collects lines that start with `harness:` here; `evolve` reads this file and offers each as a plugin change. Written only after an explicit yes.

- [H-001] harness: Resolve tempdir paths with `Path(...).resolve()` in `tests/test_ask_expert.py` (`CleanupCase`) because macOS symlinks `/var` to `/private/var` and raw string comparisons fail locally. (seen 2x, last 2026-12-31, source: run 20261231-audit, status: done in 7.8.1)
- [H-002] harness: Fall back to GitHub's asynchronous merge REST API (`PUT /repos/{owner}/{repo}/pulls/{n}/merge-async` with `merge_method=merge`) in `head_publish.py merge` when `gh pr merge` returns the stacked-PR async-merge error. (seen 2x, last 2026-12-31, source: run 20261231-merge, status: done in 7.8.1)
- [H-003] harness: State end-state acceptance criteria as behavioral invariants ("file unchanged") rather than fragile line counts ("stays at five lines") so setup and check-in do not drift from frontmatter counts. (seen 1x, last 2026-12-31, source: run 20261231-audit, status: done in 7.8.1)
