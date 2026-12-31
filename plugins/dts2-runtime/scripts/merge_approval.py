#!/usr/bin/env python3
"""The owner approves one PR merge in chat: "merge PR 42", "yes, merge owner/repo#42" or "merge <PR URL>".

`grant` runs from the UserPromptSubmit hook (`hooks/merge-approval.sh`). It accepts a message only when the WHOLE message is a
merge approval that names the PR (see `merge_refs`); a question, a condition, a quote, a paste, wrapped text or a bare "yes"
never matches. It reads the open PR and records `owner/repo#42@<head sha>:<base branch>` under `dts2_approvals.merge`, so a later
push or a new base branch voids the approval. A message that holds the merge back ("don't merge PR 42", "hold off") removes it.

`plant` runs from a PreToolUse hook. UserPromptSubmit also fires for prompts nobody typed (a scheduled prompt, a message from
another session), and the payload does not say which. So an agent's tool call that would schedule or send such a message, or start
an agent CLI with one, is refused.

What a typed approval does (`verdict`): the two merge gates let one exact command through without a merge-go and without the
sensitive-path rule, once every check that has been reported or started is green:

    gh pr merge 42 -R owner/repo --merge --match-head-commit <40-character sha>

(`--squash` or `--rebase` in place of `--merge`.) Any other spelling, flag, prefix or second command gets nothing from the approval
and meets the ordinary gates. Parsing gh's full flag grammar here would be a way around the approval.

This is a workflow gate for cooperating agents, not a defense against a hostile local process (see approvals.py)."""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Final, NamedTuple
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))
import approvals  # noqa: E402
import guard  # noqa: E402
import hook_util  # noqa: E402
import policy_gate  # noqa: E402

KIND: Final[str] = "merge"
MAX_REFS: Final[int] = 4
SHORT_MESSAGE_CHARS: Final[int] = 400
PER_PAGE: Final[int] = 100
SETTING: Final[str] = "merge_from_chat"
PROJECT_DIR_VAR: Final[str] = "CLAUDE_PROJECT_DIR"
PS_TIMEOUT_S: Final[int] = 3
GITHUB_HOST: Final[str] = "github.com"
MESSAGE_KEYS: Final[frozenset[str]] = frozenset({"prompt", "message", "messages", "text", "body", "content", "input", "instructions", "initial_message"})
MESSAGE_TOOL: Final[re.Pattern[str]] = re.compile(r"send|message|prompt|thread|session|schedul|trigger|agent|reply|cron|task|handback|wakeup", re.I)
HOLD_ONLY_WORDS: Final[int] = 3
AGENT_WORD: Final[re.Pattern[str]] = re.compile(
    rf"(?<![\w.-])(?:{'|'.join(sorted(approvals.AGENT_PROCESSES))})(?![\w./-])|@anthropic-ai/claude-code", re.I)
QUOTED: Final[re.Pattern[str]] = re.compile(r"(?P<mark>['\"])(?P<text>.*?)(?P=mark)", re.S)

SLUG_TEXT: Final[str] = r"[a-z0-9_][a-z0-9_-]*/(?!\.{1,2}(?![a-z0-9_.-]))[a-z0-9_.][a-z0-9_.-]*"
MARKED_TEXT: Final[str] = rf"(?:https://github\.com/{SLUG_TEXT}/pull/[0-9]{{1,7}}/?|(?:{SLUG_TEXT})?#[0-9]{{1,7}})"
REF_TEXT: Final[str] = rf"(?:{MARKED_TEXT}|[0-9]{{1,7}})"
NOUN_TEXT: Final[str] = r"(?:the\s+)?(?:prs?|pull\s+requests?)\s+"
LEAD_TEXT: Final[str] = r"(?:(?:yes|yep|ok|okay|sure|approved|please|go\s+ahead(?:\s+and)?|you\s+can|you\s+may|let's)[,.!:]?\s+){0,4}"
JOIN_TEXT: Final[str] = r"(?:\s*,\s+(?:and\s+)?|\s+and\s+)"
# After "PR" plain numbers are clear; without it every reference carries its own mark, because "merge 2" may answer a numbered list.
NAMED_TEXT: Final[str] = rf"{NOUN_TEXT}{REF_TEXT}(?:{JOIN_TEXT}(?:{NOUN_TEXT})?{REF_TEXT})*"
BARE_TEXT: Final[str] = rf"{MARKED_TEXT}(?:{JOIN_TEXT}{MARKED_TEXT})*"
APPROVAL: Final[re.Pattern[str]] = re.compile(rf"{LEAD_TEXT}merge\s+(?P<refs>{NAMED_TEXT}|{BARE_TEXT})(?:,?\s+(?:please|now)){{0,2}}[.!]?")
REF: Final[re.Pattern[str]] = re.compile(
    rf"(?:https://github\.com/(?P<url_slug>{SLUG_TEXT})/pull/|(?P<slug>{SLUG_TEXT})#|#)?(?P<number>[0-9]{{1,7}})(?![0-9])/?")
HOLD: Final[re.Pattern[str]] = re.compile(
    r"\b(?:\w+n't|dont|wont|cant|isnt|shouldnt|no|not|never|hold\w*|wait\w*|stop\w*|cancel\w*|revoke\w*|undo|unapprove\w*|withdraw\w*|leave|"
    r"pause|abort|skip|close|reject\w*|changed\s+my\s+mind)\b")
MERGE_WORD: Final[re.Pattern[str]] = re.compile(r"\b(?:merg\w*|prs?|pull\s+requests?|ship\w*)\b")
ANY_NUMBER: Final[re.Pattern[str]] = re.compile(r"(?<![0-9])[0-9]{1,7}(?![0-9])")
NAMED_NUMBER: Final[re.Pattern[str]] = re.compile(r"(?:#|/pull/|\bprs?\s+|\bpull\s+requests?\s+|\bmerg(?:e|ing)\s+)([0-9]{1,7})\b")
COMMAND: Final[re.Pattern[str]] = re.compile(
    r"[ \t\n]*gh pr merge (?P<number>[0-9]{1,7}) -R (?P<slug>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+) --(?:merge|squash|rebase) --match-head-commit (?P<sha>[0-9a-f]{40})[ \t\n]*")


class PrRef(NamedTuple):
    """One PR a message names; `slug` is empty when only a number was typed."""

    slug: str
    number: str


class LivePr(NamedTuple):
    """What GitHub says about an open PR right now."""

    head: str
    base: str


def plain(prompt: str) -> str | None:
    """The message in lower case with straight apostrophes; None when it holds any other non-ASCII character (a look-alike)."""
    text: str = prompt.translate(approvals.APOSTROPHES).strip()
    return text.lower() if text.isascii() else None


def merge_refs(prompt: str) -> list[PrRef]:
    """The PRs an approval names, or [] when the message is anything other than one plain merge approval."""
    text: str | None = plain(prompt)
    if text is None or len(text) > SHORT_MESSAGE_CHARS or len(text.splitlines()) != 1:
        return []
    match = APPROVAL.fullmatch(text)
    if match is None:
        return []
    found: list[PrRef] = [PrRef(m.group("url_slug") or m.group("slug") or "", m.group("number")) for m in REF.finditer(match.group("refs"))]
    one_scope: bool = len({bool(ref.slug) for ref in found}) == 1  # "o/lib#7 and #8" does not say where #8 is
    return found if one_scope and len(found) <= MAX_REFS else []


def typed_keys(repo: Path) -> list[str]:
    """The approvals recorded from chat; a number the person wrote by hand has no `@`."""
    return [key for key in approvals.read_approvals(repo).get(KIND, []) if "@" in key]


def held_keys(prompt: str, keys: list[str]) -> list[str]:
    """The typed approvals a message holds back. Read loosely on purpose, since this only ever removes an approval. The numbers
    it shares with recorded approvals decide; a PR that was never approved holds nothing; "hold the merge" or a bare "hold off"
    holds them all. In a long message only a number written as a PR counts."""
    text: str = prompt.translate(approvals.APOSTROPHES).lower()
    if HOLD.search(text) is None:
        return []
    named: set[str] = set(NAMED_NUMBER.findall(text))
    short: bool = len(text) <= SHORT_MESSAGE_CHARS
    numbers: set[str] = set(ANY_NUMBER.findall(text)) if short or named else set()
    held: list[str] = [key for key in keys if key.partition("@")[0].rpartition("#")[2] in numbers]
    if held or named or not short:
        return held
    return keys if MERGE_WORD.search(text) or len(text.split()) <= HOLD_ONLY_WORDS else []


def approval_key(slug: str, number: str, pr: LivePr) -> str:
    return f"{slug.lower()}#{number}@{pr.head}:{pr.base}"


def approval_root(cwd: Path) -> Path:
    """The one directory whose approvals count: the session's project, where the hook writes them. A checkout the agent has moved
    to does not count, because a pull request could carry its own approvals file."""
    project: str = os.environ.get(PROJECT_DIR_VAR, "")
    return Path(project) if project else cwd


def is_tracked(root: Path) -> bool:
    """True when git tracks the approvals file, so a commit could have written it."""
    return guard.run([*guard.binary("DTS2_GIT_BIN", "git"), "ls-files", "--error-unmatch", approvals.MARKER_REL], root) is not None


def recorded(slug: str, number: str, sha: str, cwd: Path) -> list[str]:
    """Typed approvals for this PR at this sha; none while `merge_from_chat` is off or git tracks the approvals file."""
    root: Path = approval_root(cwd)
    prefix: str = f"{slug.lower()}#{number}@{sha}:"
    keys: list[str] = [key for key in typed_keys(root) if key.startswith(prefix)]
    if not keys or is_tracked(root):
        return []
    from lanes.planner import read_setting  # noqa: PLC0415 - only needed once an approval matches
    return keys if read_setting(root, SETTING, "true") == "true" else []


def agent_launches() -> int | None:
    """How many agent CLIs this process runs under, or None when the process table cannot be read. A hook runs under one; two
    means an agent started this session from its own shell. A session that was detached from its parent looks like one."""
    try:
        done = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,args="], capture_output=True, text=True, timeout=PS_TIMEOUT_S, check=True)
    except (OSError, subprocess.SubprocessError):
        return None
    table: dict[int, tuple[int, list[str]]] = {}
    for line in done.stdout.splitlines():
        parts: list[str] = line.split(None, 2)
        if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
            words: list[str] = parts[2].strip().split()
            table[int(parts[0])] = (int(parts[1]), words)
    pid: int = os.getppid()
    if pid not in table:
        return None
    count: int = 0
    for _ in range(approvals.MAX_ANCESTORS):
        if pid not in table:
            break
        parent, words = table[pid]
        name: str = Path(words[0]).name if words else ""  # case kept: the desktop app is "Claude", the CLI "claude"
        count += name in approvals.AGENT_PROCESSES or approvals.is_claude(words)
        pid = parent
    return count


def project_slug(repo: Path, session_cwd: str) -> str | None:
    """owner/repo for a number typed without one: the project's own repo, unless the session has moved to a different one."""
    here: str | None = guard.repo_slug("", "", repo)
    moved: str | None = guard.repo_slug("", "", Path(session_cwd)) if session_cwd else here
    return here if here and (moved or here).lower() == here.lower() else None


def live_pr(slug: str, number: str, cwd: Path) -> LivePr | None:
    """Head and base of an open PR on github.com; None when it is not open or cannot be read."""
    if os.environ.get("GH_HOST", GITHUB_HOST) not in ("", GITHUB_HOST):
        return None
    data: Any = policy_gate.gh_json(["api", f"repos/{slug}/pulls/{number}"], cwd)
    if not isinstance(data, dict) or data.get("state") != "open":
        return None
    head: Any = data.get("head")
    base: Any = data.get("base")
    sha: Any = head.get("sha") if isinstance(head, dict) else None
    ref: Any = base.get("ref") if isinstance(base, dict) else None
    return LivePr(sha, ref) if isinstance(sha, str) and guard.HEAD_SHA.match(sha) and isinstance(ref, str) and ref else None


def grant_one(ref: PrRef, repo: Path, session_cwd: str) -> str:
    slug: str | None = ref.slug or project_slug(repo, session_cwd)
    if slug is None:
        return f"dts2: PR {ref.number} was not approved: cannot tell which repository it is in; the owner can type merge owner/repo#{ref.number}"
    if is_tracked(repo):
        return f"dts2: {slug}#{ref.number} was not approved: git tracks {approvals.MARKER_REL}, so approvals in it cannot be trusted; untrack it"
    pr: LivePr | None = live_pr(slug, ref.number, repo)
    if pr is None:
        return f"dts2: {slug}#{ref.number} was not approved: it is not an open PR, or gh cannot read it"
    try:
        saved: bool = approvals.grant(repo, KIND, approval_key(slug, ref.number, pr))
    except OSError:
        saved = False
    if not saved:
        return f"dts2: {slug}#{ref.number} was not approved (the approvals file could not be written)"
    return (f"dts2: the owner approved merging {slug}#{ref.number} into {pr.base} at {pr.head}. It covers that commit only. Once every check "
            f"has finished green, run exactly: gh pr merge {ref.number} -R {slug} --merge --match-head-commit {pr.head}")


def grant_from_prompt(raw: str, repo: Path) -> list[str]:
    """The context lines for one UserPromptSubmit payload: none unless the message approves or holds back a merge."""
    payload: dict[str, Any] = parsed(raw)
    prompt: Any = payload.get("prompt")
    if not isinstance(prompt, str) or os.environ.get("DTS2_SON") or hook_util.machine_prompt(prompt, anywhere=True):
        return []
    refs: list[PrRef] = merge_refs(prompt)
    if not refs:
        return withdraw(prompt, repo)
    if agent_launches() != 1:
        refused: str = "dts2: nothing approved: another agent seems to have started this session, or its parent processes cannot be read"
        print(refused, flush=True)
        return [refused]
    session_cwd: Any = payload.get("cwd")
    lines: list[str] = []
    for ref in dict.fromkeys(refs):
        lines.append(grant_one(ref, repo, session_cwd if isinstance(session_cwd, str) else ""))
        print(lines[-1], flush=True)  # one at a time: a slow lookup must not hide an approval that was already recorded
    return lines


def withdraw(prompt: str, repo: Path) -> list[str]:
    """Drop the typed approvals the message holds back; hand-written entries are left alone."""
    held: list[str] = held_keys(prompt, typed_keys(repo))
    if not held:
        return []  # nothing recorded here: the gates refuse the merge anyway
    try:
        removed: bool = all(approvals.revoke(repo, KIND, key) for key in held)
    except (OSError, ValueError):
        removed = False
    outcome: str = "is withdrawn" if removed else "could NOT be withdrawn (the approvals file could not be written); do not merge it"
    lines: list[str] = [f"dts2: the owner's merge approval for {key.partition('@')[0]} {outcome}" for key in held]
    print("\n".join(lines), flush=True)
    return lines


def parsed(raw: str) -> dict[str, Any]:
    try:
        payload: Any = json.loads(raw)
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def messages_in(payload: Any) -> list[str]:
    """Every string stored under a message-like key, at any depth (a title or a search query is not a message)."""
    found: list[str] = []
    waiting: list[tuple[str, Any]] = [("", payload)]
    while waiting:  # a loop, not recursion: a deeply nested payload must not end the check early
        key, value = waiting.pop()
        if isinstance(value, str) and key in MESSAGE_KEYS:
            found.append(value)
        elif isinstance(value, dict):
            waiting += [(str(name).lower(), item) for name, item in value.items()]
        elif isinstance(value, list):
            waiting += [(key, item) for item in value]
    return found


def launch_texts(command: str) -> list[str]:
    """Everything a shell line could hand to an agent it starts: every word, every quoted text inside a word (a program given to
    `python3 -c`), and every raw line (a here-document). Empty when nothing on the line starts one."""
    lines: list[list[str]] = guard.segments(command)
    if not any(starts_agent(words) for words in lines):
        return []
    words: list[str] = [word for line in lines for word in line]
    return [*words, *(match["text"] for word in words for match in QUOTED.finditer(word)), *command.splitlines()]


TEXT_HEADS: Final[frozenset[str]] = frozenset({
    "echo", "printf", "grep", "egrep", "fgrep", "rg", "man", "cat", "less", "head", "tail",
    "which", "type", "diff", "wc", "git", "gh",
})


def starts_agent(words: list[str]) -> bool:
    """True when the command names an agent CLI anywhere (behind `setsid`, `tmux new-session --`, `ssh host`, inside `python3 -c`),
    or types into a terminal pane. A command that only prints or searches text, and git or gh, starts none."""
    if not words or Path(words[0]).name in TEXT_HEADS:
        return False
    return "send-keys" in words or any(AGENT_WORD.search(word) for word in words)


def plant_denial(raw: str) -> str | None:
    """Refusal for an agent's tool call that carries a message which would read as the owner's merge approval."""
    payload: dict[str, Any] = parsed(raw)
    tool: str = str(payload.get("tool_name"))
    texts: list[str] = []
    if tool == "Bash":
        texts = launch_texts(guard.command_of(payload))
    elif MESSAGE_TOOL.search(tool.rpartition("__")[2]):
        texts = messages_in(payload.get("tool_input"))
    if not any(merge_refs(text) for text in texts):
        return None
    return ("this message would read as the owner's merge approval where it arrives, and only the owner gives that. "
            "Ask the owner to type it, or word the message as a report")


def listed(data: Any, key: str) -> list[dict[str, Any]] | None:
    """The complete list under `key` of one API page; None when it is unreadable or cut short."""
    items: Any = data.get(key) if isinstance(data, dict) else None
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        return None
    return items if data.get("total_count") == len(items) else None


def ruleset_checks(rules: Any) -> set[str] | None:
    """Names of the status checks a branch's rulesets require; None when the list is unreadable, cut short or malformed."""
    if not isinstance(rules, list) or len(rules) >= PER_PAGE or not all(isinstance(rule, dict) for rule in rules):
        return None
    names: set[str] = set()
    for rule in rules:
        if rule.get("type") != "required_status_checks":
            continue
        params: Any = rule.get("parameters")
        items: Any = params.get("required_status_checks") if isinstance(params, dict) else None
        if not isinstance(items, list) or not all(isinstance(item, dict) and item.get("context") for item in items):
            return None
        names |= {str(item["context"]) for item in items}
    return names


def checks_refusal(slug: str, base: str, sha: str, cwd: Path) -> str | None:
    """None when every check reported on `sha` has finished green, at least one really passed, no check suite is still running
    and none that the base's rulesets require is missing. Anything unreadable or cut short refuses. Classic branch protection and
    required workflows are left to GitHub, which enforces them at the merge."""
    paths: tuple[str, ...] = (f"rules/branches/{quote(base, safe='')}", f"commits/{sha}/check-runs", f"commits/{sha}/status", f"commits/{sha}/check-suites")
    with ThreadPoolExecutor(len(paths)) as pool:  # side by side, so slow lookups still fit in the hook's timeout
        pages: list[Any] = list(pool.map(lambda path: policy_gate.gh_json(["api", f"repos/{slug}/{path}?per_page={PER_PAGE}"], cwd), paths))
    required: set[str] | None = ruleset_checks(pages[0])
    runs, statuses, suites = listed(pages[1], "check_runs"), listed(pages[2], "statuses"), listed(pages[3], "check_suites")
    if required is None or runs is None or statuses is None or suites is None:
        return f"cannot read every check on {sha[:10]}, so the approved merge fails closed; retry"
    results: list[tuple[str, bool]] = [
        (str(r.get("name")), r.get("status") == "completed" and r.get("conclusion") in policy_gate.GREEN_CONCLUSIONS) for r in runs]
    results += [(str(s.get("context")), s.get("state") == "success") for s in statuses]
    red: set[str] = {name for name, green in results if not green} | (required - {name for name, _ in results})
    if red:
        return f"the owner approved this merge, but these checks are not green on {sha[:10]}: {', '.join(sorted(red))}"
    # An app that never reports leaves an empty suite queued forever, so only a suite with runs in it is waited for.
    if any(s.get("latest_check_runs_count") and s.get("status") != "completed" for s in suites):
        return f"checks are still running on {sha[:10]}, so the approved merge waits"
    passed: bool = any(r.get("conclusion") == "success" for r in runs) or bool(statuses)
    return None if passed else f"no check has passed on {sha[:10]} yet, so the approved merge waits"


def verdict(command: str, cwd: Path) -> tuple[bool, str | None]:
    """(is this the exact merge the owner approved in chat, why it must still wait or None). Used by the merge guard."""
    match = COMMAND.fullmatch(command)
    if match is None:
        return False, None
    slug, number, sha = match.group("slug"), match.group("number"), match.group("sha")
    keys: list[str] = recorded(slug, number, sha, cwd)
    if not keys:
        return False, None
    pr: LivePr | None = live_pr(slug, number, cwd)
    if pr is None:
        return True, f"{slug}#{number} is not an open PR, or gh cannot read it, so the approved merge fails closed"
    if approval_key(slug, number, pr) not in keys:
        return True, f"{slug}#{number} has a new head ({pr.head[:10]}) or base ({pr.base}) since the owner approved it; ask the owner again"
    return True, checks_refusal(slug, pr.base, sha, cwd)


def is_approved_command(command: str, cwd: Path) -> bool:
    """True when the command is the exact merge of a PR the owner approved at that sha. No lookup: the merge guard makes those."""
    match = COMMAND.fullmatch(command)
    return match is not None and bool(recorded(match.group("slug"), match.group("number"), match.group("sha"), cwd))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".")
    parser.add_argument("cmd", choices=("grant", "plant"), help="grant: UserPromptSubmit payload on stdin; plant: PreToolUse payload on stdin")
    args = parser.parse_args(argv)
    raw: str = sys.stdin.read()
    if args.cmd == "grant":
        grant_from_prompt(raw, Path(args.repo))
        return 0
    reason: str | None = plant_denial(raw)
    if reason is not None:
        print(guard.deny_output(reason))
    return 0


if __name__ == "__main__":
    sys.exit(main())
