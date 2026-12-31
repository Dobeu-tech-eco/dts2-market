#!/usr/bin/env python3
"""Declarative policy gate (G-70): one JSON file (`templates/policy.json`) evaluated by `hooks/policy-gate.sh` for the head and
for every son.

Per-agent rules (batch D): when `DTS2_AGENT` names a roster agent, a tool call is also refused if its task class (the
`taskClasses` table: `gh pr merge` is `merge`, `vercel deploy` is `deploy`, an Edit is `build`) is denied by that agent's rules
(`scripts/agent_rules.py`), if a `read_only` agent edits, or if a path (a file tool's `file_path`, a Bash word) matches
`paths_deny`. That only adds to the tables below, and without `DTS2_AGENT` nothing changes.

Three tables: `deny` (always refused: force-push, `--admin`, deploy CLIs, `gh secret`, `vercel env`, a bare `env`, repo
deletes), `require_approval` (`gh pr merge` and a push to the default branch pass only when `approvals.is_human_approved`
holds the PR number or branch; a direct `gh pr merge <n> --merge --match-head-commit <sha>` also passes under the standing grant
`merge_policy: ["auto-when-green"]` when the sha is the one `lanes.py merge-go-step` recorded and is the live PR head, the PR touches no
`auto_merge_never_paths` file and every required check of the base branch is green on that head. `--auto` is always refused: GitHub native
auto-merge is never armed, so every merge runs through the merge mutex) and `scanner_required` (staging everything in an unattended run needs a secret scanner; its
absence is red). The command is normalised before it is matched: `bash -lc "..."`, `eval`, `$(...)`, `env -i`, `command`,
`sudo`, `npx` / `pnpm dlx` runners, `git -C dir`, `;` `&&` `|` chains and quoted words all reduce to the command that runs.
The reader is `guard.py`'s, not a copy. A rule refuses only what the line shows: a policy word in a quoted text, a pattern, a
heredoc or a comment is data, and an argument held in a variable passes, except the PR number or head commit of a merge. The gate
helps an honest agent; it is not a lock. Denials are printed as PreToolUse JSON and exit 0."""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Final

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agent_rules  # noqa: E402
import approvals  # noqa: E402
import guard  # noqa: E402
import state_io  # noqa: E402
from state_io import rel  # noqa: E402

POLICY_PATH: Final[Path] = Path(__file__).resolve().parent.parent / "templates" / "policy.json"
LOG_REL: Final[str] = rel("policy-gate.log")
MIN_ABBREV: Final[int] = 5
GREPS: Final[frozenset[str]] = frozenset({"grep", "egrep", "fgrep"})
COUNTS: Final[re.Pattern[str]] = re.compile(r"--count|--quiet|-[a-bdg-lnor-zE-Z]*[cq]")
RUNNERS: Final[frozenset[str]] = frozenset({"npx", "pnpx", "bunx"})
PACKAGE_MANAGERS: Final[frozenset[str]] = frozenset({"pnpm", "yarn", "npm", "bun"})
RUNNER_VERBS: Final[frozenset[str]] = frozenset({"dlx", "exec", "x"})
ALIASES: Final[dict[str, str]] = {"flyctl": "fly", "ntl": "netlify", "vc": "vercel"}
UNATTENDED_VARS: Final[tuple[str, ...]] = ("DTS2_SON", "DTS2_UNATTENDED")
TRUE_WORDS: Final[frozenset[str]] = frozenset({"1", "true", "yes", "on"})
SCANNERS: Final[tuple[tuple[str, str], ...]] = (("DTS2_GITLEAKS_BIN", "gitleaks"), ("DTS2_TRUFFLEHOG_BIN", "trufflehog"))
PR_NUMBER: Final[re.Pattern[str]] = re.compile(r"^(?:\d+|https://[^\s]+/pull/(\d+))$")
HEAD_SHA: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{7,40}$")
REPO_FROM_URL: Final[re.Pattern[str]] = re.compile(r"^https://[^/\s]+/([^/\s]+/[^/\s]+)/pull/\d+")
MAX_LISTED_FILES: Final[int] = 100  # gh lists at most this many changed files; a full list may be cut short
WRITE_TOOLS: Final[frozenset[str]] = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})
PATH_KEYS: Final[tuple[str, ...]] = ("file_path", "notebook_path", "path")
# `pnpm --filter web vercel deploy`: these take the next word.
MANAGER_VALUE_FLAGS: Final[frozenset[str]] = frozenset({"--filter", "-F", "--dir", "-C", "--cwd", "--prefix", "--workspace"})
DEPLOY_TOOLS: Final[frozenset[str]] = frozenset({"vercel", "wrangler", "fly", "netlify", "supabase"})
POLICY_TOOLS: Final[frozenset[str]] = frozenset({"git", "gh", "vercel", "vc", "wrangler", "fly", "flyctl", "netlify", "ntl", "supabase",
                                                 "env", "printenv"})


def load_policy(path: Path | None = None) -> dict[str, Any]:
    """The policy table; a missing or damaged file raises, so the hook can say so (it never silently allows)."""
    data: Any = json.loads((path or POLICY_PATH).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("policy.json must hold an object")
    return data


def unattended() -> bool:
    """A son, or a run the person marked unattended (`DTS2_UNATTENDED=1`)."""
    return any(os.environ.get(name, "").lower() in TRUE_WORDS or (name == "DTS2_SON" and bool(os.environ.get(name)))
               for name in UNATTENDED_VARS)


def scanner_available() -> bool:
    """True when gitleaks or trufflehog is reachable (the same lookup `checks.py` uses: `DTS2_*_BIN`, then PATH)."""
    return any(os.environ.get(env) or shutil.which(tool) for env, tool in SCANNERS)


def secret_scan_red() -> bool:
    """Unattended without a secret scanner is red: nothing may stage everything or commit on its own."""
    return unattended() and not scanner_available()


def prints_env(parts: list[guard.Part], at: int) -> bool:
    """True when a command is `env` / `printenv` with no operand, which prints the whole environment. Counting its lines is fine: a pipe
    into `grep -c`, `grep -q` or `wc`, with only grep, sort or uniq in between, never prints a value."""
    words: list[str] = parts[at].words
    if words != ["env"] and not (words and Path(words[0]).name == "printenv" and all(word.startswith("-") for word in words[1:])
                                    and not guard.QUIET_ENV & set(words)):
        return False
    part: guard.Part = parts[at]
    for after in (p for p in parts[at + 1:] if p.scope == part.scope):
        if not part.piped or any(">" in op and target != "/dev/null" for op, target in part.redirects):
            return True
        head: str = Path(after.words[0]).name if after.words else ""
        if head == "wc" or (head in GREPS and any(COUNTS.match(word) for word in after.words[1:])):
            return False
        if head not in (*GREPS, "sort", "uniq"):
            return True
        part = after
    return True


def tool_name(word: str) -> str:
    """The tool a command word names: no folder, no `@version` (`npx vercel@latest`), aliases resolved."""
    name: str = Path(word).name
    name = name[:name.index("@")] if name.find("@") > 0 else name
    return ALIASES.get(name, name)


def unwrap_runner(words: list[str]) -> list[str]:
    """`npx vercel deploy`, `pnpm dlx wrangler deploy`, `npm exec -- fly deploy` run the tool that follows."""
    if not words:
        return words
    head: str = Path(words[0]).name
    if head in RUNNERS:
        return words[skip_runner_flags(words, 1):]
    if head not in PACKAGE_MANAGERS:
        return words
    at: int = 1
    while at < len(words) and words[at].startswith("-"):
        at += 2 if words[at] in MANAGER_VALUE_FLAGS else 1
    if at < len(words) and words[at] in RUNNER_VERBS:
        return words[skip_runner_flags(words, at + 1):]
    if at < len(words) and head != "npm" and tool_name(words[at]) in DEPLOY_TOOLS:  # `pnpm vercel deploy` runs the local one
        return words[at:]
    return words


def skip_runner_flags(words: list[str], start: int) -> int:
    """Index of the tool after a runner's own flags: `-p <package>` takes a value and `--` ends them."""
    index: int = start
    while index < len(words) and words[index].startswith("-"):
        if words[index] == "--":
            return index + 1
        index = index + 2 if words[index] in ("-p", "--package", "-c", "--call") else index + 1
    return index


def tool_view(words: list[str]) -> tuple[str, list[str], list[str]] | None:
    """(tool name, positional words, flag words) for a command; git and gh skip their global options first."""
    words = unwrap_runner(words)
    if not words:
        return None
    name: str = tool_name(words[0])
    if name == "git":
        sub, args, _ = guard.git_subcommand(words)
        if sub is None:
            return name, [], []
        return name, [sub, *[a for a in args if not a.startswith("-")]], [a for a in args if a.startswith("-")]
    rest: list[str] = guard.gh_words(words)[0] if name == "gh" else words[1:]
    return name, [w for w in rest if not w.startswith("-")], [w for w in rest if w.startswith("-")]


def sub_slack(words: list[str]) -> int:
    """How far from the front a sub-command may start: git and gh already skip their global options, so it starts first; any other
    tool may put value-taking flags before it (`vercel --token x --scope y env`), so each leading `--name value` buys one position."""
    words = unwrap_runner(words)
    if not words or tool_name(words[0]) in ("git", "gh"):
        return 0
    slack: int = 0
    i: int = 1
    while i < len(words) and words[i].startswith("-"):
        has_value: bool = "=" not in words[i] and i + 1 < len(words) and not words[i + 1].startswith("-")
        slack += has_value
        i += 2 if has_value else 1
    return slack


def has_sequence(positionals: list[str], sub: list[str], slack: int = 0) -> bool:
    """True when `sub` sits at the sub-command position (the first `slack + 1` places), not in a later option value or operand."""
    size: int = len(sub)
    return any(positionals[i:i + size] == sub for i in range(min(slack + 1, len(positionals) - size + 1)))


def flag_hit(flag: str, rule: dict[str, Any]) -> bool:
    base: str = flag.split("=", 1)[0]
    if base in rule.get("flags", []):
        return True
    if rule.get("abbrev") and base.startswith("--") and len(base) >= MIN_ABBREV:
        return any(listed.startswith("--") and (listed.startswith(base) or base.startswith(listed)) for listed in rule.get("flags", []))
    shorts: list[str] = rule.get("short_flags", [])
    return bool(shorts) and re.match(r"^-[A-Za-z]+$", flag) is not None and any(letter in flag[1:] for letter in shorts)


def rule_matches(rule: dict[str, Any], words: list[str]) -> bool:
    """True when `words` run a command this rule names, with its sub-command words and one of its flags (when it lists any)."""
    view = tool_view(words)
    if view is None or view[0] not in rule.get("cmd", []):
        return False
    _, positionals, flags = view
    slack: int = sub_slack(words)
    if rule.get("allow"):  # every use of the tool but these sub-commands and flags: `vercel`, `vercel --yes`, `vercel ./app`, `vercel promote x`
        hidden: bool = any(map(guard.expands, positionals[slack:slack + 1]))  # `vercel "$CMD"` shows no sub-command
        return not hidden and not any(word in rule["allow"] for word in (*positionals, *flags))
    if rule.get("sub") and not has_sequence(positionals, rule["sub"], slack):
        return False
    if not (rule.get("flags") or rule.get("short_flags") or rule.get("plus_refspec")):
        return True
    if any(flag_hit(flag, rule) for flag in flags):
        return True
    return bool(rule.get("plus_refspec")) and any(p.startswith("+") and len(p) > 1 for p in positionals[1:])


def deny_reason(policy: dict[str, Any], command: str) -> str | None:
    """The first `deny` rule the command breaks, as `<id>: <reason>`."""
    parts: list[guard.Part] = guard.parts_of(command)
    for rule in policy.get("deny", []):
        if any(prints_env(parts, at) if rule.get("bare_cmd") else rule_matches(rule, part.words) for at, part in enumerate(parts)):
            return f"{rule['id']}: {rule['reason']}"
    return None


def pr_key(args: list[str]) -> str | None:
    """The PR number a `gh pr merge` names; None for the current-branch form or a branch name (the person approves numbers)."""
    selector: str | None = guard.merge_selector(args)
    match = PR_NUMBER.match(selector or "")
    return (match.group(1) or match.group(0)) if match else None


def default_branches(cwd: Path) -> set[str]:
    return {*guard.PROTECTED_BRANCHES, guard.merge_config(cwd)["default_branch"]}


def push_branches(args: list[str], cwd: Path, current: str) -> list[str]:
    """Default-branch destinations of a push: the refspec destinations, or the `current` branch when none is named."""
    return [dst for _, dst in guard.push_refspecs(args, current) if dst in default_branches(cwd)]


def glob_regex(pattern: str) -> re.Pattern[str]:
    """A path glob as a regex: `**/` any directories (or none), `**` anything, `*` and `?` stay inside one path part."""
    out: list[str] = []
    i: int = 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        else:
            out.append("[^/]*" if pattern[i] == "*" else "[^/]" if pattern[i] == "?" else re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out) + r"\Z")


def never_path_hit(policy: dict[str, Any], paths: list[str], full_auto: bool = False) -> str | None:
    """The first changed path that matches an `auto_merge_never_paths` glob; full auto also covers the `full_auto_paths` ones."""
    covered: list[str] = [str(p) for p in policy.get("full_auto_paths", [])] if full_auto else []
    patterns: list[re.Pattern[str]] = [glob_regex(str(p)) for p in policy.get("auto_merge_never_paths", []) if str(p) not in covered]
    return next((path for path in paths if any(p.match(path) for p in patterns)), None)


def merge_flag_value(merge_args: list[str], flag: str) -> str | None:
    """The value of `--flag value` or `--flag=value` among a merge command's arguments."""
    for i, arg in enumerate(merge_args):
        if arg == flag and i + 1 < len(merge_args):
            return merge_args[i + 1]
        if arg.startswith(f"{flag}="):
            return arg.split("=", 1)[1]
    return None


def gh_json(args: list[str], cwd: Path) -> Any:
    """Parsed JSON printed by `gh <args>` (DTS2_GH_BIN honoured); None when gh fails or prints something else."""
    raw: str | None = guard.run([*guard.binary("DTS2_GH_BIN", "gh"), *args], cwd)
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


GREEN_CONCLUSIONS: Final[frozenset[str]] = frozenset({"success", "neutral", "skipped"})


def required_check_names(base: str, repo: str, cwd: Path) -> list[str]:
    """Names of the status checks the base branch requires (branch protection `contexts` and `checks[].context`, plus
    `required_status_checks` ruleset parameters); empty when there are none or they cannot be read. The protection page needs admin
    rights, so a session without them reads the same names from the branch itself."""
    slug: str = repo or "{owner}/{repo}"
    names: list[str] = []
    protection: Any = gh_json(["api", f"repos/{slug}/branches/{base}/protection/required_status_checks"], cwd)
    if not isinstance(protection, dict):
        branch: Any = gh_json(["api", f"repos/{slug}/branches/{base}"], cwd)
        shown: Any = branch.get("protection") if isinstance(branch, dict) else None
        protection = shown.get("required_status_checks") if isinstance(shown, dict) else None
    if isinstance(protection, dict):
        names += [str(c) for c in protection.get("contexts") or []]
        names += [str(c["context"]) for c in protection.get("checks") or [] if isinstance(c, dict) and c.get("context")]
    rules: Any = gh_json(["api", f"repos/{slug}/rules/branches/{base}"], cwd)
    if isinstance(rules, list):
        for rule in rules:
            if isinstance(rule, dict) and rule.get("type") == "required_status_checks":
                params: Any = rule.get("parameters")
                items: Any = params.get("required_status_checks") if isinstance(params, dict) else None
                names += [str(c["context"]) for c in items or [] if isinstance(c, dict) and c.get("context")]
    return list(dict.fromkeys(names))


def replaced_suites(slug: str, head: str, cwd: Path) -> set[Any]:
    """Check suites of cancelled workflow runs on `head` that a newer run of the same workflow replaced (an edited PR description
    restarts CI and cancels the run before it). The newer run is judged in their place."""
    answer: Any = gh_json(["api", f"repos/{slug}/actions/runs?head_sha={head}&per_page=100"], cwd)
    rows: Any = answer.get("workflow_runs") if isinstance(answer, dict) else None
    known: list[dict[str, Any]] = [r for r in rows or [] if isinstance(r, dict) and isinstance(r.get("id"), int) and r.get("workflow_id")]
    return {r.get("check_suite_id") for r in known if r.get("conclusion") == "cancelled"
            and any(n["workflow_id"] == r["workflow_id"] and n["id"] > r["id"] for n in known)} - {None}


def head_checks(slug: str, head: str, cwd: Path) -> tuple[list[Any], list[Any]] | None:
    """(check runs, commit statuses) reported on `head`, without cancelled runs that a newer one replaced; None when gh cannot give the
    whole list."""
    runs: Any = gh_json(["api", f"repos/{slug}/commits/{head}/check-runs?per_page=100"], cwd)
    status: Any = gh_json(["api", f"repos/{slug}/commits/{head}/status?per_page=100"], cwd)
    if not isinstance(runs, dict) or not isinstance(runs.get("check_runs"), list) or not isinstance(status, dict) \
            or not isinstance(status.get("statuses"), list):
        return None
    listed: tuple[list[Any], list[Any]] = runs["check_runs"], status["statuses"]
    whole: bool = all(answer.get("total_count", len(rows)) == len(rows) for answer, rows in zip((runs, status), listed, strict=True))
    if not whole:
        return None
    if any(isinstance(r, dict) and r.get("conclusion") == "cancelled" for r in listed[0]):
        old: set[Any] = replaced_suites(slug, head, cwd)
        kept: list[Any] = [r for r in listed[0] if not (isinstance(r, dict) and r.get("conclusion") == "cancelled"
                                                        and (r.get("check_suite") or {}).get("id") in old)]
        return kept, listed[1]
    return listed


WORKFLOW_DIR: Final[str] = ".github/workflows/"


def requires_no_checks(slug: str, base: str, cwd: Path) -> bool:
    """True when GitHub answers that `base` requires no status check. `required_check_names` is empty for a failed lookup too; the branch
    itself lists its required checks to anyone who can read the repo."""
    branch: Any = gh_json(["api", f"repos/{slug}/branches/{base}"], cwd)
    if not isinstance(branch, dict) or not isinstance(gh_json(["api", f"repos/{slug}/rules/branches/{base}"], cwd), list):
        return False
    protection: Any = branch.get("protection")
    if branch.get("protected") and not isinstance(protection, dict):
        return False
    checks: Any = protection.get("required_status_checks") if isinstance(protection, dict) else None
    return not (isinstance(checks, dict) and (checks.get("contexts") or checks.get("checks")))


CI_START_S: Final[int] = 600  # a workflow that has not appeared this long after the PR last changed is not going to
RUN_NEEDS_OWNER: Final[frozenset[str]] = frozenset({"action_required", "startup_failure"})  # a finished run that reports no check


VERSION_TAG: Final[re.Pattern[str]] = re.compile(r"^v?\d")


def ci_never_starts(slug: str, pr: str, base: str, cwd: Path) -> bool:
    """True when the repo's workflows are not for pull requests (a release or nightly job): none ever ran for one or for a push to
    another branch than `base`, and the PR has been quiet long enough for CI to have started."""
    ran: Any = gh_json(["api", f"repos/{slug}/actions/runs?event=pull_request&per_page=1"], cwd)
    pushed: Any = gh_json(["api", f"repos/{slug}/actions/runs?event=push&per_page=100"], cwd)
    pull: Any = gh_json(["api", f"repos/{slug}/pulls/{pr}"], cwd) if pr else None
    try:
        changed: datetime = datetime.fromisoformat(str(pull["updated_at"]).replace("Z", "+00:00"))
        quiet: float = (datetime.now(timezone.utc) - changed).total_seconds()
        branches: set[str] = {str(run["head_branch"]) for run in pushed["workflow_runs"]} - {base}
        return ran["total_count"] == 0 and all(VERSION_TAG.match(b) for b in branches) and quiet > CI_START_S
    except (KeyError, TypeError, ValueError):
        return False


def every_check_refusal(slug: str, head: str, base: str, pr: str, cwd: Path) -> str | None:
    """For full auto on a base that requires no checks: None when every check on `head` is finished and green, or when the repo has no
    workflow that could report one (the run's own tests and vote then stand alone). Fails closed on any lookup error."""
    found = head_checks(slug, head, cwd)
    if found is None or len(found[0]) >= MAX_LISTED_FILES:
        return f"cannot read every check on {head[:10]} from gh, so the merge fails closed; retry, or add the PR under dts2_approvals.merge"
    runs, statuses = found
    waiting: list[str] = [str(r.get("name")) for r in runs if isinstance(r, dict) and r.get("conclusion") not in GREEN_CONCLUSIONS]
    waiting += [str(s.get("context")) for s in statuses if isinstance(s, dict) and s.get("state") != "success"]
    flows: Any = gh_json(["api", f"repos/{slug}/actions/runs?head_sha={head}&per_page=100"], cwd)
    started: Any = flows.get("workflow_runs") if isinstance(flows, dict) else None
    if not isinstance(started, list) or flows.get("total_count", len(started)) != len(started):
        return f"cannot read the workflow runs on {head[:10]}, so the merge fails closed; retry, or add the PR under dts2_approvals.merge"
    waiting += [str(f.get("name")) for f in started  # a run may have no check of its own yet
                if isinstance(f, dict) and (f.get("status") != "completed" or f.get("conclusion") in RUN_NEEDS_OWNER)]
    if waiting:
        return f"{', '.join(waiting[:3])} is not green on {head[:10]}: wait for it or fix it, then merge again"
    if runs or statuses:
        return None
    workflows: Any = gh_json(["api", f"repos/{slug}/actions/workflows?per_page=100"], cwd)
    listed: Any = workflows.get("workflows") if isinstance(workflows, dict) else None
    if not isinstance(listed, list):
        return f"cannot tell whether {slug} has CI, so the merge fails closed; retry, or add the PR under dts2_approvals.merge"
    active: bool = any(isinstance(w, dict) and str(w.get("path", "")).startswith(WORKFLOW_DIR) and w.get("state", "active") == "active"
                       for w in listed)
    if active and not ci_never_starts(slug, pr, base, cwd):
        return f"no check has reported on {head[:10]} yet: wait for CI to start, then merge again; if this change starts no workflow, park the PR for the owner"
    return None


def required_checks_refusal(base: str, repo: str, head: str, cwd: Path, pr: str = "") -> str | None:
    """None when the base requires status checks and every one is green on `head`; else why not. When the base requires none and the
    owner turned full auto on, every check on the head must be green instead; only a caller that saw this head's merge-go names `pr` to
    ask for that. Fails closed on any lookup error."""
    names: list[str] = required_check_names(base, repo, cwd)
    slug: str = repo or "{owner}/{repo}"
    if not names and pr and approvals.full_auto(cwd):
        if not requires_no_checks(slug, base, cwd):
            return f"cannot tell which checks {base} requires, so the merge fails closed; retry, or add the PR under dts2_approvals.merge"
        return every_check_refusal(slug, head, base, pr, cwd)
    if not names:
        return (f"{base} has no required status checks (or they cannot be read), so a direct merge would skip CI; add a GitHub "
                "ruleset or branch protection on the base that requires the test and lint checks, or the owner turns full auto on by "
                "typing /dts2:fullauto")
    found = head_checks(slug, head, cwd)
    if found is None:
        return f"cannot read the checks on {head[:10]} from gh, so the merge fails closed; retry, or add the PR under dts2_approvals.merge"
    runs, statuses = found
    for name in names:
        # Every result reported under the name must be green: a passing namesake never masks a pending or failing one.
        results: list[bool] = [r.get("conclusion") in GREEN_CONCLUSIONS for r in runs
                               if isinstance(r, dict) and str(r.get("name")) == name]
        results += [s.get("state") == "success" for s in statuses if isinstance(s, dict) and str(s.get("context")) == name]
        if not results or not all(results):
            return f"required check {name} is not green: wait for {name} on {head[:10]}, then merge again"
    return None


def has_flag(args: list[str], flag: str) -> bool:
    """True when `flag` appears bare or in its `--flag=value` form (gh accepts `--auto=true`)."""
    return any(a == flag or a.startswith(flag + "=") for a in args)


def merge_refusal(args: list[str], cwd: Path) -> str | None:
    """`standing_merge_refusal` for a merge no hook reads as `gh pr merge`: the head's own script and a REST call."""
    policy: dict[str, Any] = load_policy()
    rule: dict[str, Any] = next(r for r in policy["require_approval"] if r["id"] == "pr-merge")
    return standing_merge_refusal(policy, rule, ["gh", *args], cwd)


def standing_merge_refusal(policy: dict[str, Any], rule: dict[str, Any], words: list[str], cwd: Path) -> str | None:
    """None when this `gh pr merge` may pass under the standing grant (see the module docstring); else the reason, which says
    what to do. A merge without the grant keeps the rule's own per-PR message."""
    if not approvals.standing_auto_merge(cwd):
        return str(rule["reason"])
    rest, repo = guard.gh_words(unwrap_runner(words))
    merge_args: list[str] = rest[rest.index("merge") + 1:] if "merge" in rest else []
    repo = repo or guard.repo_flag(merge_args)
    if has_flag(merge_args, "--admin"):
        return "--admin skips branch protection and is denied; run the same command without --admin once the checks are green"
    if has_flag(merge_args, "--auto"):
        return "native auto-merge is never armed; merge directly with --match-head-commit <sha> after the required checks are green"
    sha: str = (merge_flag_value(merge_args, "--match-head-commit") or "").lower()
    if not HEAD_SHA.match(sha):
        return "a merge under the standing grant needs `--match-head-commit <sha>` (the PR head that `lanes.py merge-go-step` recorded) so a later push cannot ride along"
    key: str | None = pr_key(merge_args)
    if not key:
        return "a merge under the standing grant names the PR by number or URL (`gh pr merge <n> --merge --match-head-commit <sha>`), not by branch or the current branch"
    url = REPO_FROM_URL.match(guard.merge_selector(merge_args) or "")
    repo = repo or (url.group(1) if url else "")
    if not any(sha.startswith(g["head"].lower()) or g["head"].lower().startswith(sha) for g in guard.grants(cwd)):
        return (f"no merge-go grant records head {sha[:10]}; run `python3 -I \"${{CLAUDE_PLUGIN_ROOT}}/scripts/lanes.py\" merge-go-step <stamp> "
                f"--step <step> --head <sha>` for the PR head first")
    facts: Any = gh_json(["pr", "view", key, *(["--repo", repo] if repo else []), "--json", "baseRefName,headRefOid,files"], cwd)
    if not isinstance(facts, dict) or not isinstance(facts.get("baseRefName"), str) or not isinstance(facts.get("files"), list):
        return f"cannot read PR {key} (base, head and changed files) from gh, so the merge fails closed; retry, or add {key} under dts2_approvals.merge"
    head: str = str(facts.get("headRefOid") or "").lower()
    if not head or not (head.startswith(sha) or sha.startswith(head)):
        return f"PR {key} head is {head[:10] or 'unknown'}, not the pinned {sha[:10]}; the head moved, so fetch and run merge-go-step again"
    files: list[Any] = facts["files"]
    if len(files) >= MAX_LISTED_FILES:
        return f"PR {key} lists {len(files)} changed files, which may be cut short, so its paths cannot be checked; merge it with a per-PR approval"
    paths, problem = guard.changed_paths(repo or "{owner}/{repo}", key, cwd)  # `gh pr view` leaves out the old name of a renamed file
    if problem is not None:
        return problem
    paths += [str(f.get("path", "")) if isinstance(f, dict) else "" for f in files]
    hit: str | None = never_path_hit(policy, paths, approvals.full_auto(cwd))
    if hit is not None:
        return f"PR {key} touches {hit}, a path the standing grant never covers (auto_merge_never_paths); the person approves it per PR under dts2_approvals.merge"
    return required_checks_refusal(facts["baseRefName"], repo, head, cwd, key)


def approval_reason(policy: dict[str, Any], words: list[str], cwd: Path, current: str = "") -> str | None:
    """The reason a command still needs the person's approval. `current` is the branch checked out when it runs."""
    for rule in policy.get("require_approval", []):
        if not rule_matches(rule, words):
            continue
        if rule["key"] == "branch":
            branches: list[str] = push_branches(guard.git_subcommand(unwrap_runner(words))[1], cwd, current)
            if all(approvals.is_human_approved(rule["kind"], branch, cwd) for branch in branches):
                continue
            return f"{rule['id']}: {rule['reason']}"
        rest: list[str] = guard.gh_words(unwrap_runner(words))[0]
        merge_args: list[str] = rest[rest.index("merge") + 1:]
        if guard.hides_merge(merge_args):
            return f"{rule['id']}: {guard.MERGE_UNREADABLE}"
        if approvals.is_human_approved(rule["kind"], pr_key(merge_args) or "?", cwd):
            continue
        refusal: str | None = standing_merge_refusal(policy, rule, words, cwd)
        if refusal is not None:
            return f"{rule['id']}: {refusal}"
    return None


def approval_denial(policy: dict[str, Any], command: str, cwd: Path) -> str | None:
    import merge_approval  # noqa: PLC0415 - merge_approval imports policy_gate at module level
    if merge_approval.is_approved_command(command, cwd):  # the owner approved this exact merge in chat
        return None
    parts: list[guard.Part] = guard.parts_of(command)
    for part, current in zip(parts, guard.branches_at(parts, cwd)):
        reason: str | None = approval_reason(policy, part.words, cwd, current)
        if reason is not None:
            return reason
    return None


def scanner_denial(policy: dict[str, Any], command: str) -> str | None:
    if not secret_scan_red():
        return None
    for rule in policy.get("scanner_required", []):
        for words in guard.segments(command):
            view = tool_view(words)
            if view is None or not rule_matches({**rule, "flags": [], "short_flags": []}, words):
                continue
            if any(flag in rule.get("flags", []) for flag in view[2]) or any(p in rule.get("operands", []) for p in view[1][1:]):
                return f"{rule['id']}: {rule['reason']}"
    return None


# The two files that hold the person's own answers. A session may set its working options in them, but never write an approval or switch a
# guard off. The write itself is visible, so one whose text the gate cannot see is refused too.
APPROVALS_FILE: Final[str] = "settings.local.json"
SWITCH_FILE: Final[str] = "dts2-harness.local.md"
OWN_FILES: Final[tuple[str, ...]] = (APPROVALS_FILE, SWITCH_FILE)
APPROVALS_KEY: Final[re.Pattern[str]] = re.compile(r"dts2_approvals", re.I)
SWITCH_VALUE: Final[re.Pattern[str]] = re.compile(r"(?<![\w-])(?:enabled|merge_guard|policy_gate)['\"]?[ \t]*:[ \t]*(?!\.[*+])['\"]?([^\s#'\"\\/|,]*)", re.I)
LOOSE_VALUE: Final[re.Pattern[str]] = re.compile(r"(?<!\w)(?<!: )(?<!:)(?:false|no|off)(?!\w)", re.I)  # a value with no key in front
COPIERS: Final[frozenset[str]] = frozenset({"cp", "mv", "install", "rsync", "ln"})
FETCHERS: Final[frozenset[str]] = frozenset({"curl", "wget"})
REMOTE_NAME: Final[re.Pattern[str]] = re.compile(r"--remote-name(?:-all)?|-[#fgikLnqsSv]*O[#fgikLnqsSv]*")  # curl saves under the URL's last part
UNSEEN: Final[str] = "\0unseen"  # stands for text the gate cannot see
EXPANSION: Final[re.Pattern[str]] = re.compile(r"\$[\w{(]|`")
ESCAPED: Final[re.Pattern[str]] = re.compile(r"\\+u([0-9a-f]{4})", re.I)  # a JSON key may be spelled with these
OPENED: Final[str] = r"\s*(?:,\s*(?:mode\s*=\s*)?['\"]\w*[wax+]|\.write|\.open\(\s*(?:mode\s*=\s*)?['\"]\w*[wax+])"  # what follows a file that code writes
FILE_CALL: Final[str] = r"File(?:Sync)?\(\s*"
OWN_FILE_REASONS: Final[dict[str, str]] = {
    APPROVALS_FILE: ("own-approval: .claude/settings.local.json holds the person's approvals, so a command may not write dts2_approvals there, or text that the line does not show; "
                     "a person edits this file, so tell them the line to add"),
    SWITCH_FILE: ("own-switch: .claude/dts2-harness.local.md holds the switches of these guards, so a command may not turn enabled, merge_guard or "
                  "policy_gate off there, or put in text that the line does not show; a person edits this file, so tell them the line to change")}


def own_file(word: str) -> str | None:
    """Which of `OWN_FILES` a written path names, by its last part and in any case; a glob such as `settings.loca?.json` counts."""
    last: str = word.rstrip("/").rpartition("/")[2].lower()
    return next((name for name in OWN_FILES if last.strip("*") and fnmatch.fnmatchcase(name, last)), None)


def copied(words: list[str]) -> list[tuple[str, str]]:
    """(own file, source) for each one a `cp`, `mv`, `ln`, `install` or `rsync` writes, a copy into `.claude` included."""
    plain: list[str] = [word for word in words[1:] if not word.startswith("-")]
    into: str = next((found.group(1) for word in words if (found := re.fullmatch(r"(?:-t|--target-directory=)(.+)", word))), "")
    for flag in {"-t", "--target-directory"} & set(words[:-1]):
        into = words[words.index(flag) + 1]
        plain.remove(into)
    into = into or (plain.pop() if len(plain) > 1 else "")
    if own_file(into):
        return [(own_file(into) or "", source) for source in plain]
    return [(name, source) for source in plain if Path(into).name.lower() == ".claude" and (name := own_file(source))]


def file_text(source: str, cwd: Path) -> str:
    """What a copied file holds now; empty when it cannot be read."""
    try:
        return (cwd / Path(source).expanduser()).read_text(encoding="utf-8")
    except (OSError, ValueError, RuntimeError):
        return ""


def source_text(source: str, parts: list[guard.Part], cwd: Path) -> str:
    """What a file that goes into an own file holds: what this line writes to it, else its text now; `UNSEEN` when neither shows."""
    if (cwd / source).parent == cwd / ".claude" and own_file(source) or Path(source).parts[-2:] == ("templates", SWITCH_FILE):  # setup copies the plugin's own template
        return ""
    written: list[str] = []
    for at, part in enumerate(parts):
        head: str = Path(part.words[0]).name if part.words else ""
        plain: list[str] = [word for word in part.words[1:] if not word.startswith("-")]
        if any(">" in op and target == source for op, target in part.redirects) or (head == "tee" and source in plain):
            written.append(produced(parts, at, cwd))
        elif head in COPIERS and len(plain) > 1 and plain[-1] == source:
            written += [source_text(word, parts[:at], cwd) for word in plain[:-1]]
        elif head in FETCHERS and source in fetched(part.words):
            written.append(UNSEEN)
    return "\n".join(written) if written else file_text(source, cwd) or UNSEEN


def folder_at(parts: list[guard.Part], at: int, cwd: Path) -> Path | None:
    """The folder `parts[at]` runs in after the `cd`s before it; None when the line does not show it."""
    folders: dict[tuple[int, ...], Path | None] = {(): cwd}

    def of(scope: tuple[int, ...]) -> Path | None:
        while scope not in folders:
            scope = scope[:-1]
        return folders[scope]

    for part in parts[:at]:
        if part.words and (name := Path(part.words[0]).name) in ("cd", "pushd", "popd"):
            folders[part.scope] = guard.step(of(part.scope), "".join(part.words[1:2]) or ("" if name == "cd" else "-"))
    return of(parts[at].scope)


def this_repos_own(word: str, folder: Path | None, cwd: Path) -> bool:
    """True when `word` is one of `OWN_FILES` in `cwd`'s `.claude`, or the line does not show which folder's file it is."""
    if not own_file(word):
        return False
    if folder is None or EXPANSION.search(word):
        return True
    path: str = os.path.join(folder, os.path.expanduser(word))
    return os.path.realpath(os.path.dirname(path)).lower() == os.path.realpath(cwd / ".claude").lower()


def said(part: guard.Part) -> str:
    return " ".join([*part.raw, *(text for op, text in part.redirects if op == "<<")])


def produced(parts: list[guard.Part], at: int, cwd: Path) -> str:
    """What the pipeline that ends in `parts[at]` writes, as far as the line shows it, with `UNSEEN` for text it does not show."""
    pipeline: list[guard.Part] = [parts[at]]
    for before in reversed([p for p in parts[:at] if p.scope == parts[at].scope]):
        if not before.piped:
            break
        pipeline.insert(0, before)
    if not parts[at].words:  # `(a; b) > file` holds what both print
        pipeline = parts[:at]
    out: list[str] = []
    for index, part in enumerate(pipeline):
        head: str = Path(part.words[0]).name if part.words else ""
        folder: Path | None = folder_at(parts, next(i for i, other in enumerate(parts) if other is part), cwd) if any(map(own_file, [*part.words[1:], *(t for _, t in part.redirects)])) else cwd
        operands: list[str] = [word for word in part.words[1:] if not word.startswith("-") and not this_repos_own(word, folder, cwd)]
        inputs: list[str] = [target for op, target in part.redirects if op == "<"]
        out.append(said(part))
        if head in ("cat", "tee"):
            files: list[str] = [*inputs, *(operands if head == "cat" else [])]
            fed: bool = (index > 0 and pipeline[index - 1].piped) or any(op == "<<" for op, _ in part.redirects) or bool(files)
            reads_own: bool = head == "cat" and any(own_file(word) for word in part.words[1:])
            out += [source_text(word, parts[:at], cwd) for word in files] if fed or reads_own else [UNSEEN]
        elif head in FETCHERS or (head in ("echo", "printf") and any(EXPANSION.search(word) for word in part.words[1:])):
            out.append(UNSEEN)
        else:
            out += [file_text(word, folder or cwd) for word in (*operands, *inputs) if not this_repos_own(word, folder, cwd)]
    return "\n".join(out)


def fetched(words: list[str], folder: Path | None = None) -> list[str]:
    """The files `curl -o`, `curl --output-dir D -O`, `wget -O` and `wget -P D` write, and `curl -O` in `folder`."""
    flag: str = r"-\w*O|--output-document" if Path(words[0]).name == "wget" else r"-\w*o|--output"  # curl's `-O` takes no name
    named: list[str] = [word for before, word in zip(words, words[1:]) if re.fullmatch(flag, before)]
    named += [word.partition("=")[2] for word in words if re.match(r"--output(?:-document)?=", word)]
    folders: list[str] = [word for before, word in zip(words, words[1:]) if before in ("-P", "--directory-prefix", "--output-dir")]
    folders += [word.partition("=")[2] for word in words if re.match(r"--(?:directory-prefix|output-dir)=", word)]
    if not folders and folder and Path(words[0]).name == "curl" and any(REMOTE_NAME.fullmatch(word) for word in words[1:]):
        folders = ["."]
    into: list[str] = [place for place in folders if Path(os.path.normpath(os.path.join(folder or "", place))).name.lower() == ".claude"]
    return [*named, *(f"{place}/{word.partition('?')[0].rpartition('/')[2]}" for place in into for word in words[1:] if "://" in word)]


def code_writes(code: str, name: str) -> bool:
    """True when python, node or perl code opens the file `name` for writing, by its path or through the variable that holds it."""
    code = re.sub(r"\'{3}.*?\'{3}|\"{3}.*?\"{3}", "", code, flags=re.S)  # a long string is text
    path: str = re.escape(name) + r"['\"]\)*"
    held: list[str] = re.findall(rf"(\w+)\s*=[^\n;=]*{path}", code)
    return any(re.search(shape, code) for shape in (
        path + OPENED, rf"(?:{FILE_CALL}['\"]|['\"]>+)[^'\"\n]*{path}", *(rf"\b{word}\)*{OPENED}|{FILE_CALL}{word}\b" for word in held)))


def own_file_writes(parts: list[guard.Part], at: int, cwd: Path) -> list[tuple[str, str]]:
    """(own file, the text written as far as it can be seen) for every write of one command to one of `OWN_FILES`."""
    part: guard.Part = parts[at]
    words: list[str] = part.words
    head: str = Path(words[0]).name if words else ""
    targets: list[str] = [target for op, target in part.redirects if ">" in op]
    if head == "tee" or (head in ("sed", "gsed", "perl") and guard.in_place(words)):
        targets += [word for word in words[1:] if not word.startswith("-")]
    elif head == "dd":
        targets += [word[3:] for word in words if word.startswith("of=")]
    names: list[str] = [name for name in map(own_file, targets) if name]
    if head in guard.INTERPRETERS:
        names += [name for name in OWN_FILES if code_writes(said(part), name)]
    found: list[tuple[str, str]] = [(name, produced(parts, at, cwd)) for name in names]
    if head in COPIERS:
        found += [(name, source_text(source, parts[:at], cwd)) for name, source in copied(words)]
    elif head in FETCHERS:
        found += [(name, UNSEEN) for name in map(own_file, fetched(words, folder_at(parts, at, cwd))) if name]
    return found


def own_file_denial(command: str, cwd: Path) -> str | None:
    """Refuse a command that visibly writes an approval or switches a guard off. A person does that; the plugin's own scripts and the
    setup steps, which copy the template and set other keys, are not affected."""
    parts: list[guard.Part] = guard.parts_of(command)
    for at, part in enumerate(parts):
        for name, text in own_file_writes(parts, at, cwd):
            shown: str = re.sub(r"\\+[nrt]", "\n", ESCAPED.sub(lambda found: chr(int(found[1], 16)), text))
            edits: bool = any(Path(word).name in ("sed", "gsed", "perl") for word in part.words[:1])
            off: bool = any(value.lower() != "true" for value in SWITCH_VALUE.findall(shown)) or (edits and LOOSE_VALUE.search(shown) is not None)
            if UNSEEN in shown or (APPROVALS_KEY.search(shown) if name == APPROVALS_FILE else off):
                return OWN_FILE_REASONS[name]
    return None


def bash_denial(payload: dict[str, Any], cwd: Path, policy: dict[str, Any]) -> str | None:
    """The reason the global tables refuse this Bash payload, or None (any other tool passes)."""
    if payload.get("tool_name") != "Bash":
        return None
    command: str = guard.command_of(payload)
    return (deny_reason(policy, command) or own_file_denial(command, Path.cwd()) or approval_denial(policy, command, cwd)
            or scanner_denial(policy, command))


def tool_path(payload: dict[str, Any], key: str) -> str:
    tool_input: Any = payload.get("tool_input")
    value: Any = tool_input.get(key) if isinstance(tool_input, dict) else None
    return value if isinstance(value, str) else ""


def relative_path(path: str, cwd: Path) -> str:
    """`path` relative to the repo when it sits inside it (`..` and `./` resolved), so `paths_deny` globs written for the repo
    match absolute and relative spellings alike. A path outside the repo is returned as written."""
    try:
        base: Path = cwd.resolve()
        target: Path = Path(path) if Path(path).is_absolute() else base / path
        return str(target.resolve().relative_to(base))
    except (ValueError, OSError):
        return path


def call_paths(payload: dict[str, Any], lines: list[list[str]], cwd: Path) -> list[str]:
    """Paths a call touches: a file tool's path fields, or every word (and `--flag=value` value) of a Bash command."""
    found: list[str] = [tool_path(payload, key) for key in PATH_KEYS]
    for words in lines:
        for word in words:
            found.append(word.split("=", 1)[1] if word.startswith("-") and "=" in word else "" if word.startswith("-") else word)
    return [relative_path(path, cwd) for path in found if path]


def docs_write(spec: dict[str, Any], path: str) -> bool:
    return agent_rules.path_denied(path, spec.get("docs_paths", [])) is not None


def call_classes(payload: dict[str, Any], table: dict[str, Any], lines: list[list[str]], cwd: Path) -> list[str]:
    """Task classes this call belongs to, by the `taskClasses` table: file tools by name (a write to a docs path is `docs`,
    not `build`), Bash by the same cmd / sub / flags rules the deny table uses."""
    tool: Any = payload.get("tool_name")
    classes: dict[str, Any] = table.get("taskClasses") or {}
    found: list[str] = [name for name in agent_rules.TASK_CLASSES if tool in (classes.get(name) or {}).get("tools", [])]
    if tool in WRITE_TOOLS and "build" in found and docs_write(classes.get("docs") or {}, relative_path(tool_path(payload, "file_path") or tool_path(payload, "notebook_path"), cwd)):
        found = ["docs" if name == "build" else name for name in found]
    if tool == "Bash":
        found += [name for name in agent_rules.TASK_CLASSES
                  if any(rule_matches(rule, words) for rule in (classes.get(name) or {}).get("rules", []) for words in lines)]
    return list(dict.fromkeys(found))


AUTH_API_KEY: Final[str] = "api-key"


def agent_profile_of(agent: str, cwd: Path, entry: dict[str, Any] | None = None) -> dict[str, Any]:
    """The profile behind `agent`: its roster entry's `profile:` pointer when it has one (an alias), else its own name."""
    from profiles import Profiles  # noqa: PLC0415 - only a rules-limited agent needs the profiles
    pointer: Any = (entry or {}).get("profile")
    return Profiles.load(project=cwd).get(pointer if isinstance(pointer, str) and pointer else agent) or {}


def agent_profile_auth(agent: str, cwd: Path) -> str | None:
    """`api-key` for an API-key profile whatever its roster entry says, else the profile's own `auth`."""
    profile: dict[str, Any] = agent_profile_of(agent, cwd)
    if profile.get("keyRequired") is True:
        return AUTH_API_KEY
    return profile.get("auth") if isinstance(profile.get("auth"), str) else None


def unreadable(config: Path) -> bool:
    """True when the config exists but cannot be read as text."""
    try:
        config.read_text(encoding="utf-8")
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return True
    return False


def agent_denial(payload: dict[str, Any], cwd: Path, policy: dict[str, Any], agent: str) -> str | None:
    """The reason the rules of agent `agent` refuse this tool call, or None. An agent with no rules is not restricted; an
    API-key agent missing from the roster (or whose roster cannot be read) gets the API-key defaults."""
    config: Path = cwd / state_io.CONFIG_REL
    if unreadable(config):
        profile: dict[str, Any] = agent_profile_of(agent, cwd)
        limited: bool = profile.get("keyRequired") is True or profile.get("auth") == AUTH_API_KEY
        return f"agent-rules: {agent}: the roster config cannot be read; ask the person to check {state_io.CONFIG_REL}" if limited else None
    entry: dict[str, Any] | None = agent_rules.entry_for(agent, config)
    profile = agent_profile_of(agent, cwd, entry)
    if entry is None and profile.get("keyRequired") is True:
        entry = {"name": agent, "auth": None, "rules": {}}
    if entry is None:
        return None
    auth: str | None = AUTH_API_KEY if profile.get("keyRequired") is True else (entry.get("auth") or profile.get("auth"))
    rules: dict[str, Any] = agent_rules.effective_rules(entry, auth)
    if not rules:
        return None
    command: str = guard.command_of(payload)
    parts: list[guard.Part] = guard.parts_of(command) if payload.get("tool_name") == "Bash" else []
    lines: list[list[str]] = [part.words for part in parts]
    if rules.get("read_only") is True and payload.get("tool_name") in WRITE_TOOLS:
        return f"agent-rules: {agent} is read-only and may not use {payload['tool_name']}"
    for task in call_classes(payload, policy, lines, cwd):
        allowed, why = agent_rules.permits(rules, task_class=task)
        if not allowed:
            return f"agent-rules: {agent}: {why}"
    allowed, why = agent_rules.permits(rules, paths=call_paths(payload, [[*part.raw, *part.words] for part in parts], cwd))
    return None if allowed else f"agent-rules: {agent}: {why}"


def decide(payload: dict[str, Any], cwd: Path, policy: dict[str, Any] | None = None) -> str | None:
    """The reason to refuse this PreToolUse payload, or None. The global tables apply to Bash; the calling agent's own rules
    (`DTS2_AGENT`) then apply to every guarded tool, on top of them."""
    agent: str = os.environ.get(agent_rules.AGENT_VAR, "")
    if payload.get("tool_name") != "Bash" and not agent:
        return None
    table: dict[str, Any] = policy if policy is not None else load_policy()
    return bash_denial(payload, cwd, table) or (agent_denial(payload, cwd, table, agent) if agent else None)


def deny_output(reason: str) -> str:
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                              "permissionDecisionReason": f"dts2-harness policy: {reason}"}})


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cwd", default=".")
    parser.add_argument("--deny-exit-code", type=int, choices=(0, 2), default=0,
                        help="exit code on a refusal; 2 for agents that block only on exit 2 (Muse)")
    args = parser.parse_args()
    try:
        payload: Any = json.loads(sys.stdin.read())
    except ValueError:
        return 0
    if not isinstance(payload, dict):
        return 0
    cwd: Path = guard.enter(args.cwd)
    try:
        reason: str | None = decide(payload, cwd)
    except Exception as exc:  # noqa: BLE001 - a crash must not let a push or a merge through silently
        reason = guard.crash_denial("policy gate", exc, payload)
        if reason is None and os.environ.get(agent_rules.AGENT_VAR):  # a rules-limited agent fails closed on every tool
            reason = f"the policy gate failed ({type(exc).__name__}) for a rules-limited agent; tell the person who runs it"
    if reason is not None:
        print(deny_output(reason))
        if args.deny_exit_code:
            print(reason, file=sys.stderr)
        guard.log_denial(cwd, LOG_REL, reason, payload)
    return args.deny_exit_code if reason is not None else 0


if __name__ == "__main__":
    sys.exit(main())
