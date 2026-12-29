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
The tokenizer is `guard.py`'s, not a copy. A line that hides its command word behind a shell expansion is refused when it names
a policy tool (fail closed). Denials are printed as PreToolUse JSON and exit 0."""
from __future__ import annotations

import argparse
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
MAX_DEPTH: Final[int] = 4
MIN_ABBREV: Final[int] = 5
RUNNERS: Final[frozenset[str]] = frozenset({"npx", "pnpx", "bunx"})
PACKAGE_MANAGERS: Final[frozenset[str]] = frozenset({"pnpm", "yarn", "npm", "bun"})
RUNNER_VERBS: Final[frozenset[str]] = frozenset({"dlx", "exec", "x"})
ALIASES: Final[dict[str, str]] = {"flyctl": "fly", "ntl": "netlify", "vc": "vercel"}
TEXT_HEADS: Final[frozenset[str]] = frozenset({"echo", "printf", "grep", "egrep", "fgrep", "rg", "man", "cat", "less", "head", "tail",
                                               "which", "type", "diff", "wc", "git", "gh"})
ASSIGNMENT: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
UNATTENDED_VARS: Final[tuple[str, ...]] = ("DTS2_SON", "DTS2_UNATTENDED")
TRUE_WORDS: Final[frozenset[str]] = frozenset({"1", "true", "yes", "on"})
SCANNERS: Final[tuple[tuple[str, str], ...]] = (("DTS2_GITLEAKS_BIN", "gitleaks"), ("DTS2_TRUFFLEHOG_BIN", "trufflehog"))
PR_NUMBER: Final[re.Pattern[str]] = re.compile(r"^(?:\d+|https://[^\s]+/pull/(\d+))$")
HEAD_SHA: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{7,40}$")
REPO_FROM_URL: Final[re.Pattern[str]] = re.compile(r"^https://[^/\s]+/([^/\s]+/[^/\s]+)/pull/\d+")
MAX_LISTED_FILES: Final[int] = 100  # gh lists at most this many changed files; a full list may be cut short
HIDDEN_WORDS: Final[tuple[str, ...]] = ("push", "merge", "deploy", "publish", "secret")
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


def skip_flags(words: list[str], start: int, valued: bool = True, env: bool = False) -> int:
    """Index of the first word after the flags that begin at `start`. `valued` lets a flag take the next word as its value (the
    guard's table, or env's own `-u`, `-C`, `-S`); `env` flags like `-i` never do."""
    index: int = start
    while index < len(words) and (words[index].startswith("-") or guard.DURATION.match(words[index])):
        if env and words[index].startswith("-"):
            index += guard.env_flag_width(words[index])
            continue
        index += 2 if valued and words[index] in guard.FLAG_WITH_VALUE else 1
    return index


def peel(words: list[str], valued: bool) -> list[str]:
    """The command behind assignments and wrappers (`env -i`, `sudo`, `command`, `timeout 5` ...). Unlike the guard's stripper,
    `env -i gh ...` keeps `gh`; `valued` decides whether another wrapper's flag swallows the next word."""
    words = guard.strip_reserved(words)
    while words:
        name: str = Path(words[0]).name
        if ASSIGNMENT.match(words[0]):
            words = words[1:]
        elif name in guard.WRAPPERS:
            words = words[skip_flags(words, 1, valued, env=name == "env"):]
        else:
            break
        words = guard.strip_reserved(words)
    return words


def bare_env(words: list[str]) -> bool:
    """True when the command, behind any wrappers, is `env` / `printenv` with no operand (it prints the whole environment)."""
    return any(bare_env_variant(words, valued) for valued in (True, False))


def bare_env_variant(words: list[str], valued: bool) -> bool:
    index: int = 0
    while index < len(words):
        word: str = words[index]
        name: str = Path(word).name
        if ASSIGNMENT.match(word):
            index += 1
        elif name in ("env", "printenv"):
            rest: list[str] = words[skip_flags(words, index + 1, valued, env=name == "env"):]
            operands: list[str] = [w for w in rest if not ASSIGNMENT.match(w)] if name == "env" else [w for w in rest if not w.startswith("-")]
            return not operands
        elif name in guard.WRAPPERS:
            index = skip_flags(words, index + 1, valued)
        else:
            return False
    return False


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
        index = index + 2 if words[index] in ("-p", "--package", "-c", "--call") else max(skip_flags(words, index), index + 1)
        if index > 0 and index <= len(words) and words[index - 1] == "--":
            return index
    return index


def split_segments(command: str) -> list[str]:
    """Split a shell line on `;` `&&` `||` `|` `&` and newlines that sit outside quotes, so `bash -c "a; b"` stays one part."""
    parts: list[str] = []
    current: list[str] = []
    quote: str = ""
    index: int = 0
    while index < len(command):
        char: str = command[index]
        if quote:
            if quote == '"' and char == "\\" and index + 1 < len(command):
                current.append(command[index:index + 2])
                index += 2
                continue
            quote = "" if char == quote else quote
        elif char in "'\"":
            quote = char
        elif char == "\\" and index + 1 < len(command):
            current.append(char)
            index += 1
            char = command[index]
        elif char in ";|&\n":
            parts.append("".join(current))
            current = []
            index += 1
            continue
        current.append(char)
        index += 1
    parts.append("".join(current))
    return parts


def expand(command: str, depth: int = 0) -> list[list[str]]:
    """Every simple command the line can run, as raw words with wrappers still in place and again unwrapped, descending into
    `$(...)`, backticks, `eval`, `bash -c` and quoted multi-word arguments of other commands. Each is a `Words`. Every reading of the
    line (`guard.views`) adds its commands."""
    if depth > MAX_DEPTH:
        return []
    return [words for text, source in guard.views(command) for words in expand_view(text, source, depth)]


def expand_view(text: str, source: str, depth: int) -> list[list[str]]:
    """`expand` for one reading of the line."""
    found: list[list[str]] = []
    for inner in guard.substitutions(guard.mask_literals(guard.join_continuations(source))):  # '$(x)' in single quotes is text
        found += expand(inner, depth + 1)
    for part in split_segments(guard.mask_literals(guard.join_continuations(text))):
        try:
            words, _ = guard.tokenize(guard.cleaned(part))
        except ValueError:
            words = guard.cleaned(part).split()
        words = guard.strip_reserved(words)
        if not words:
            continue
        split: bool = guard.unquoted_expansion(guard.argument_text(guard.cleaned(part)))
        found.append(guard.Words(words, split))
        found += carried(words, depth)
        for valued in (True, False):
            inner_words: list[str] = unwrap_runner(peel(words, valued))
            if inner_words and inner_words != words:
                found.append(guard.Words(inner_words, split))
                found += carried(inner_words, depth)
    return found


def command_lines(command: str) -> list[list[str]]:
    """`expand` of the line the gates judge: a data heredoc's body is text, not commands (see `guard.heredoc_view`)."""
    return expand(guard.unroll(guard.heredoc_view(command).text))


def carried(words: list[str], depth: int) -> list[list[str]]:
    """`nested` of masked words. A variable outside single quotes is put into the inner text by the outer shell first."""
    found: list[list[str]] = nested([guard.unmask_literals(w) for w in words], depth)
    if any(guard.expands(w) for w in words[1:]):
        guard.paste(found)
    return found


def nested(words: list[str], depth: int) -> list[list[str]]:
    """Commands carried inside this command's arguments: `eval ...`, `sh -c "..."`, and a quoted multi-word argument of a
    command that is not a text printer or git/gh itself (`ssh host 'git push -f'`)."""
    head: str = Path(words[0]).name
    if head == "eval":
        return expand(" ".join(words[1:]), depth + 1)
    if head in guard.SHELLS:
        flags: list[int] = [i for i, w in enumerate(words[1:], 1) if guard.SHELL_C.match(w)]
        return expand(words[flags[0] + 1], depth + 1) if flags and flags[0] + 1 < len(words) else []
    if head in TEXT_HEADS:
        return []
    found: list[list[str]] = []
    for word in words[1:]:
        if re.search(r"\s", word) and any(re.search(rf"\b{tool}\b", word) for tool in POLICY_TOOLS):
            found += expand(word, depth + 1)
    return found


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
    if rule.get("allow"):  # every use of the tool but these sub-commands and flags: `vercel`, `vercel --yes`, `vercel ./app`, `vercel promote x`
        return not any(word in rule["allow"] for word in (*positionals, *flags))
    if rule.get("sub") and not has_sequence(positionals, rule["sub"], sub_slack(words)):
        return False
    if not (rule.get("flags") or rule.get("short_flags") or rule.get("plus_refspec")):
        return True
    if any(flag_hit(flag, rule) for flag in flags):
        return True
    return bool(rule.get("plus_refspec")) and any(p.startswith("+") and len(p) > 1 for p in positionals[1:])


# Expansions that give many words even inside double quotes: "$@", "${@}", "${a[@]}", "${!p@}" and their slices.
MULTI_WORD_EXPANSION: Final[re.Pattern[str]] = re.compile(r"\$@|\$\{@|\$\{!?\w+\[@\]|\$\{!\w+@\}")

# gh flags that take a value in every gh sub-command that has them (pflag reads the next word as the value even when it starts
# with `-`): long forms and the global -R only. Short forms are left out because their meaning changes per sub-command (`-s`
# is a boolean in `gh pr merge`), and `--commit` because it takes an optional value in `gh browse`. A flag not listed keeps
# main's fail-closed refusal.
GH_VALUE_FLAGS: Final[frozenset[str]] = frozenset({
    "-R", "--body", "--body-file", "--title", "--repo", "--base", "--head", "--json", "--jq", "--template", "--label",
    "--assignee", "--reviewer", "--milestone", "--project", "--search", "--limit", "--state", "--author", "--branch",
    "--workflow", "--ref", "--hostname", "--subject", "--match-head-commit", "--job", "--attempt",
})


def expansion_hides_flags(rule: dict[str, Any], words: list[str]) -> bool:
    """A flag-checked rule for a command whose arguments hold a `$` cannot be judged; refuse it (fail closed). A rule with a
    `sub` only judges commands that run that sub-command; a flag-only rule judges every command of its tool. For gh, a
    double-quoted expansion that is the value of a value-taking flag is one word gh reads as that value, so it passes; any
    unquoted expansion on a gh command is refused, because the shell may split it into extra words such as `--admin`."""
    view = tool_view(words)
    if view is None or view[0] not in rule.get("cmd", []) or not (rule.get("flags") or rule.get("short_flags")):
        return False
    _, positionals, flags = view
    skip: int = len(rule["sub"]) if rule.get("sub") else 0
    if skip and not has_sequence(positionals, rule["sub"], sub_slack(words)):
        return False
    if view[0] == "gh":
        unwrapped: list[str] = unwrap_runner(words)
        if not rule.get("sub") and tuple(unwrapped[1:3]) in guard.GH_READS and not getattr(words, "pasted", True):
            return False  # these only print, whatever comes after them
        expanded: list[str] = [w for w in unwrapped[1:] if "$" in w or "`" in w]
        if expanded and getattr(words, "split", True):
            return True
        if any(MULTI_WORD_EXPANSION.search(outside_substitutions(w)) for w in expanded):
            return True  # "$@", "${a[@]}", "${!p@}" expand to many words even inside double quotes
        positionals, flags = gh_free_words(guard.gh_words(unwrapped)[0])
    return any(arg.startswith(("$", "`")) for arg in positionals[skip:]) or any("$" in flag or "`" in flag for flag in flags)


def substitution_end(word: str, start: int) -> int | None:
    """Index just past the `)` that closes the `$(` opened before `start`; a `)` inside single quotes does not close it. None when it
    never closes or holds another `$(`, a double quote or a backslash: the tokenizer has already dropped some of those, so what is
    left cannot be read with certainty and the caller keeps the whole word (fail closed)."""
    j: int = start
    while j < len(word):
        char: str = word[j]
        if char in '"\\' or word.startswith("$(", j):
            return None
        if char == "'":
            end: int = word.find("'", j + 1)
            if end < 0:
                return None
            j = end + 1
            continue
        if char == ")":
            return j + 1
        j += 1
    return None


def outside_substitutions(word: str) -> str:
    """The word with each `$(...)` and backtick command substitution cut out. An expansion inside one supplies arguments to
    the inner command; the substitution itself, double-quoted, still yields one word to gh. An unbalanced substitution
    keeps the rest of the word, so the caller still sees it (fail closed)."""
    out: list[str] = []
    i: int = 0
    while i < len(word):
        if word.startswith("$(", i):
            j: int | None = substitution_end(word, i + 2)
            if j is None:
                return "".join(out) + word[i:]
            i = j
            continue
        if word[i] == "`":
            end: int = word.find("`", i + 1)
            if end < 0:
                return "".join(out) + word[i:]
            i = end + 1
            continue
        out.append(word[i])
        i += 1
    return "".join(out)


def gh_free_words(rest: list[str]) -> tuple[list[str], list[str]]:
    """(positionals, flag names) of a gh command with the value of each long value-taking flag dropped: gh never reads
    `--body-file "$F"`'s value as a flag, so an expansion there cannot hide one (`--title="$T"` keeps only `--title`)."""
    positionals: list[str] = []
    flags: list[str] = []
    i: int = 0
    while i < len(rest):
        word: str = rest[i]
        if word.startswith("-"):
            name: str = word.split("=", 1)[0]
            flags.append(name if name in GH_VALUE_FLAGS else word)
            i += 2 if name in GH_VALUE_FLAGS and "=" not in word else 1
            continue
        positionals.append(word)
        i += 1
    return positionals, flags


def deny_reason(policy: dict[str, Any], command: str) -> str | None:
    """The first `deny` rule the command breaks, as `<id>: <reason>`. A heredoc that may reach an interpreter (python, node,
    xargs ...) on a line naming a policy tool is refused first: the gate cannot read that language."""
    docs: guard.Heredocs = guard.heredoc_view(command)
    if docs.interpreter_fed and names_policy_word(command):
        return ("heredoc-exec: a heredoc on this line can reach an interpreter the gate cannot read, and the line names a "
                "policy tool; write the file with the Write tool, then run it as its own command")
    command = guard.unroll(docs.text)
    lines: list[list[str]] = expand(command)
    if guard.runs_text(command):
        for words in lines:
            words.pasted = True  # type: ignore[attr-defined]
    for words in lines:
        if bare_env(words):
            rule: dict[str, Any] = next(r for r in policy.get("deny", []) if r.get("bare_cmd"))
            return f"{rule['id']}: {rule['reason']}"
    for rule in policy.get("deny", []):
        if rule.get("bare_cmd"):
            continue
        for words in lines:
            if rule_matches(rule, words):
                return f"{rule['id']}: {rule['reason']}"
            if expansion_hides_flags(rule, words):
                return (f"{rule['id']}: an argument comes from a shell expansion (a variable), so the gate cannot rule out "
                        f"{', '.join(rule.get('flags', []))}; write that argument literally")
    return hidden_command_denial(policy, command, lines)


def hidden_command_denial(policy: dict[str, Any], command: str, lines: list[list[str]]) -> str | None:
    """The command word comes from an expansion on a line that names a policy tool: the gate cannot see what runs."""
    if names_policy_word(command) and any(words[0].startswith(("$", "`")) for words in lines):
        return "hidden-command: the command name is a variable on a line that names a policy tool; write the command name out"
    return None


def names_policy_word(command: str) -> bool:
    """True when the text names a policy tool or a hidden word (push, merge, deploy, publish, secret)."""
    return any(re.search(rf"\b{word}\b", command, re.I) for word in (*(POLICY_TOOLS - {"env"}), *HIDDEN_WORDS))


def pr_key(args: list[str]) -> str | None:
    """The PR number a `gh pr merge` names; None for the current-branch form or a branch name (the person approves numbers)."""
    selector: str | None = guard.merge_selector(args)
    match = PR_NUMBER.match(selector or "")
    return (match.group(1) or match.group(0)) if match else None


def default_branches(cwd: Path) -> set[str]:
    return {*guard.PROTECTED_BRANCHES, guard.merge_config(cwd)["default_branch"]}


def push_branches(args: list[str], cwd: Path) -> list[str]:
    """Default-branch destinations of a push: the refspec destinations, or the current branch when none is named."""
    current: str = guard.run([*guard.binary("DTS2_GIT_BIN", "git"), "rev-parse", "--abbrev-ref", "HEAD"], cwd) or ""
    targets: list[str] = [dst for _, dst in guard.push_refspecs(args, current)]
    return [dst for dst in targets if dst in default_branches(cwd) or not dst]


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
        return "--admin skips branch protection and is denied"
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


def approval_reason(policy: dict[str, Any], words: list[str], cwd: Path) -> str | None:
    for rule in policy.get("require_approval", []):
        if not rule_matches(rule, words):
            continue
        view = tool_view(words)
        if view is None:
            continue
        keys: list[str] = approval_keys(rule, words, view, cwd)
        if keys and all(approvals.is_human_approved(rule["kind"], key, cwd) for key in keys):
            continue
        if not keys and rule["key"] == "branch":
            continue
        if rule["key"] == "pr":
            refusal: str | None = standing_merge_refusal(policy, rule, words, cwd)
            if refusal is None:
                continue
            return f"{rule['id']}: {refusal}"
        return f"{rule['id']}: {rule['reason']}"
    return None


def approval_keys(rule: dict[str, Any], words: list[str], view: tuple[str, list[str], list[str]], cwd: Path) -> list[str]:
    """The approval keys this command needs (empty: it needs none, or for a PR merge, names no PR number)."""
    if rule["key"] == "pr":
        unwrapped: list[str] = unwrap_runner(words)
        rest: list[str] = guard.gh_words(unwrapped)[0]
        merge_args: list[str] = rest[rest.index("merge") + 1:] if "merge" in rest else []
        key: str | None = pr_key(merge_args)
        return [key] if key else ["?"]
    return push_branches(guard.git_subcommand(unwrap_runner(words))[1], cwd)


def approval_denial(policy: dict[str, Any], command: str, cwd: Path) -> str | None:
    for words in command_lines(command):
        reason: str | None = approval_reason(policy, words, cwd)
        if reason is not None:
            return reason
    return None


def scanner_denial(policy: dict[str, Any], command: str) -> str | None:
    if not secret_scan_red():
        return None
    for rule in policy.get("scanner_required", []):
        for words in command_lines(command):
            view = tool_view(words)
            if view is None or not rule_matches({**rule, "flags": [], "short_flags": []}, words):
                continue
            if any(flag in rule.get("flags", []) for flag in view[2]) or any(p in rule.get("operands", []) for p in view[1][1:]):
                return f"{rule['id']}: {rule['reason']}"
    return None


# The two files that hold the person's own answers. A session may set its working options in them, but never the approvals or the guard
# switches, and never with text this gate cannot see.
APPROVALS_FILE: Final[str] = "settings.local.json"
SWITCH_FILE: Final[str] = "dts2-harness.local.md"
OWN_FILES: Final[tuple[str, ...]] = (APPROVALS_FILE, SWITCH_FILE)
OWN_FILE_HINT: Final[re.Pattern[str]] = re.compile(r"\.claude|settings|dts2-harness|dts2_approvals", re.I)
APPROVALS_KEY: Final[re.Pattern[str]] = re.compile(r"dts2_approvals", re.I)
SWITCHES: Final[tuple[str, ...]] = ("enabled", "merge_guard", "policy_gate")
SWITCH_VALUE: Final[re.Pattern[str]] = re.compile(r"(?<![\w-])(?:enabled|merge_guard|policy_gate)['\"]?[ \t]*:[ \t]*(?!\.[*+])([^\s#'\"\\/|,]*)", re.I)
SWITCH_WORD: Final[re.Pattern[str]] = re.compile(r"(?<![\w-])(?:enabled|merge_guard|policy_gate)(?![\w-])", re.I)
LOOSE_VALUE: Final[re.Pattern[str]] = re.compile(r"(?<!\w)(?<!: )(?<!:)(?:true|false|no|off)(?!\w)", re.I)  # a value with no key in front
SAFE_EDIT: Final[re.Pattern[str]] = re.compile(r"(?:\d+)?s(?P<mark>[/|#,])\^?(?P<key>\w+):.*(?P=mark)(?P=key):.*(?P=mark)[gI]*|(?:\d+|\$|/[^/]*/)\s*[ai]\\?\s*\w+:.*", re.S)
PLAIN_WRITERS: Final[frozenset[str]] = frozenset({"echo", "printf", "cat", "tee"})
QUIET_HEADS: Final[frozenset[str]] = PLAIN_WRITERS | {"cd", "mkdir", "ls", "true", "test", "[", "touch"}
MOVERS: Final[frozenset[str]] = frozenset({"cd", "pushd", "popd"})
COPIERS: Final[frozenset[str]] = frozenset({"cp", "mv", "install", "rsync", "ln", "scp"})
IN_PLACE: Final[frozenset[str]] = frozenset({"sed", "gsed", "perl", "ruby", "yq", "awk", "gawk"})
EDITORS: Final[frozenset[str]] = frozenset({"ed", "ex", "vi", "vim", "nvim", "sponge", "truncate", "patch"})
OUTPUT_FLAGS: Final[frozenset[str]] = frozenset({"-o", "-O", "--output", "--output-document"})
GLUED_OUTPUT: Final[re.Pattern[str]] = re.compile(r"(?:-[oO]|--output(?:-document)?=)(.+)")
CODE_WRITES: Final[re.Pattern[str]] = re.compile(
    r"write|append|\bdump\(|open\([^)]*,\s*(?:mode\s*=\s*)?['\"][rwaxbt]*[wax+]|\.open\(\s*(?:mode\s*=\s*)?['\"][rwaxbt]*[wax+]|['\"]\s*\+?>"
    r"|copy|move|rename|os\.replace|link|truncate|system|subprocess|\bexec", re.I)
OWN_TEMPLATE: Final[re.Pattern[str]] = re.compile(r"\$(?:CLAUDE_PLUGIN_ROOT|\{CLAUDE_PLUGIN_ROOT\})/templates/" + re.escape(SWITCH_FILE))
ASSIGNED: Final[re.Pattern[str]] = re.compile(r"(?<![\w$-])([A-Za-z_]\w*)=(\"[^\"$`\\]*\"|'[^'$`\\]*'|[^\s;&|()<>$`\"'\\]+)(?=[\s;&|)]|$)")
LOOP_LIST: Final[re.Pattern[str]] = re.compile(r"\bfor\s+([A-Za-z_]\w*)\s+in\s+([^;\n]*)")
WHOLE_VARIABLE: Final[re.Pattern[str]] = re.compile(r"\$(?:\w+|\{[^{}]*\})")
UNQUOTED_HEREDOC: Final[re.Pattern[str]] = re.compile(r"(?<!<)<<-?[ \t]*[^\s'\"\\<]")
OWN_FILE_REASONS: Final[dict[str, str]] = {
    APPROVALS_FILE: ("own-approval: .claude/settings.local.json holds the person's approvals, so a command may not write dts2_approvals there, or text the "
                     "gate cannot see; a person edits this file"),
    SWITCH_FILE: ("own-switch: .claude/dts2-harness.local.md holds the switches of these guards, so a command may not turn enabled, merge_guard or "
                  "policy_gate off there, or copy in text the gate cannot see; a person edits this file")}


def spelled(word: str) -> list[str]:
    """`word`, or its spellings when it holds one simple `{a,b}` list."""
    found = re.search(r"\{([^{}]*,[^{}]*)\}", word)
    return [word] if found is None else [spelling for item in found.group(1).split(",") for spelling in spelled(word[:found.start()] + item + word[found.end():])]


def own_file(word: str) -> str | None:
    """Which of `OWN_FILES` a written path names, by its last part and in any case; a glob or variable that can stand for one counts."""
    for path in spelled(word):
        last: str = path.replace("\\", "").rstrip("/").rpartition("/")[2].lower()
        pattern: re.Pattern[str] = re.compile(re.sub(r"\\\$(?:\\\{.*?\\\}|\w+)|\\[*]|\\\?|\\\[.*?\\\]", ".*", re.escape(last)) + r"\Z")
        for name in OWN_FILES:
            if last and (last == name or (not re.fullmatch(r"\$(?:\w+|\{\w+\})", last) and re.search(r"[*?\[$]", last) and pattern.match(name))):
                return name
    return None


def copied(words: list[str], cwd: Path) -> list[tuple[str, str]]:
    """(own file, source) for each one a `cp`, `mv`, `ln`, `install` or `rsync` writes, a copy into a folder included."""
    plain: list[str] = [spelling for word in words[1:] if not word.startswith("-") for spelling in spelled(word)]
    into: str | None = next((w.split("=", 1)[1] for w in words if w.startswith("--target-directory=")), None)
    for flag in ("-t", "--target-directory"):
        if flag in words[:-1]:
            into = words[words.index(flag) + 1]
            plain = [w for w in plain if w != into]
    into = into or next((w[2:] for w in words if re.match(r"-t.", w)), None)
    if into is None:
        if len(plain) < 2:
            return []
        into = plain.pop()
    name: str | None = own_file(into)
    if name is not None:
        return [(name, source) for source in plain]
    inside: bool = into in (".", "./") or guard.expands(into) or (cwd / into).resolve().name.lower() == ".claude"  # the folder both files live in
    if not (inside or into.endswith("/") or into == ".." or (cwd / into).is_dir()):
        return []
    found: list[tuple[str, str]] = []
    for source in plain:
        name = own_file(source)
        if name is not None and inside:
            found.append((name, source))
        held: Path = cwd / source.removesuffix("*")
        tree: bool = held.name.lower() == ".claude" and held.resolve() != (cwd / ".claude").resolve()  # not a copy of this project's own folder
        if held.is_dir():
            folders: list[Path] = [held / ".claude", *([held] if inside or tree else [])]
            found += [(own, str(folder / own)) for folder in folders for own in OWN_FILES if (folder / own).is_file()]
        elif tree:
            found += [(own, "$") for own in OWN_FILES]  # a folder that is not there yet cannot be looked into
    return found


def in_place(words: list[str]) -> bool:
    return any(re.match(r"-(?:[A-Za-hj-z]*i|-in-?place)", word) for word in words[1:])


def edit_scripts(words: list[str]) -> list[str]:
    """The scripts of a sed or perl call: the `-e` values, or the first plain argument."""
    given: list[str] = [words[i + 1] for i, word in enumerate(words[:-1]) if re.fullmatch(r"-[A-Za-z]*e|--expression", word)]
    given += [word.split("=", 1)[1] for word in words if word.startswith("--expression=")]
    if any(re.match(r"-[A-Za-z]*f|--file", word) for word in words[1:]):
        return [""]  # a script file cannot be seen
    return given or [word for word in words[1:] if word and not word.startswith("-")][:1]


def safe_edit(words: list[str]) -> bool:
    """True when every script only rewrites or adds a line of a key that is no guard switch."""
    scripts: list[str] = [part.strip() for script in edit_scripts(words) for part in re.split(r";\s*(?=s[/|#,])", script)]
    for script in scripts:
        found = SAFE_EDIT.fullmatch(script)
        if found is None or SWITCH_WORD.search(script) or LOOSE_VALUE.search(script) or guard.expands(script):
            return False
        if found.group("key") and any(switch.endswith(found.group("key")) for switch in SWITCHES):
            return False
    return bool(scripts)


def switches_on(source: str, cwd: Path) -> bool:
    """True when a copied settings file leaves the guards on: the plugin's own template, or a file that can be read and says so."""
    if OWN_TEMPLATE.fullmatch(source):
        return True
    try:
        return not guard.expands(source) and not switched_off((cwd / Path(source).expanduser()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False


def switched_off(text: str) -> bool:
    return any(value.lower() != "true" for value in SWITCH_VALUE.findall(text))


def shown(words: list[str], redirects: list[tuple[str, str]], name: str) -> bool:
    """True when the text a command prints can be read on the line: `echo`, `printf` without a format, or `cat` of a heredoc."""
    head: str = Path(words[0]).name if words else ""
    if any(op == "<<<" and (guard.expands(text) or "\\" in text) for op, text in redirects):
        return False
    if head == "cat":
        return not [w for w in words[1:] if not w.startswith("-")] and any(op.startswith("<<") for op, _ in redirects)
    if head not in ("echo", "printf"):
        return False
    for word in words[1:]:
        if name == APPROVALS_FILE and (guard.expands(word) or "\\" in word):
            return False
        if guard.expands(word) and (SWITCH_WORD.search(word) or not re.match(r"\w+: ?[^$`]*[$`]", word)):
            return False
        if re.search(r"\\(?:x|u|U|0|[1-7])", word) or (head == "printf" and "%" in word):
            return False
    return True


def filled_in(command: str) -> str:
    """`command` with the variables it sets to a literal filled in, so `F=path; ... > "$F"` reads as the path. A name set more than once keeps
    its variable, unless one of its values is an own file: then it counts as that file."""
    values: dict[str, list[str]] = {}
    for name, value in ASSIGNED.findall(command):
        values.setdefault(name, []).append(value.strip("'\""))
    for name, words in LOOP_LIST.findall(command):
        values.setdefault(name, []).extend(["", *re.sub(r"['\"]", "", words).split()])
    for name, given in values.items():
        value: str = next((v for v in given if own_file(v)), given[0] if len(given) == 1 else "")
        if value:
            command = re.sub(rf"\$(?:{name}(?!\w)|\{{{name}\}})", lambda _, value=value: value, command)
    return command


def own_file_writes(command: str, bodies: tuple[str, ...], hidden_body: bool) -> list[tuple[str, bool]]:
    """(own file, whether its new text can be seen) for every write to one of `OWN_FILES` on the line."""
    parts: list[tuple[list[str], list[tuple[str, str]]]] = guard.parts_of(command, 0)
    for inner in re.findall(r"[<>]\(([^()]*)\)", command):
        parts += guard.parts_of(inner, 0)
    parts += [([w for w in words[i + 1:] if w not in (";", "\\;", "+")], []) for words, _ in parts for i, word in enumerate(words[:-1])
              if word in ("-exec", "-execdir", "-ok", "-okdir")]
    heads: list[str] = [Path(words[0]).name if words else "" for words, _ in parts]
    cwd: Path = Path.cwd()
    moved: bool = any(head in MOVERS for head in heads)
    printed: bool = any(APPROVALS_KEY.search(text) for text in (*bodies, *(" ".join(w) for (w, _), head in zip(parts, heads) if head in ("echo", "printf"))))
    grouped: bool = re.search(r"\)\s*\d*&?>", guard.QUOTED_SPAN.sub("q", command)) is not None  # `(a; b) > file` holds what both print

    def named(word: str) -> str | None:
        """The own file a written path names. A path held in an unknown variable counts when the line prints the approvals key."""
        return own_file(word) or (APPROVALS_FILE if printed and WHOLE_VARIABLE.fullmatch(word) else None)

    def on(source: str) -> bool:
        """A copied source that leaves the guards on. It is read as it is now, so the line may not change it or the folder first."""
        fixed: bool = OWN_TEMPLATE.fullmatch(source) is not None and "CLAUDE_PLUGIN_ROOT=" not in command
        still: bool = command.count(source) == 1 and (not moved or Path(source).is_absolute())
        return switches_on(source, cwd) and (fixed or still)

    def visible(words: list[str], redirects: list[tuple[str, str]], name: str) -> bool:
        return shown(words, redirects, name) and not (hidden_body and any(op.startswith("<<") for op, _ in redirects))

    found: list[tuple[str, bool]] = []
    for (words, redirects), head in zip(parts, heads):
        plain: list[str] = [w for w in words[1:] if not w.startswith("-")]
        editor: bool = head in ("sed", "gsed")
        for op, target in redirects:
            name: str | None = named(target) if ">" in op else None
            if name is None:
                continue
            seen: bool = visible(words, redirects, name) and not (name == APPROVALS_FILE and ">>" in op)
            if name == SWITCH_FILE and editor:
                seen = safe_edit(words) and len(plain) > 1 and all(map(on, plain[1:]))
            elif name == SWITCH_FILE and head == "cat" and plain:
                seen = all(map(on, plain))
            found.append((name, seen and not grouped))
        writers: list[str] = [name for name in map(named, plain) if name]
        if head == "tee":
            seen = set(heads) <= QUIET_HEADS and all(visible(w, r, SWITCH_FILE) for (w, r), h in zip(parts, heads) if h in ("echo", "printf", "cat"))
            found += [(name, seen and (name == SWITCH_FILE or any(op.startswith("<<") for op, _ in redirects))) for name in writers]
        elif head in COPIERS:
            found += [(name, name == SWITCH_FILE and head != "ln" and on(source)) for name, source in copied(words, cwd)]
            found += [(name, False) for name in map(own_file, plain[:-1] if len(plain) > 1 else plain) if name and head == "ln"]  # a second name
        elif head in EDITORS or (head in IN_PLACE and in_place(words)):
            found += [(name, name == SWITCH_FILE and (editor or head == "perl") and safe_edit(words)) for name in writers]
        elif head == "dd":
            found += [(name, False) for name in (named(w[3:]) for w in words if w.startswith("of=")) if name]
        elif guard.is_interpreter(head) and CODE_WRITES.search(" ".join(plain)):
            found += [(name, False) for name in OWN_FILES if name in " ".join(plain).lower()]
        if head in IN_PLACE:  # a script that names the file writes it itself (`w file`, `print > "file"`)
            scripts: list[str] = [*edit_scripts(words), *(word for word in plain if re.search(r"(?<!\$)\{|>", word))]
            found += [(name, False) for name in OWN_FILES if any(name in script.lower() for script in scripts)]
        if head in TEXT_HEADS:
            continue
        flags: list[str] = [re.sub(r"^-[A-Za-z]+(?=[oO]$)", "-", word) for word in words]  # `-so file` is `-s -o file`
        found += [(name, False) for flag, value in zip(flags, words[1:]) if flag in OUTPUT_FLAGS and (name := named(value))]
        found += [(name, False) for word in words if (glued := GLUED_OUTPUT.fullmatch(word)) and (name := own_file(glued.group(1)))]
    return found


def own_file_denial(command: str) -> str | None:
    """Refuse a write to the approvals or to the guard switches. A person gives those; the plugin's own scripts and the setup steps, which
    copy the template and set other keys, are not affected."""
    if not OWN_FILE_HINT.search(re.sub(r"[\\'\"]", "", command)):
        return None
    docs: guard.Heredocs = guard.heredoc_view(command)
    filled: str = filled_in(command)
    read: tuple[str, ...] = (command, filled, *(re.sub(r"\\+[nrt]", "\n", text) for text in (command, filled)))  # and with written line ends
    texts: tuple[str, ...] = (*read, *(re.sub(r"[\\'\"]", "", text) for text in read))
    hidden_body: bool = UNQUOTED_HEREDOC.search(command) is not None and any(map(guard.expands, docs.bodies))
    writes: list[tuple[str, bool]] = own_file_writes(filled_in(docs.text.replace(">|", "> ")), docs.bodies, hidden_body)
    named: list[str] = [name for name in OWN_FILES if any(name in text.lower() for text in texts)]
    if guard.unparsable(docs.text, 0) and re.search(r">|\b(?:tee|cp|mv|sed|perl)\b", command):
        writes += [(name, name == SWITCH_FILE) for name in named]
    if docs.interpreter_fed and any(CODE_WRITES.search(body) for body in docs.bodies):
        writes += [(name, False) for name in named]
    for name, seen in writes:
        told: bool = any(APPROVALS_KEY.search(text) if name == APPROVALS_FILE else switched_off(text) for text in texts)
        if told or not seen:
            return OWN_FILE_REASONS[name]
    return None


def bash_denial(payload: dict[str, Any], cwd: Path, policy: dict[str, Any]) -> str | None:
    """The reason the global tables refuse this Bash payload, or None (any other tool passes)."""
    tool_input: Any = payload.get("tool_input")
    if payload.get("tool_name") != "Bash" or not isinstance(tool_input, dict):
        return None
    command: str = str(tool_input.get("command", ""))
    return (deny_reason(policy, command) or own_file_denial(command) or moved_push(command, cwd) or approval_denial(policy, command, cwd)
            or scanner_denial(policy, command))


def moved_push(command: str, cwd: Path) -> str | None:
    reason: str | None = guard.moved_push_denial(guard.unroll(guard.heredoc_view(command).text), cwd)
    return f"moved-push: {reason}" if reason else None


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
        return f"agent-rules: {agent}: the roster config cannot be read" if limited else None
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
    lines: list[list[str]] = command_lines(command) if payload.get("tool_name") == "Bash" else []
    if rules.get("read_only") is True and payload.get("tool_name") in WRITE_TOOLS:
        return f"agent-rules: {agent} is read-only and may not use {payload['tool_name']}"
    for task in call_classes(payload, policy, lines, cwd):
        allowed, why = agent_rules.permits(rules, task_class=task)
        if not allowed:
            return f"agent-rules: {agent}: {why}"
    allowed, why = agent_rules.permits(rules, paths=call_paths(payload, lines, cwd))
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
    except Exception as exc:  # noqa: BLE001 - a crash must not let a command naming a policy tool through silently
        named: bool = any(re.search(rf"\b{tool}\b", guard.command_of(payload)) for tool in (*POLICY_TOOLS, *OWN_FILES))
        limited: bool = bool(os.environ.get(agent_rules.AGENT_VAR))  # a rules-limited agent fails closed on every tool
        reason = (f"the policy gate failed ({type(exc).__name__}) on a command naming a policy tool" if named
                  else f"the policy gate failed ({type(exc).__name__}) for a rules-limited agent" if limited else None)
    if reason is not None:
        print(deny_output(reason))
        if args.deny_exit_code:
            print(reason, file=sys.stderr)
        guard.log_denial(cwd, LOG_REL, reason, payload)
    return args.deny_exit_code if reason is not None else 0


if __name__ == "__main__":
    sys.exit(main())
