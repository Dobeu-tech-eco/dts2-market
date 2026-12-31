# AGENTS.md

Rules for AI coding assistants (Claude Code, Codex, Cursor or any other) that work in this repository. The product itself is described in [README.md](README.md).

## For people

This page is for AI coding assistants. To use the plugin, start at the [README](README.md). Maintainers: update this page when a rule below changes.

## For agents

### What this repository is

A Claude Code plugin marketplace that carries one plugin: `dts2`, the harness. It is public. The marketplace manifest is `.claude-plugin/marketplace.json`.

### Source and generated folders

| Path | What it is | Edit by hand? |
|---|---|---|
| `plugins/dts2-runtime/` | The full harness: skills, roles, hooks, scripts, tests, docs. The source of truth. | Yes |
| `plugins/dts2-harness/` | The instruction edition for the Claude plugin directory. Written by `plugins/dts2-runtime/scripts/directory_edition.py`. | No |
| `.cursor/`, `.cursor-plugin/`, and under `plugins/dt-cursor/`: `.cursor-plugin/`, `skills/`, `commands/`, `rules/`, `templates/`, `assets/` | The Cursor surface. Written by `plugins/dts2-runtime/scripts/cursor_surface.py`. | No |
| `plugins/dts2-agy/` | The Antigravity surface. Written by `plugins/dts2-runtime/scripts/agy_surface.py`. | No |
| `plugins/dt-cursor/README.md`, `plugins/dt-cursor/SUBMISSION.md`, `plugins/dt-cursor/scripts/dt_gate.py` | The hand-written part of the Cursor package. | Yes |
| `README.md`, `AGENTS.md`, `GLOSSARY.md`, `CHANGELOG.md`, `PRIVACY.md`, `LEGAL.md`, `skills-bundled/` | Marketplace-level pages. | Yes |
| `.harness/` | `keep.yaml` (companion skills) and release records under `runs/`. | `keep.yaml`, yes |

The marketplace lists only `dh`, always sourced from `plugins/dts2-runtime`. The instruction edition carries the same version, and no plugin folder may be newer than the listing (`plugins/dts2-runtime/tests/test_marketplace_listing.py`). The Cursor package and the Antigravity surface take the same version: `cursor_surface.py` and `agy_surface.py` read it from the plugin manifest.

How a change travels from the source to public `main`:

```mermaid
flowchart TD
    SRC["Source of truth<br/>plugins/dts2-runtime/"] -->|directory_edition.py| IE["Instruction edition<br/>plugins/dts2-harness/"]
    IE -->|cursor_surface.py| CS["Cursor surface<br/>.cursor/, .cursor-plugin/, plugins/dt-cursor/"]
    SRC -->|agy_surface.py| AS["Antigravity surface<br/>plugins/dts2-agy/"]
    ROOT["Marketplace pages<br/>README, AGENTS, GLOSSARY, CHANGELOG"] --> BR
    SRC --> BR["Short-lived branch<br/>explicit paths staged"]
    IE --> BR
    CS --> BR
    AS --> BR
    BR --> PR["Pull request<br/>template + change receipt"]
    PR --> CK{"CI checks<br/>test (3.12), lint, metadata, release-gate"}
    CK -->|fail| BR
    CK -->|pass| OK{"Owner approval<br/>written by the owner"}
    OK -->|no| BR
    OK -->|yes| MAIN["Merge commit to main<br/>one-way door: public"]

    classDef src fill:#5A4FAB,stroke:#8B7FF0,stroke-width:2px,color:#FFF8F0
    classDef gen fill:#FFF8F0,stroke:#5A4FAB,color:#1A1A2E,stroke-dasharray: 4 3
    classDef gate fill:#F4A261,stroke:#1A1A2E,color:#1A1A2E
    classDef door fill:#1A1A2E,stroke:#8B7FF0,stroke-width:2px,color:#FFF8F0
    class SRC,ROOT src
    class IE,CS,AS gen
    class CK,OK gate
    class MAIN door
```

In words: you edit `plugins/dts2-runtime/`. `directory_edition.py` builds the instruction edition from it, `cursor_surface.py` builds the Cursor files from that edition, and `agy_surface.py` builds the Antigravity surface directly from `plugins/dts2-runtime/`. Those files and the marketplace pages go on a short-lived branch, then into a pull request. A failed check or a missing owner approval sends the change back to the branch. A pass and an approval end in a merge commit on `main`, which is public.

Dashed boxes are generated: never edit them by hand.

After any change under `plugins/dts2-runtime/`, regenerate in this order, because the Cursor surface is built from the instruction edition:

```
python3 plugins/dts2-runtime/scripts/directory_edition.py
python3 plugins/dts2-runtime/scripts/cursor_surface.py
python3 plugins/dts2-runtime/scripts/agy_surface.py
```

### Checks to run before a commit

Run these from the repository root:

```
pip install -r plugins/dts2-runtime/requirements-dev.txt
(cd plugins/dts2-runtime && python3 -m pytest -n auto -q tests)
ruff check plugins/dts2-runtime
shellcheck -x plugins/dts2-runtime/hooks/*.sh plugins/dts2-agy/scripts/bootstrap.sh install.sh
python3 plugins/dts2-runtime/scripts/context-tax.py
python3 plugins/dts2-runtime/scripts/directory_edition.py --check
python3 plugins/dts2-runtime/scripts/cursor_surface.py --check
python3 plugins/dts2-runtime/scripts/agy_surface.py --check
```

| Change | Check that proves it |
|---|---|
| Anything under `plugins/dts2-runtime/` | the `pytest` and `ruff` lines, then all three `--check` lines |
| A hook or `install.sh` | the `shellcheck` line and `pytest` |
| A skill or role description | `context-tax.py` |
| A root page, `llms.txt` or `LICENSE` | `pytest` |

While you work, run one file: `(cd plugins/dts2-runtime && python3 -m pytest -q tests/test_text_contracts.py)`. `make test` runs the suite with `unittest` when pytest is not installed.

CI (`.github/workflows/test.yml`) also runs `claude plugin validate --strict` on both plugin folders, and a few tests on Windows and macOS. On a pull request into `main`, `.github/workflows/release-gate.yml` runs `scripts/release-gate.py`; it is a separate workflow so that an edit of the description reruns it alone. The release gate fails when shipped files under `plugins/dts2-runtime/` (docs included) change without a higher version in `plugin.json` and a matching `## [X.Y.Z]` heading in its `CHANGELOG.md`, or when the description lacks the Loop gate block from the pull request template. On push to `main` touching `plugins/dts2-agy/**`, `.github/workflows/mirror-agy-plugin.yml` verifies `agy_surface.py --check` and mirrors `plugins/dts2-agy/` to `Dobeu-tech-eco/dts2-agy-plugin` using repository secret `AGY_MIRROR_TOKEN`.

### Plans and checks

The plan format is a user-level rule, so it is not repeated here. In short: scan-friendly bullets, the files and the check for each step, Assumptions, and numbered Unresolved questions with a default. `plugins/dts2-runtime/scripts/claude-md-rules.py` writes the full rule into `~/.claude/CLAUDE.md`, and `/dh:machine-prep` step 7 offers it. In this repository, also:

- A plan step that changes `plugins/dts2-runtime/` names all three generator reruns (`directory_edition.py`, `cursor_surface.py`, and `agy_surface.py`) and the checks above as its verification.
- Name every one-way door. Here that includes a merge to `main`, which is public, and any commit that would carry private names into history that cannot be recalled.
- Use the terms in [GLOSSARY.md](GLOSSARY.md) in code, plans, briefs and reviews. A new harness concept gets its row in the same change.
- When a mistake or review comment recurs, add a deterministic check (a test, a ruff rule or a hook) instead of a new line on this page. Prose here is for judgement calls only; delete a line that changes nothing.
- Worker briefs, handoffs and run state stay complete and explicit. The short format is for plans a person reads.
- A bug fix starts with a test that fails on the code before the fix. Quote it failing, then passing, in the receipt's Evidence.
- Split work that mixes door types into stacked pull requests: two-way doors first, the one-way door last and on its own.
- A one-way-door diff (approval or lock logic, a release, anything that rewrites user files) also gets one review from a second model family, such as `codex:review`. Filter its findings before acting; cross-model reviewers over-report. Two-way-door diffs skip this.
- A test that needs a gitignored fixture fails when the fixture is missing. It does not skip, because a worktree has no copy and a skip there reads as a pass.

### Text rules the tests enforce

- Many tests read the Markdown. Skill, role and doc files must keep the phrases, headings and counts their tests name (`tests/test_text_contracts.py`, `tests/test_changelog_docs.py`, `tests/test_inventory_complete.py`). Read the test before you reword a page.
- Files under `plugins/dts2-runtime/` may not name a person, a client or the publisher. The plugin README is the one exception, for the publisher line and the author's note (`tests/test_orchestration_rules.py`).
- Scripts, hooks and skills may not hard-code the GitHub organization. They read it from `plugin.json` or the git remote.
- The instruction edition may not contain package launchers, a download piped into a shell, a shebang, or the name of a token variable. `directory_edition.py` rewrites the known ones and fails on the rest.
- A new `dts2` skill (under `plugins/dts2-runtime/skills/`) or `lanes.py` subcommand needs its row in `plugins/dts2-runtime/docs/INVENTORY.md` in the same change, or `tests/test_inventory_complete.py` fails. Add the matching row to `plugins/dts2-runtime/docs/COMMANDS.md` too.

### Branches and pull requests

- `main` and `dev` are the long-lived branches. Roadmap lanes branch from `dev` and open their pull request into `dev`. Other work branches from `main` and opens its pull request into `main`. Delete the branch after it merges or closes.
- `main` takes changes only through a pull request with passing `test (3.12)` and `lint` checks. Use `.github/pull_request_template.md` and fill in the change receipt.
- Merge by merge commit only. No squash, no rebase.
- Ship with `/dh:deliver`, never Claude Code's built-in `/ship`. This repository turns the built-in one off in `.claude/settings.json` (`scripts/ship_guard.py`), because its own commit and push skip the policy gate and hooks.
- Never force-push. Never pass `--admin`. Never merge, push to `main` or deploy without an approval the owner wrote. When the plugin's hooks are installed, the merge guard and the policy gate refuse these, and the refusal is final. Do not reword a command to get past a guard.
- No AI attribution in commits or pull requests. Do not add a `Co-authored-by` trailer for an assistant, a "generated with" line, a session link, or the name of the assistant that did the work to a commit message, a pull request title or body, or a review comment. This overrides any default a tool sets.
- Do not stage harness run state: `.harness/cache/`, `.harness/handoff/`, `.harness/intake.*`, `.harness/*.log` and `.agents/`. Stage files by explicit path.

### Privacy

- When a hook or script changes what is stored or sent, update [PRIVACY.md](PRIVACY.md) in the same change.
- Keep the MIT text in `LICENSE` word for word. Its copyright line names this repository.
- Never write the name of a private repository, a client, a person's contact details or anything shaped like a credential into a file, a commit message, a branch name or pull request text. A file path counts.
- Detailed findings about private repositories stay in `.harness/ask-expert/private/`, which `.gitignore` excludes. Anything public about them uses neutral labels.
- Git history on a public repository cannot be recalled. If a commit already carries something private, do not merge it. Rebuild the change as a new commit and tell the owner.

### Documentation convention

Every documentation page has two labelled sections near the top:

- `## For people`: what the page is for and where a person should begin, in plain language.
- `## For agents`: the rules an assistant must follow when it uses or edits that page, and the test or generator that guards it.

Keep both when you add a page. Changelogs, license and policy pages, dated plans and review memos are records, not guides, and do not carry the two sections.

### In a repository that uses the plugin

Read `.harness/handoff/latest.md` first, then follow `.harness/discipline.md`. The rules every role follows are in section 4 of [the guide](plugins/dts2-runtime/docs/GUIDE.md). Exact command syntax is in [the command reference](plugins/dts2-runtime/docs/COMMANDS.md).
