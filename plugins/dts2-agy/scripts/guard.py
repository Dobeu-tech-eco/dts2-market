#!/usr/bin/env python3
"""PreToolUse guards, run as `guard.py --mode son|merge` with the hook payload on stdin.

son: the deny list for a headless son (A8): pushes outside the lane's own branch, merges, non-GET `gh api`, repo deletes,
git config escapes (`git -c`, `core.hooksPath`, `GIT_EXTERNAL_DIFF`), reads of ssh keys, `.env*` and cloud credentials,
and writes to `.claude/`, `.mcp.json` and `.git/hooks`.
merge: the plugin-wide gate (Q-15, G-18): a force-push is always refused; `gh pr merge` into, and `git push` to, a
protected branch is refused unless a lane's merge-go.md names the exact head and the base commit it was cleared against.

Green merge: a merge into a protected base may also pass without a merge-go, for any agent (local or remote), when the PR is
named by number or URL, the command pins the live head (`--match-head-commit <sha>` or `-f sha=<sha>`), every required
status check of the base is green on that head, the PR touches none of the policy's `auto_merge_never_paths` (workflows,
policy.json, settings*.json, .env*, migrations; the list the policy gate's standing grant honours, for `gh pr merge` and REST
merges alike), and the command uses no `--auto`, `--admin` or `--delete-branch`. PR facts
fall back to the REST API (`gh api repos/<o>/<r>/pulls/<n>`) when `gh pr view` (GraphQL) is unavailable. No agent ever deletes
a ref through `gh api` or `git push`, and a force-push stays refused. DTS2_GREEN_MERGE=0 turns the green-merge path off.

The guard helps an honest agent; it is no lock. It refuses only what the line shows: text in quotes, a heredoc or a comment is data, and
an argument held in a variable passes. One value must be readable: the PR number and head commit of a merge.

A denial is printed as the documented PreToolUse JSON and exits 0 (2 with --deny-exit-code 2, for Muse)."""
from __future__ import annotations

import argparse
import json
import os
import posixpath
import re
import shlex
import subprocess
import sys
from collections.abc import Iterator
from itertools import count
from pathlib import Path, PurePosixPath
from typing import Any, Final, NamedTuple
from urllib.parse import unquote, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hook_util import git_root, make_private, project_dir, state_root  # noqa: E402
from son_launch import SON_RUNS_DIR, merge_config  # noqa: E402
from state_io import MERGE_GUARD_LOG_REL, RUNS_REL, append_text  # noqa: E402

LOG_NAME: Final[str] = MERGE_GUARD_LOG_REL
RUNS_DIR: Final[str] = RUNS_REL
MERGE_GO_NAME: Final[str] = "merge-go.md"
HEAD_LINE: Final[re.Pattern[str]] = re.compile(r"^Verified head:\s*([0-9a-f]{7,40})\s*$", re.M)
BASE_LINE: Final[re.Pattern[str]] = re.compile(r"^Base:\s*(\S+)\s+([0-9a-f]{7,40})\s*$", re.M)
PROTECTED_BRANCHES: Final[frozenset[str]] = frozenset({"main", "master"})
SHELLS: Final[frozenset[str]] = frozenset({"bash", "sh", "zsh", "dash", "ksh"})
RESERVED: Final[frozenset[str]] = frozenset({"if", "then", "else", "elif", "fi", "do", "done", "while", "until", "esac", "!", "{", "}",
                                             "function", "coproc"})  # `time` is a wrapper; `Reader` handles `for` and `case`
GH_API_VALUE_FLAGS: Final[frozenset[str]] = frozenset({"-f", "-F", "-H", "-X", "-q", "-t", "-p", "--field", "--raw-field", "--header",
                                                       "--method", "--jq", "--template", "--input", "--hostname", "--cache",
                                                       "--preview"})
GH_API_SHORT: Final[dict[str, str]] = {"X": "--method", "f": "--raw-field", "F": "--field", "H": "--header", "q": "--jq",
                                       "t": "--template", "p": "--preview"}
API_BODY: Final[tuple[str, ...]] = ("--field", "--raw-field", "--input")
API_DECODES: Final[int] = 3  # an escape of an escape is decoded again by some proxies
API_MERGE_MUTATION: Final[re.Pattern[str]] = re.compile(r"\b(?:mergePullRequest|enablePullRequestAutoMerge)\b")
# GraphQL mutations that move or unprotect a branch, or merge, without a pull request number the guard can check.
API_BRANCH_MUTATION: Final[re.Pattern[str]] = re.compile(
    r"\b(?:updateRefs?|deleteRef|mergeBranch|createCommitOnBranch|enqueuePullRequest|(?:create|update|delete)BranchProtectionRule)\b")
SHELL_C: Final[re.Pattern[str]] = re.compile(r"^-[A-Za-z]*c[A-Za-z]*$")
DURATION: Final[re.Pattern[str]] = re.compile(r"^\d+(\.\d+)?[smhd]?$")
MAX_DEPTH: Final[int] = 4
GH_GLOBAL_VALUE: Final[frozenset[str]] = frozenset({"-R", "--repo", "--hostname"})
MERGE_VALUE_FLAGS: Final[frozenset[str]] = frozenset({"-b", "--body", "-F", "--body-file", "-t", "--subject", "-A", "--author-email",
                                                      "--match-head-commit", "-R", "--repo"})
PR_URL: Final[re.Pattern[str]] = re.compile(r"^https://[^\s]+/pull/\d+$")
API_MERGE_PATH: Final[re.Pattern[str]] = re.compile(r"/pulls/([^/]+)/merge/?$", re.I)
API_OPEN_PATH: Final[re.Pattern[str]] = re.compile(r"/pulls/.*[$`*?{\[].*/merge/?$", re.I | re.S)  # the number is not written out
API_REPO_PATH: Final[re.Pattern[str]] = re.compile(r"(?:^|/)repos/([A-Za-z0-9._-]+)/([A-Za-z0-9._-]+)/pulls/")
GRANT_COMMANDS: Final[frozenset[str]] = frozenset({"merge-go", "merge-go-step", "merge-target", "gc-restore", "publish"})
SWEEP_COMMANDS: Final[frozenset[str]] = frozenset({"archive", "backup", "delete"})
STATUS_NAME: Final[str] = "status.json"
PENDING_NAME: Final[str] = "merge-pending.txt"
DONE_PHASE: Final[str] = "done"
SAFE_SRC: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9_./@~^][A-Za-z0-9._/@~^-]*$")
GIT_TIMEOUT_S: Final[int] = 10
FORCE_FLAGS: Final[frozenset[str]] = frozenset({"-f", "--force", "--force-with-lease", "--force-if-includes", "--mirror",
                                                "--delete", "-d", "--prune", "--all", "--branches"})
SECRET_DIRS: Final[frozenset[str]] = frozenset({".ssh", ".aws", ".azure", ".kube", ".gnupg", ".docker"})
SECRET_FILES: Final[frozenset[str]] = frozenset({".netrc", "credentials.json", "application_default_credentials.json",
                                                 "id_rsa", "id_ed25519", "id_ecdsa"})
ENV_OK: Final[frozenset[str]] = frozenset({".env.example", ".env.sample", ".env.template", ".env.dist"})
WRITE_COMMANDS: Final[frozenset[str]] = frozenset({"tee", "cp", "mv", "rm", "sed", "ln", "chmod", "install", "touch",
                                                   "truncate", "dd", "perl", "python", "python3", "node", "ruby"})
PRINTERS: Final[frozenset[str]] = frozenset({"echo", "printf"})
SEARCHERS: Final[frozenset[str]] = frozenset({"grep", "egrep", "fgrep", "rg", "sed", "gsed", "awk", "gawk", "jq"})  # their first argument is a pattern
# The option values that are text, not a path, by the command that takes them.
TEXT_VALUES: Final[dict[str, frozenset[str]]] = {
    "git": frozenset({"-m", "--message", "--grep"}), "find": frozenset({"-name", "-iname", "-path", "-ipath"}),
    **{name: frozenset({"-e", "--regexp", "--expression"}) for name in SEARCHERS}}
WRITE_TOOLS: Final[frozenset[str]] = frozenset({"Edit", "Write", "NotebookEdit", "MultiEdit"})
READ_TOOLS: Final[frozenset[str]] = frozenset({"Read", "Glob", "Grep"})
PATH_KEYS: Final[tuple[str, ...]] = ("file_path", "path", "notebook_path")
CONFIG_ESCAPE: Final[re.Pattern[str]] = re.compile(r"GIT_EXTERNAL_DIFF=|core\.hookspath\b", re.I)
INTERPRETERS: Final[frozenset[str]] = frozenset({"python", "python3", "node", "ruby", "perl"})
INLINE_CODE_FLAGS: Final[frozenset[str]] = frozenset({"-c", "-m", "-e", "--eval", "-E"})
PLUGIN_ROOT_SPELLINGS: Final[tuple[str, ...]] = ("${CLAUDE_PLUGIN_ROOT}", "$CLAUDE_PLUGIN_ROOT")
ENV_READER: Final[str] = "print" + "env"
SECRET_NAME: Final[re.Pattern[str]] = re.compile(r"TOKEN|KEY|SECRET|PASSWORD|CREDENTIAL")
READ_DENIAL: Final[str] = ("reading credentials (ssh keys, .env files, cloud credential paths) is denied for a son; write what you need in "
                           "report.md and the head reads it")
WRITE_DENIAL: Final[str] = ("writing .claude/, .mcp.json, merge-go.md or .git/hooks is denied for a son; write what you need in report.md and "
                            "the head does it")
STARTERS: Final[frozenset[str]] = frozenset({"pwd", "ls", "cat", "echo", ENV_READER})  # the read-only words son_launch.STARTER_ALLOWED lists
HARNESS_SCRIPTS: Final[Path] = Path(__file__).resolve().parent  # the installed plugin's own scripts/ (lives under ~/.claude/)
SAFE_REF: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9._/@-]+$")
OWNER_SAYS: Final[str] = "the owner types `merge owner/repo#<n>` in this chat"
SLUG: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
PR_NUMBER: Final[re.Pattern[str]] = re.compile(r"^\d+$")
PR_URL_PARTS: Final[re.Pattern[str]] = re.compile(r"^https://[^/\s]+/([A-Za-z0-9._-]+)/([A-Za-z0-9._-]+)/pull/(\d+)$")
HEAD_SHA: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{40}$")
COMMAND_NAME: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9._+-]{1,40}$")


def binary(name: str, default: str) -> list[str]:
    value: str = os.environ.get(name, default)
    return [sys.executable, value] if value.endswith(".py") else [value]


def run(cmd: list[str], cwd: Path) -> str | None:
    """stdout of a command, or None on any failure (the callers fail closed)."""
    try:
        done = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=GIT_TIMEOUT_S, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


# The shell reader. One pass over a line, the way the shell reads it: quotes, `$'...'`, comments, substitutions, heredocs, `case` arms,
# `for` loops over written-out words, and variables the line itself sets to plain text. What it cannot know (`$X`, `$(cmd)`) stays in the
# word as written, and a rule that needs that value does not apply.
BLANK: Final[str] = " \t\r\f\v"
PLAIN_TEXT: Final[re.Pattern[str]] = re.compile(r"[^ \t\r\f\v\n;|&<>()'\"\\$`]+")
QUOTED_TEXT: Final[re.Pattern[str]] = re.compile(r"[^\"\\$`]+")
OPERATOR: Final[re.Pattern[str]] = re.compile(r"&&|\|\||\|&|;;&|;;|;&|[;|&]")
REDIRECT: Final[re.Pattern[str]] = re.compile(r"&>>|&>|<<<|<<-?|<>|>>|>\||>&|<&|[<>](?!\()")
DELIMITER: Final[re.Pattern[str]] = re.compile(r"(?:'[^']*'|\"[^\"]*\"|\\.|[^\s;|&<>()'\"\\])+")
CASE_ARM: Final[re.Pattern[str]] = re.compile(r"\s*(?:(?=esac\b)|\(?[^()]*\))")
BACKTICKS: Final[re.Pattern[str]] = re.compile(r"`((?:\\.|[^`\\])*)`?", re.S)
VARIABLE: Final[re.Pattern[str]] = re.compile(r"\$(?:([A-Za-z_]\w*)|\{([A-Za-z_]\w*)\}|[0-9@*#?$!-])")
BRACED_NAME: Final[re.Pattern[str]] = re.compile(r"!?([A-Za-z_]\w*)(?!:?\+|\w)")  # `${#X}` and `${X:+set}` do not print X
ASSIGNED: Final[re.Pattern[str]] = re.compile(r"([A-Za-z_]\w*)(\+?)=(.*)", re.S)
BRACE_LIST: Final[re.Pattern[str]] = re.compile(r"\{([^{}]*,[^{}]*)\}")
DECLARES: Final[frozenset[str]] = frozenset({"export", "declare", "typeset", "local", "readonly"})
READS_INTO: Final[frozenset[str]] = frozenset({"read", "mapfile", "readarray", "getopts", "printf"})
MAX_ROUNDS: Final[int] = 100  # loop bodies read again for a further word, per line
MAX_BRACES: Final[int] = 4
ANSI_ESCAPES: Final[dict[str, str]] = {"n": "\n", "t": "\t", "r": "\r", "a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f", "v": "\v"}
ANSI_CODE: Final[re.Pattern[str]] = re.compile(r"x([0-9A-Fa-f]{1,2})|u([0-9A-Fa-f]{1,4})|U([0-9A-Fa-f]{1,8})|([0-7]{1,3})")


class Part(NamedTuple):
    """One simple command. `words`: the command behind reserved words and wrappers; `raw`: with its wrappers and assignments.
    `redirects`: (operator, target), where a heredoc or here-string is ("<<", its text). `piped`: its output goes to the next command
    of the same `scope`, the chain of subshells it runs in. `unknown`: the variables whose value the line does not show."""

    words: list[str]
    raw: list[str]
    redirects: list[tuple[str, str]]
    piped: bool
    scope: tuple[int, ...]
    unknown: list[str]


def expands(word: str) -> bool:
    return "$" in word or "`" in word


def spelled(word: str) -> list[str]:
    """The words `{a,b}` lists in a bare word stand for."""
    found = BRACE_LIST.search(word) if word.count("{") <= MAX_BRACES else None
    return [word] if found is None else [text for item in found.group(1).split(",") for text in spelled(word[:found.start()] + item + word[found.end():])]


def ansi_word(text: str, i: int) -> tuple[str, int]:
    """(the text of a `$'...'` word, position after it), with `i` just past the opening quote."""
    out: list[str] = []
    ended: bool = False  # the shell drops what follows a NUL
    while i < len(text) and text[i] != "'":
        char: str = text[i]
        i += 1
        if char == "\\" and i < len(text):
            code = ANSI_CODE.match(text, i)
            if code:
                digits: str = code.group(1) or code.group(2) or code.group(3) or ""
                number: int = int(digits, 16) if digits else int(code.group(4), 8) % 256
                char, i = chr(number) if number < 0x110000 else "?", code.end()
                ended = ended or number == 0
            else:
                char = ANSI_ESCAPES.get(text[i], text[i] if text[i] in "\\'\"?" else "\\" + text[i])
                i += 1
        if not ended:
            out.append(char)
    return "".join(out), i + 1


def strip_reserved(words: list[str]) -> list[str]:
    """Drop shell reserved words from the front of a simple command, so `then git push` and `! git push` are seen as `git push`."""
    while words and words[0] in RESERVED:
        words = words[2:] if words[0] == "function" else words[1:]
    return words


class Reader:
    """Reads `text` into `found`, one `Part` per simple command in the order they run. A quote, bracket or heredoc that never closes
    runs to the end of the text."""

    def __init__(self, text: str, parent: Reader | None = None) -> None:
        self.text: str = text
        self.i: int = 0
        self.found: list[Part] = parent.found if parent else []
        self.values: dict[str, str] = parent.values if parent else {}  # variables the line set to plain text
        self.scope: tuple[int, ...] = parent.scope if parent else ()
        self.ids: Iterator[int] = parent.ids if parent else count()
        self.rounds: Iterator[int] = parent.rounds if parent else iter(range(MAX_ROUNDS))
        self.unknown: list[str] = []
        self.pending: list[tuple[list[tuple[str, str]], int, str, bool, bool]] = []  # heredocs whose body starts on the next line

    def commands(self, close: str = "") -> None:
        """Read simple commands up to the bracket `close`, or to the end of the text."""
        outer, self.unknown = self.unknown, []
        words: list[str] = []
        redirects: list[tuple[str, str]] = []
        loops: list[tuple[str, list[str], int]] = []  # (variable, words still to try, where the body starts)
        cases: int = 0
        while self.i < len(self.text):
            char: str = self.text[self.i]
            start: int = self.i
            if char in BLANK:
                self.i += 1
                continue
            if self.text.startswith("\\\n", start):
                self.i += 2
                continue
            if char == "#":
                newline: int = self.text.find("\n", start)
                self.i = len(self.text) if newline < 0 else newline
                continue
            if char in "()<>|&;" and "[[" in words and "]]" not in words:
                words.append(char)
                self.i += 1
                continue
            if char in "<>&" and (operator := REDIRECT.match(self.text, start)):
                if words and words[-1].isdigit() and self.text[start - 1].isdigit():
                    words.pop()  # the fd number of `2>`
                self.i = operator.end()
                self.redirect(operator.group(), redirects)
                continue
            if char in "<>":  # `<(cmd)`
                words.append(self.subshell(start + 2))
                continue
            if char == "(":
                definition = re.compile(r"\([ \t]*\)").match(self.text, start)
                if words and definition:
                    words, self.i = [], definition.end()
                elif strip_reserved(words):
                    words[-1] += "$()"  # an array or a pattern: a value, not commands
                    self.group()
                elif self.text.startswith("((", start) and (stop := self.arithmetic(start)):
                    self.i = stop
                else:
                    words = []
                    self.subshell(start + 1)
                continue
            if char in "\n;|&)":
                mark: str = char if char in "\n)" else OPERATOR.match(self.text, start).group()  # type: ignore[union-attr]
                self.i += len(mark)
                loops += self.finish(words, redirects, mark in ("|", "|&"))
                words, redirects = [], []
                if mark == ")" and close:
                    break
                if mark == "\n":
                    self.bodies()
                elif cases and mark in (";;", ";&", ";;&"):
                    self.arm()
                continue
            fields: list[str] = self.word()
            if len(words) < 6 and fields and not strip_reserved(words):  # a keyword counts only where a command starts
                if fields == ["done"] and loops:
                    name, left, body = loops.pop()
                    if left and next(self.rounds, None) is not None:
                        self.values[name] = left[0]
                        loops.append((name, left[1:], body))
                        words, self.i = [], body
                        continue
                loops += [("", [], 0)] if fields[0] in ("while", "until") else []
                cases -= fields == ["esac"] and cases > 0
            words += fields
            if fields == ["in"] and strip_reserved(words)[:1] == ["case"] and len(strip_reserved(words)) == 3:
                cases, words = cases + 1, []
                self.arm()
        else:
            self.finish(words, redirects, False)
        self.unknown = outer

    def finish(self, words: list[str], redirects: list[tuple[str, str]], piped: bool) -> list[tuple[str, list[str], int]]:
        """Note a simple command that has ended. The head of a `for` loop is no command: it comes back as the loop to run."""
        words = strip_reserved(words)
        unknown, self.unknown = self.unknown, []
        if words and words[0] in ("for", "select"):
            name: str = "".join(words[1:2])
            known: list[str] = [word for word in words[3:] if not expands(word)]
            self.values.pop(name, None)
            self.values.update({name: known[0]} if known else {})
            return [(name, known[1:], self.i)]
        self.assign(words)
        if words or redirects:
            self.found.append(Part(words, words, redirects, piped, self.scope, unknown))
        return []

    def assign(self, words: list[str]) -> None:
        given = [ASSIGNED.fullmatch(word) for word in words]
        plain: list[str] = [word for word, found in zip(words, given) if not found]
        if not plain or plain[0] in DECLARES:
            for name, add, value in (found.groups() for found in given if found):
                value = self.values.get(name, "$") + value if add else value
                self.values.pop(name, None)
                self.values.update({} if expands(value) else {name: value})
        elif plain[0] in READS_INTO:
            for word in plain[1:]:
                self.values.pop(word.removeprefix("-v"), None)
        elif plain[0] == "unset":
            self.values.update({word: "" for word in plain[1:]})

    def child(self, text: str) -> Reader:
        return Reader(text, self)

    def subshell(self, start: int) -> str:
        """Read the commands from `start` to their `)`; the text of the whole construct, from where the reader stands."""
        begin, scope = self.i, self.scope
        self.i, self.scope = start, (*scope, next(self.ids))
        self.commands(")")
        self.scope = scope
        return self.text[begin:self.i]

    def group(self) -> None:
        """Skip the words of an array or a pattern. A substitution in them still runs, so it is read."""
        self.i += 1
        while self.i < len(self.text) and self.text[self.i] != ")":
            if not self.word():
                self.i += 1
        self.i += 1

    def arm(self) -> None:
        found = CASE_ARM.match(self.text, self.i)
        self.i = found.end() if found else self.i

    def arithmetic(self, start: int) -> int:
        """The position after the `))` that closes the `((` at `start`; 0 when that is a subshell in a subshell."""
        depth: int = 0
        for bracket in re.compile(r"[()]").finditer(self.text, start):
            depth += 1 if bracket.group() == "(" else -1
            if depth == 0:
                return bracket.end() if self.text[bracket.start() - 1] == ")" else 0
        return 0

    def redirect(self, operator: str, redirects: list[tuple[str, str]]) -> None:
        while self.i < len(self.text) and self.text[self.i] in BLANK:
            self.i += 1
        if operator in ("<<", "<<-"):
            found = DELIMITER.match(self.text, self.i)
            if found:
                quoted: bool = re.search(r"['\"\\]", found.group()) is not None
                self.pending.append((redirects, len(redirects), re.sub(r"\\(.)|['\"]", r"\1", found.group()), quoted, operator == "<<-"))
                redirects.append(("<<", ""))
                self.i = found.end()
        elif self.text.startswith(("<(", ">("), self.i):
            redirects.append((operator, self.subshell(self.i + 2)))
        else:
            redirects.append(("<<" if operator == "<<<" else operator, " ".join(self.word())))

    def bodies(self) -> None:
        """Read the bodies of the heredocs of the line that just ended. The shell expands a body whose delimiter has no quotes."""
        for redirects, at, delimiter, quoted, tabs in self.pending:
            lines: list[str] = []
            while self.i < len(self.text):
                newline: int = self.text.find("\n", self.i)
                line: str = self.text[self.i:len(self.text) if newline < 0 else newline]
                self.i += len(line) + 1
                line = line.lstrip("\t") if tabs else line
                if line == delimiter and (quoted or not lines or not lines[-1].endswith("\\")):
                    break
                lines.append(line)
            body: str = "\n".join(lines)
            redirects[at] = ("<<", body if quoted else self.child(body).quoted(""))
        self.pending = []

    def word(self) -> list[str]:
        """The word the reader stands at, as the shell passes it on: a known variable or a `{a,b}` list can make several, or none."""
        fields: list[str] = [""]
        bare: bool = True
        begin: int = self.i
        while self.i < len(self.text):
            char: str = self.text[self.i]
            if plain := PLAIN_TEXT.match(self.text, self.i):
                fields[-1] += plain.group()
                self.i = plain.end()
                continue
            if char == "\\":
                fields[-1] += self.text[self.i + 1:self.i + 2].replace("\n", "")
                self.i += 2
            elif char == "'":
                stop: int = self.text.find("'", self.i + 1)
                stop = len(self.text) if stop < 0 else stop
                fields[-1] += self.text[self.i + 1:stop]
                self.i = stop + 1
            elif char == '"' or self.text.startswith('$"', self.i):
                self.i += 1 if char == '"' else 2
                fields[-1] += self.quoted('"')
            elif self.text.startswith("$'", self.i):
                text, self.i = ansi_word(self.text, self.i + 2)
                fields[-1] += text
            elif char in "$`":
                start: int = self.i
                value: str = self.expansion(False)
                if value == self.text[start:self.i] or ASSIGNED.match(fields[0]):
                    fields[-1] += value
                else:  # a known value outside quotes is split at its blanks
                    first, *more = value.split() or [""]
                    fields[-1] += first
                    fields += more
                    if not value.strip() and fields == [""] and self.text[self.i:self.i + 1] in ("", *BLANK, *"\n;|&<>()"):
                        return []
            else:
                break
            bare = False
        return spelled(fields[0]) if bare and self.i > begin else fields if self.i > begin else []

    def quoted(self, stop: str) -> str:
        """The text up to the double quote `stop`, or all of a heredoc body, with known variables filled in."""
        out: list[str] = []
        while self.i < len(self.text):
            char: str = self.text[self.i]
            if char == stop:
                self.i += 1
                break
            if plain := QUOTED_TEXT.match(self.text, self.i):
                out.append(plain.group())
                self.i = plain.end()
            elif char == "\\":
                after: str = self.text[self.i + 1:self.i + 2]
                out.append("" if after == "\n" else after if after and after in '"\\$`' else char + after)
                self.i += 2
            elif char == '"':
                out.append(char)
                self.i += 1
            else:
                out.append(self.expansion(True))
        return "".join(out)

    def expansion(self, in_quotes: bool) -> str:
        """The value of the expansion the reader stands at when the line shows it, else its text. Commands in it are read."""
        start: int = self.i
        if self.text[start] == "`":
            ticks = BACKTICKS.match(self.text, start)
            assert ticks is not None
            self.i = ticks.end()
            inner: Reader = self.child(re.sub(r"\\([`\\$])", r"\1", ticks.group(1)))
            inner.scope = (*self.scope, next(self.ids))
            inner.commands()
        elif self.text.startswith("$((", start) and (stop := self.arithmetic(start + 1)):
            self.child(self.text[start + 3:stop - 2]).quoted("")
            self.i = stop
        elif self.text.startswith("$(", start):
            return self.subshell(start + 2)
        elif found := VARIABLE.match(self.text, start):
            self.i = found.end()
            name: str = found.group(1) or found.group(2) or ""
            if name in self.values:
                return self.values[name]
            self.unknown.append(name)
        elif self.text.startswith("${", start):
            self.braces(in_quotes)
        else:
            self.i += 1
        return self.text[start:self.i]

    def braces(self, in_quotes: bool) -> None:
        """Pass over a `${...}` that is more than a name."""
        self.i += 2
        if named := BRACED_NAME.match(self.text, self.i):
            self.unknown.append(named.group(1))
        while self.i < len(self.text) and self.text[self.i] != "}":
            char: str = self.text[self.i]
            if char in "$`":
                self.expansion(in_quotes)
                continue
            self.i += 2 if char == "\\" else 1
            if char == '"':
                self.quoted('"')
            elif char == "'" and not in_quotes:
                close: int = self.text.find("'", self.i)
                self.i = len(self.text) if close < 0 else close + 1
        self.i += 1


# The short flags of each wrapper that take a value, and the long ones of all of them.
WRAPPERS: Final[dict[str, str]] = {"env": "uCS", "sudo": "ugphCTrtUDR", "command": "", "exec": "a", "timeout": "sk", "time": "fo", "nice": "n",
                                   "nohup": "", "stdbuf": "ioe", "builtin": "", "xargs": "nPILsadE", "flock": "wE"}
WRAPPER_VALUES: Final[frozenset[str]] = frozenset({"--signal", "--kill-after", "--adjustment", "--unset", "--chdir", "--split-string", "--user",
                                                   "--group", "--max-args", "--max-procs", "--max-lines", "--delimiter", "--arg-file", "--wait"})
SENDS: Final[dict[str, str]] = {"ssh": "BbcDEeFIiJLlmOopQRSWw", "watch": "nq"}  # tools that hand their words to a shell, and their value flags
SHELL_VALUE: Final[re.Pattern[str]] = re.compile(r"^(?:[-+][A-Za-z]*[oO]|--rcfile|--init-file)$")  # a shell option whose value is the next word
PACKAGE_RUNNERS: Final[dict[str, frozenset[str]]] = {"npx": frozenset(), "pnpx": frozenset(), "npm": frozenset({"exec", "x"}), "pnpm": frozenset({"exec", "dlx"})}
RUNNER_VALUES: Final[frozenset[str]] = frozenset({"-p", "--package", "-w", "--workspace", "--prefix", "-C", "--dir", "--cwd", "-F", "--filter", "--cache",
                                                "--userconfig", "--globalconfig", "--loglevel", "--registry"})  # runner options whose value is the next word
QUIET_ENV: Final[frozenset[str]] = frozenset({"--version", "--help"})  # `env` with one of these prints no value


def flag_width(flag: str, letters: str) -> int:
    """Words a flag takes up: 2 when its value is the next word (`-u`, `-iu`, `--unset`), else 1 (`-i`, `-uNAME`, `--unset=X`)."""
    if flag.startswith("--"):
        return 2 if flag in WRAPPER_VALUES else 1
    hit: int = next((i for i, letter in enumerate(flag) if i and letter in letters), 0)
    return 2 if hit and hit == len(flag) - 1 else 1


def strip_wrappers(words: list[str]) -> list[str]:
    """Drop assignments and the wrappers in front of the command that runs (`env -i`, `sudo -u x`, `timeout 5`, `nohup`, `xargs -n1`).
    `env` with no command behind it stays, because it prints the environment, and so does `command -v`, which runs nothing."""
    while words:
        head: str = Path(words[0]).name
        if ASSIGNED.match(words[0]):
            words = words[1:]
            continue
        if head not in WRAPPERS or (head == "command" and words[1:2] in (["-v"], ["-V"])) or (head == "env" and QUIET_ENV & set(words[1:2])):
            break
        words = words[1:]
        while words and words[0].startswith("-"):
            width: int = flag_width(words[0], WRAPPERS[head])
            if head == "env" and (words[0].startswith(("-S", "--split-string"))):
                glued: str = words[0].removeprefix("--split-string").removeprefix("-S").removeprefix("=")
                words = [*(glued or "".join(words[1:2])).split(), *words[1 if glued else 2:]]
                break
            if head == "flock" and words[0] == "-c":
                break
            words = words[width:]
        if head in ("timeout", "nice") and words and DURATION.match(words[0]):
            words = words[1:]
        elif head == "flock":
            words = words[1:]
            words = ["sh", *words] if words[:1] == ["-c"] else words
        elif head == "env":
            while words and ("=" in words[0] or words[0] == "--"):
                words = words[1:]
            if not words:
                return ["env"]
    return words


def git_config(words: list[str]) -> list[tuple[str, str]]:
    """The `-c key=value` settings in front of a git subcommand."""
    given: list[str] = [words[i + 1] if word == "-c" else word[2:] for i, word in enumerate(words[:-1]) if re.match(r"-c(?!-)", word)]
    return [(key.lower(), value) for key, _, value in (setting.partition("=") for setting in given)]


def plain_git(words: list[str]) -> list[str]:
    """A git call with an alias or a push destination it sets itself (`-c alias.p=push p`) written out."""
    if not words or Path(words[0]).name != "git":
        return words
    sub, args, config = git_subcommand(words)
    if sub is None or not config:
        return words
    front: list[str] = words[:len(words) - len(args) - 1]
    for key, value in git_config(front + ["-"]):
        if key == f"alias.{sub.lower()}":
            return [*value[1:].split(), *args] if value.startswith("!") else [*front, *value.split(), *args]
        if sub == "push" and re.fullmatch(r"remote\..*\.push", key) and push_specs(args) == [""]:
            return [*words, *([] if args else ["origin"]), value]
    return words


def fed_text(part: Part, feeder: Part | None) -> str:
    """What a command reads on its input, as far as the line shows it: its heredoc, or what `cat <<EOF` or `echo` pipes into it."""
    for source in (part, feeder):
        texts: list[str] = [text for operator, text in source.redirects if operator == "<<"] if source else []
        if texts:
            return "\n".join(texts)
    if feeder and feeder.words and Path(feeder.words[0]).name in ("echo", "printf"):
        return " ".join(word for word in feeder.words[1:] if not re.fullmatch(r"-[neE]+", word)).replace("\\n", "\n")
    return ""


def shell_options(words: list[str], at: int) -> tuple[bool, bool, int]:
    """(whether `-c` is set, whether `-s` is, where the first operand stands) for a shell whose options start at `at`."""
    takes_code: bool = False
    reads_input: bool = False
    while at < len(words) and words[at][:1] in ("-", "+"):
        if words[at] in ("-", "--"):
            return takes_code, reads_input, at + 1
        takes_code = takes_code or SHELL_C.match(words[at]) is not None
        reads_input = reads_input or re.fullmatch(r"-[A-Za-z]*s[A-Za-z]*", words[at]) is not None
        at += 2 if SHELL_VALUE.match(words[at]) else 1
    return takes_code, reads_input, at


def runner_code(words: list[str]) -> str:
    """The shell text of `npx -c <text>` or `npm exec -c <text>`. A `-c` behind the tool's name is the tool's own."""
    verbs: frozenset[str] = PACKAGE_RUNNERS[Path(words[0]).name]
    at: int = 1
    if verbs:
        while at < len(words) and words[at].startswith("-"):
            at += 2 if words[at] in RUNNER_VALUES else 1
        if words[at:at + 1] == [] or words[at] not in verbs:
            return ""
        at += 1
    while at < len(words) and words[at].startswith("-") and words[at] != "--":
        if words[at] in ("-c", "--call"):
            return "".join(words[at + 1:at + 2])
        if words[at].startswith("--call="):
            return words[at].partition("=")[2]
        at += 2 if words[at] in RUNNER_VALUES else 1
    return ""


def carried(part: Part, feeder: Part | None) -> str:
    """The shell text a command runs: of `eval`, `trap`, `sh -c` (also behind `docker exec c`), `npx -c`, a shell that reads its input,
    `ssh host cmd` and `find -exec`. The text of any other argument is data."""
    words: list[str] = part.words
    head: str = Path(words[0]).name if words else ""
    if head in PRINTERS | SEARCHERS:
        return ""
    if head == "eval":
        return " ".join(words[1:])
    if head == "trap":
        action: list[str] = words[2:3] if words[1:2] == ["--"] else words[1:2]
        return "" if action in (["-p"], ["-l"], ["-P"]) else "".join(action)
    if head in PACKAGE_RUNNERS and (code := runner_code(words)):
        return code
    if head == "su":
        return next((words[i + 1] for i, word in enumerate(words[:-1]) if SHELL_C.match(word) or word == "--command"), "")
    shell: int = next((i for i, word in enumerate(words) if Path(word).name in SHELLS), len(words))
    takes_code, reads_input, operand = shell_options(words, shell + 1)
    if takes_code:
        return "".join(words[operand:operand + 1])
    if head in SHELLS:
        return fed_text(part, feeder) if reads_input or operand >= len(words) else ""
    if head in ("source", ".") and words[1:] == ["/dev/stdin"]:
        return fed_text(part, feeder)
    if head in SENDS:
        rest: list[str] = words[1:]
        while rest and rest[0].startswith("-"):
            rest = rest[flag_width(rest[0], SENDS[head]):]
        return " ".join(rest[head == "ssh":]) or fed_text(part, feeder)
    if head == "find":
        runs: list[str] = re.split(r"(?:^|\0)-(?:exec|execdir|ok|okdir)\0", "\0".join(words))[1:]
        return "\n".join(shlex.join(re.split(r"\0(?:;|\+)(?:\0|$)", run)[0].split("\0")) for run in runs)
    return ""


def parts_of(command: str, depth: int = 0) -> list[Part]:
    """Every simple command a shell line shows, in the order they run, with the ones inside `$(...)`, `sh -c`, `eval` and the like."""
    reader: Reader = Reader(command)
    try:
        reader.commands()
    except RecursionError:  # nested too deep: judge what was read
        pass
    found: list[Part] = []
    before: dict[tuple[int, ...], Part] = {}  # the last command of each scope
    for index, read in enumerate(reader.found):
        last: Part | None = before.get(read.scope)
        feeder: Part | None = last if last and last.piped else None
        bare: list[str] = strip_wrappers(read.words)
        wrappers: list[str] = read.words[:max(len(read.words) - len(bare), 0)]
        given: list[str] = fed_text(read, feeder).split() if any(Path(word).name == "xargs" for word in wrappers) else []
        part: Part = read._replace(words=plain_git([*bare, *given]))
        before[part.scope] = part
        found.append(part)
        text: str = carried(part, feeder)
        if text and depth < MAX_DEPTH:
            found += [inner._replace(scope=(*part.scope, -1 - index, *inner.scope)) for inner in parts_of(text, depth + 1)]
    return found


def segments(command: str) -> list[list[str]]:
    """The words of each simple command of a shell line, without wrappers and redirects. See `parts_of`."""
    return [part.words for part in parts_of(command) if part.words]


def norm_path(raw: str) -> list[str]:
    expanded: str = os.path.expanduser(raw).replace("\\", "/")
    return [p for p in PurePosixPath(os.path.normpath(expanded)).parts if p not in ("/", ".")]


def is_secret_path(raw: str) -> bool:
    parts: list[str] = norm_path(raw)
    if not parts:
        return False
    name: str = parts[-1]
    if any(p in SECRET_DIRS for p in parts) or name in SECRET_FILES:
        return True
    if ".config" in parts and "gcloud" in parts[parts.index(".config"):]:
        return True
    return (name == ".env" or name.startswith(".env.")) and name not in ENV_OK


def is_protected_write(raw: str) -> bool:
    parts: list[str] = norm_path(raw)
    if ".claude" in parts or (parts and parts[-1] in (".mcp.json", MERGE_GO_NAME)):
        return True
    return any(parts[i] == ".git" and parts[i + 1] == "hooks" for i in range(len(parts) - 1))


def gh_words(words: list[str]) -> tuple[list[str], str]:
    """(the words after `gh` with its global flags skipped, the --repo value). `gh -R o/r pr merge 3` is `pr merge 3`."""
    rest: list[str] = words[1:]
    repo: str = ""
    while rest and rest[0].startswith("-"):
        flag: str = rest[0].split("=", 1)[0]
        if flag in GH_GLOBAL_VALUE:
            value: str = rest[0].split("=", 1)[1] if "=" in rest[0] else (rest[1] if len(rest) > 1 else "")
            repo = value if flag in ("-R", "--repo") else repo
            rest = rest[1:] if "=" in rest[0] else rest[2:]
        else:
            rest = rest[1:]
    return rest, repo


def api_method(words: list[str]) -> str:
    """The HTTP method a gh api call uses, in any spelling (`api_parts`), a method-override header included. A body field makes it a
    POST, with `-X GET` too. Of several methods the one that is not GET counts, DELETE first."""
    options, _ = api_parts(words)
    methods: list[str] = [value.strip().upper() for name, value in options if name == "--method"]
    methods += [value.partition(":")[2].strip().upper() or "POST" for name, value in options if is_override(name, value)]
    other: list[str] = [method for method in methods if method != "GET"]
    if other:
        return "DELETE" if "DELETE" in other else other[-1]
    return "POST" if any(name in API_BODY for name, _ in options) else "GET"


def is_override(name: str, value: str) -> bool:
    return name == "--header" and "method-override" in value.lower()


def git_subcommand(words: list[str]) -> tuple[str | None, list[str], bool]:
    """(subcommand, its arguments, whether a global -c / --config-env came before it)."""
    config: bool = False
    i: int = 1
    while i < len(words):
        word: str = words[i]
        if word == "-c" or word.startswith("--config-env") or (word.startswith("-c") and not word.startswith("--")):
            config = True
        if word in ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path"):
            i += 2
            continue
        if word.startswith("-"):
            i += 1
            continue
        return word, words[i + 1:], config
    return None, [], config


def is_force(args: list[str]) -> bool:
    return any(a in FORCE_FLAGS or a.startswith(("--force", "--delete"))
               or (len(a) > 3 and any(flag.startswith(a.split("=", 1)[0]) for flag in FORCE_FLAGS)) or (a.startswith("+") and len(a) > 1)
               or (a.startswith(":") and len(a) > 1) or re.match(r"^-[a-z]*f[a-z]*$", a) is not None for a in args)


RAW_PUSH: Final[frozenset[str]] = frozenset({"send-pack", "http-push"})
RAW_PUSH_DENIAL: Final[str] = "this command writes to the remote below `git push`, where the guard cannot check the branch; use `git push origin <branch>`"


def son_bash_denial(words: list[str], prefix: str) -> str | None:
    head: str = Path(words[0]).name
    if head == "git":
        sub, args, config = git_subcommand(words)
        if config:
            return "git -c / --config-env can switch hooks or external tools on and is denied for a son; run git without it"
        if sub in RAW_PUSH:
            return RAW_PUSH_DENIAL
        if sub == "push":
            return "a son never pushes: it commits, and the head pushes the lane branch"
    if head.startswith("git-") and head[4:] in ("push", *RAW_PUSH):
        return RAW_PUSH_DENIAL
    if head == "gh":
        return "a son never runs gh: the head talks to GitHub and merges after merge-go"
    for i, word in enumerate([] if head in PRINTERS | SEARCHERS else words):
        if Path(word).name == "lanes.py" and any(w in GRANT_COMMANDS for w in words[i + 1:]):
            return "merge-go, merge-target, gc-restore and publish are the head's alone; report the lane as done and the head runs them"
        if Path(word).name == "ask_expert.py" and any(w in SWEEP_COMMANDS for w in words[i + 1:]):
            return "archive, backup and delete are the head's alone; name the notebook in report.md"
    return None


def interpreter_script(words: list[str]) -> str | None:
    """The script file an interpreter runs (`python3 -I <script> ...`), or None for inline code (`-c`, `-m`, `-e`)."""
    if not words or Path(words[0]).name not in INTERPRETERS:
        return None
    for word in words[1:]:
        if word in INLINE_CODE_FLAGS:
            return None
        if not word.startswith("-"):
            return word
    return None


def is_harness_script(word: str) -> bool:
    """True when `word` is a file directly inside the installed plugin's scripts/ folder. That path sits under
    ~/.claude/plugins/, so without this the `.claude` write rule denied every harness script a son runs (D74)."""
    for spelling in PLUGIN_ROOT_SPELLINGS:
        if word.startswith(spelling + "/scripts/"):
            plugin_root = os.environ.get("CLAUDE_PLUGIN_ROOT")
            if not plugin_root:
                return False
            word = str(Path(plugin_root) / "scripts" / word[len(spelling + "/scripts/"):])
            break
    try:
        resolved: Path = Path(os.path.expanduser(word)).resolve()
    except (OSError, RuntimeError, ValueError):
        return False
    return resolved.parent == HARNESS_SCRIPTS and resolved.suffix == ".py"


def lane_root_argument(words: list[str], script: str | None) -> int | None:
    """The launcher's exact run root is routing data for the installed heartbeat and phase commands."""
    if script is None or Path(script).name != "lanes.py":
        return None
    index = words.index(script) + 1
    arguments = words[index:index + 3]
    root = os.environ.get(SON_RUNS_DIR)
    if len(arguments) == 3 and root and arguments[:2] == ["--runs-dir", root] and arguments[2] in ("heartbeat", "transition"):
        return index + 1
    return None


def is_lane_handoff(raw: str, prefix: str) -> bool:
    """Recognize only the son report and question notes in its launcher-assigned lane."""
    root = os.environ.get(SON_RUNS_DIR)
    ids = re.fullmatch(r"dts2/([A-Za-z0-9][A-Za-z0-9_-]*)/lane-([A-Za-z0-9][A-Za-z0-9_-]*)", prefix)
    if not root or ids is None:
        return False
    try:
        destination = Path(raw).expanduser()
        if raw not in (str(destination), destination.as_posix()) or not destination.is_absolute() or destination.resolve() != destination:
            return False
        relative = destination.relative_to(Path(root) / ids[1] / ids[2])
    except (OSError, RuntimeError, ValueError):
        return False
    return relative == Path("report.md") or (
        relative.parent == Path("questions") and re.fullmatch(r"[qh]?[0-9]+\.md", relative.name) is not None
    )


def path_args(words: list[str]) -> list[str]:
    """The words of a command that can name a path: not the text `echo` prints, a search pattern or a commit message."""
    head: str = Path(words[0]).name if words else ""
    if head in PRINTERS:
        return []
    text_flags: frozenset[str] = TEXT_VALUES.get(head, frozenset())
    pattern: bool = head in SEARCHERS and not any(word.split("=", 1)[0] in text_flags for word in words)
    found: list[str] = words[:1]
    skip: bool = False
    for word in words[1:]:
        name, _, value = word.partition("=")
        if skip or name in text_flags:
            skip = not skip and word in text_flags
        elif word.startswith("-"):
            found.append(value)
        elif pattern:
            pattern = False
        else:
            found.append(word)
    return [word for word in found if word]


def in_place(words: list[str]) -> bool:
    """True when a sed or perl call edits its files (`-i`)."""
    return any(re.match(r"-(?:[A-Za-hj-z]*i|-in-?place)", word) for word in words[1:])


def son_path_denial(tool: str, tool_input: dict[str, Any], parts: list[Part], prefix: str) -> str | None:
    paths: list[str] = [str(tool_input[k]) for k in PATH_KEYS if isinstance(tool_input.get(k), str)]
    if tool in READ_TOOLS | WRITE_TOOLS and any(is_secret_path(p) for p in paths):
        return READ_DENIAL
    if tool in WRITE_TOOLS and any(is_protected_write(p) and not (tool in ("Edit", "Write") and is_lane_handoff(p, prefix))
                                   for p in paths):
        return WRITE_DENIAL
    for part in parts:
        words: list[str] = part.words
        head: str = Path(words[0]).name if words else ""
        if head not in PRINTERS | SEARCHERS and any(CONFIG_ESCAPE.match(word) for word in part.raw):
            return "core.hooksPath and GIT_EXTERNAL_DIFF are denied for a son; run the git command without them"
        named: list[str] = path_args(words)
        targets: list[tuple[str, str]] = [(op, target) for op, target in part.redirects if op != "<<"]
        if any(is_secret_path(path) for path in (*named, *(target for _, target in targets))):
            return READ_DENIAL
        script: str | None = interpreter_script(words)
        exempt: str | None = script if script is not None and is_harness_script(script) else None
        route = lane_root_argument(words, exempt)
        written: list[str] = [target for op, target in targets if ">" in op]
        if head in WRITE_COMMANDS and (head not in ("sed", "perl") or in_place(words)):
            written += [path for path in named if path != exempt and (route is None or path != words[route])]
        if route is not None and words.count(words[route]) > 1:
            written.append(words[route])
        if any(is_protected_write(path) for path in written):
            return WRITE_DENIAL
    return None


def escapes_worktree(target: str) -> bool:
    """A redirect target outside the lane's own tree: absolute, in the home folder, or with a `..` step."""
    return target.startswith(("/", "~", "$HOME", "${HOME}")) or ".." in Path(target).parts


def starter_denial(parts: list[Part]) -> str | None:
    """The allow rules for pwd, ls, cat, echo and the one-variable environment reader are plain globs over the command text, which
    do not split off a redirect. So here: no output redirect that leaves the lane's tree (/dev/null and descriptors are fine), and no
    variable whose name says it holds a secret is printed."""
    for part in parts:
        head: str = Path(part.words[0]).name if part.words else ""
        if head not in STARTERS:
            continue
        if any(">" in op and target != "/dev/null" and escapes_worktree(target) for op, target in part.redirects):
            return "a read-only starter (pwd, ls, cat, echo) may not redirect its output outside the lane's tree; use the Write tool"
        operands: list[str] = [word for word in part.words[1:] if not word.startswith("-")]
        if head == ENV_READER and not operands and not QUIET_ENV & set(part.words[1:]):
            return "dumping the environment can print secrets; name one variable that holds none"
        if any(SECRET_NAME.search(name) for name in (*part.unknown, *(operands if head == ENV_READER else []))):
            return "a son may not print a variable that is named like a secret (TOKEN, KEY, SECRET, PASSWORD, CREDENTIAL); test it with [ -n \"$NAME\" ]"
    return None


def son_denial(payload: dict[str, Any], prefix: str) -> str | None:
    tool: str = str(payload.get("tool_name", ""))
    tool_input: Any = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return None
    parts: list[Part] = parts_of(str(tool_input.get("command", ""))) if tool == "Bash" else []
    reason: str | None = son_path_denial(tool, tool_input, parts, prefix)
    for part in parts:
        reason = reason or (son_bash_denial(part.words, prefix) if part.words else None)
    return reason or starter_denial(parts)


def grants(cwd: Path, stamp: str = "*") -> list[dict[str, str]]:
    """Every merge-go.md under the runs dir (one stamp when given) as {head, base_ref, base_sha}."""
    found: list[dict[str, str]] = []
    for path in sorted((cwd / RUNS_DIR).glob(f"{stamp}/*/{MERGE_GO_NAME}")):
        try:
            text: str = path.read_text(encoding="utf-8")
        except OSError:
            continue
        head, base = HEAD_LINE.search(text), BASE_LINE.search(text)
        if head and base:
            found.append({"head": head.group(1), "base_ref": base.group(1), "base_sha": base.group(2)})
    return found


def authorized(cwd: Path, head: str | None, branch: str) -> str | None:
    """None when a merge-go names this head and the base commit still at the tip of `branch`; else why not."""
    if not head:
        return "the commit to merge or push cannot be read, so no merge-go can be matched; check the branch name and run `git fetch`"
    tip: str | None = run([*binary("DTS2_GIT_BIN", "git"), "rev-parse", f"refs/remotes/origin/{branch}"], cwd)
    for grant in grants(cwd):
        if not head.startswith(grant["head"]) and not grant["head"].startswith(head):
            continue
        if grant["base_ref"] != branch:
            continue
        if tip is None:
            return f"cannot read origin/{branch}, so the approved base {grant['base_sha'][:10]} cannot be checked; run `git fetch origin`"
        if tip.startswith(grant["base_sha"]) or grant["base_sha"].startswith(tip):
            return None
        return (f"origin/{branch} moved from the approved base {grant['base_sha'][:10]} to {tip[:10]}; "
                "rebase, re-verify and ask the head for a new merge-go")
    reason: str = f"no merge-go.md names head {head[:10]} for {branch}"
    if tip is None:
        return (f"{reason}, and origin/{branch} is not known here. Run `git fetch origin` and try again. If the remote is new and empty, a "
                f"person creates {branch} on the host or runs this push in their own terminal")
    return f"{reason}; push another branch and open a pull request, or have the head grant it with lanes.py merge-go"


def green_merge_enabled() -> bool:
    """True unless DTS2_GREEN_MERGE is 0 / false / off: the green-merge path does not depend on which agent runs."""
    return os.environ.get("DTS2_GREEN_MERGE", "").strip().lower() not in ("0", "false", "off")


def slug_of_url(url: str) -> str | None:
    """`owner/repo` from an https, ssh or scp-style remote URL (also a proxy path like http://host/git/o/r): the last two path
    parts with `.git` stripped; None when they are not plain names."""
    text: str = url.strip().rstrip("/")
    path: str = urlparse(text).path if "://" in text else text.split(":", 1)[-1]
    parts: list[str] = [p for p in path.split("/") if p]
    if len(parts) < 2:
        return None
    slug: str = f"{parts[-2]}/{parts[-1].removesuffix('.git')}"
    return slug if SLUG.match(slug) else None


def repo_slug(selector: str, repo: str, cwd: Path) -> str | None:
    """`owner/repo` of the PR: the explicit repo argument, else the one in a PR URL, else the repo `gh repo set-default` chose
    (git config `remote.<name>.gh-resolved`: `base` names that remote, or the value is the slug itself), else `origin`."""
    if repo:
        return repo if SLUG.match(repo) else None
    url = PR_URL_PARTS.match(selector)
    if url:
        return f"{url.group(1)}/{url.group(2)}"
    git: list[str] = binary("DTS2_GIT_BIN", "git")
    resolved: str | None = run([*git, "config", "--get-regexp", r"^remote\..*\.gh-resolved$"], cwd)
    for line in (resolved or "").splitlines():
        key, _, value = line.strip().partition(" ")
        name: str = key.removeprefix("remote.").removesuffix(".gh-resolved")
        value = value.strip()
        if value == "base" and name:
            remote_url: str | None = run([*git, "remote", "get-url", name], cwd)
            return slug_of_url(remote_url) if remote_url else None
        if SLUG.match(value):
            return value
    remote: str | None = run([*git, "remote", "get-url", "origin"], cwd)
    return slug_of_url(remote) if remote else None


def rest_pr_facts(selector: str, cwd: Path, repo: str) -> tuple[str | None, str | None]:
    """(base branch, head sha) read through the REST API, for a PR named by number or URL; used when `gh pr view` (GraphQL)
    is unavailable or refused."""
    url = PR_URL_PARTS.match(selector)
    number: str = url.group(3) if url else selector
    slug: str | None = repo_slug(selector, repo, cwd) if PR_NUMBER.match(number) else None
    if slug is None:
        return None, None
    raw: str | None = run([*binary("DTS2_GH_BIN", "gh"), "api", f"repos/{slug}/pulls/{number}"], cwd)
    try:
        data: Any = json.loads(raw) if raw else {}
    except ValueError:
        return None, None
    base: Any = data.get("base") if isinstance(data, dict) else None
    head: Any = data.get("head") if isinstance(data, dict) else None
    ref: Any = base.get("ref") if isinstance(base, dict) else None
    sha: Any = head.get("sha") if isinstance(head, dict) else None
    return (ref if isinstance(ref, str) else None, sha if isinstance(sha, str) else None)


def pr_facts(selector: str, cwd: Path, repo: str = "") -> tuple[str | None, str | None]:
    """(base branch, head sha) of the PR a `gh pr merge` names; (None, None) when gh cannot say."""
    cmd: list[str] = [*binary("DTS2_GH_BIN", "gh"), "pr", "view", *([selector] if selector else []),
                      *(["--repo", repo] if repo else []), "--json", "baseRefName,headRefOid"]
    raw: str | None = run(cmd, cwd)
    try:
        data: Any = json.loads(raw) if raw else {}
    except ValueError:
        return None, None
    if not isinstance(data, dict):
        return None, None
    base, head = data.get("baseRefName"), data.get("headRefOid")
    if raw is None and selector:
        return rest_pr_facts(selector, cwd, repo)
    return (base if isinstance(base, str) else None, head if isinstance(head, str) else None)


def match_head_pin(args: list[str]) -> str | None:
    """The value of `--match-head-commit` (spaced or `=`) among a `gh pr merge`'s arguments."""
    for i, arg in enumerate(args):
        if arg == "--match-head-commit" and i + 1 < len(args):
            return args[i + 1]
        if arg.startswith("--match-head-commit="):
            return arg.split("=", 1)[1]
    return None


def merge_selector(args: list[str]) -> str | None:
    """The PR a `gh pr merge` names: "" for the current branch's PR (no positional), a number, branch or PR URL, or None when
    a positional argument exists but is not safe (the caller fails closed instead of guessing)."""
    plain: list[str] = []
    skip: bool = False
    for arg in args:
        if skip:
            skip = False
        elif arg in MERGE_VALUE_FLAGS:
            skip = True
        elif not arg.startswith("-"):
            plain.append(arg)
    if not plain:
        return ""
    return plain[0] if SAFE_REF.match(plain[0]) or PR_URL.match(plain[0]) else None


def run_state(stamp_dir: Path) -> str:
    """`active` while a lanes run in this stamp still has work to merge, `finished` once it has none, `unknown` when the
    stamp holds no run state at all. merge-pending.txt (the lanes not yet merged, written by lanes.py) decides when it exists;
    otherwise any lane status.json that is not `done` keeps the run active."""
    try:
        return "active" if (stamp_dir / PENDING_NAME).read_text(encoding="utf-8").strip() else "finished"
    except OSError:
        pass
    phases: list[str] = []
    for path in stamp_dir.glob(f"*/{STATUS_NAME}"):
        try:
            data: Any = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        phases.append(str(data.get("status", "")) if isinstance(data, dict) else "")
    if not phases:
        return "unknown"
    return "finished" if all(p == DONE_PHASE for p in phases) else "active"


def protected_branches(cwd: Path) -> set[str]:
    """main, master and the configured default branch always. The configured `merge.target` (default `dev`) and every
    `Base:` branch of a grant only while a lanes run is active; a target recorded by `lanes.py merge-target` until its run
    is finished. A run that merged everything, and the files it left behind, protect nothing."""
    config: dict[str, str] = merge_config(cwd)
    found: set[str] = {*PROTECTED_BRANCHES, config["default_branch"]}
    runs: Path = cwd / RUNS_DIR
    states: dict[Path, str] = {d: run_state(d) for d in sorted(runs.glob("*")) if d.is_dir()}
    if "active" in states.values():
        found.add(config["target"])
    for stamp_dir, state in states.items():
        if state == "active":
            found |= {g["base_ref"] for g in grants(cwd, stamp_dir.name)}
        target_file: Path = stamp_dir / "merge-target.txt"
        try:
            target: str = target_file.read_text(encoding="utf-8").strip() if state != "finished" else ""
        except OSError:
            continue
        if SAFE_REF.match(target):
            found.add(target)
    return found


def gate_pr(selector: str, repo: str, cwd: Path, pin: str | None = None, flags: list[str] | None = None,
            via_api: bool = False) -> str | None:
    """None when the merge may pass. `pin` is the head sha the command pins and `flags` its own arguments; they matter only
    to the green-merge path (see the module docstring), which can pass a protected base the merge-go check refused."""
    base, sha = pr_facts(selector, cwd, repo)
    if base is None:
        return "cannot tell which branch this pull request merges into; check the number and that `gh auth status` works, then try again"
    if base not in protected_branches(cwd):
        return None
    reason: str | None = authorized(cwd, sha, base)
    if reason is None and via_api:
        return api_merge_refusal(selector, repo, pin, cwd)
    if reason is None or not green_merge_enabled():
        return reason
    refusal: str | None = green_merge_refusal(selector, repo, cwd, base, sha, pin, flags or [], via_api)
    return None if refusal is None else f"{reason}; green-merge path: {refusal}"


def api_merge_refusal(number: str, repo: str, pin: str | None, cwd: Path) -> str | None:
    """Under a standing approval a REST merge passes the same checks as `gh pr merge`, whose words the policy gate reads."""
    import approvals  # noqa: PLC0415 - only a merge asks
    import policy_gate  # noqa: PLC0415 - it imports this module
    if not approvals.standing_auto_merge(cwd) or approvals.is_human_approved("merge", number, cwd):
        return None
    return policy_gate.merge_refusal(["pr", "merge", number, *(["-R", repo] if repo else []),
                                      *(["--match-head-commit", pin] if pin else [])], cwd)


def green_flag_refusal(flags: list[str]) -> str | None:
    """Refusal for the `gh pr merge` flags a green merge never uses: --auto, --admin, --delete-branch / -d."""
    skip: bool = False
    for arg in flags:
        if skip:
            skip = False
        elif arg in MERGE_VALUE_FLAGS:
            skip = True
        elif arg == "--auto" or arg.startswith("--auto="):
            return "native auto-merge is never armed; merge directly once the required checks are green"
        elif arg == "--admin" or arg.startswith("--admin="):
            return "--admin skips branch protection and is denied; wait for the required checks instead"
        elif arg.startswith("--delete-branch") or re.match(r"^-[A-Za-z]*d[A-Za-z]*$", arg):
            return "--delete-branch / -d deletes a ref, which an agent never does; drop it and run the command again"
    return None


def green_merge_refusal(selector: str, repo: str, cwd: Path, base: str, sha: str | None, pin: str | None,
                        flags: list[str], via_api: bool) -> str | None:
    """None when an agent may merge this PR into the protected `base` without a merge-go: it names the PR by number or
    URL, pins the live head, uses no --auto / --admin / --delete-branch, and every required check of the base is green on
    that head. Else the reason, which says what to do."""
    if not (PR_NUMBER.match(selector) or PR_URL_PARTS.match(selector)):
        return "name the PR by number or URL (`gh pr merge <n> --match-head-commit <sha>`), not by branch or the current branch"
    refusal: str | None = None if via_api else green_flag_refusal(flags)
    if refusal is not None:
        return refusal
    how: str = "`-f sha=<sha>` on the call" if via_api else "`--match-head-commit <sha>`"
    if not pin or not HEAD_SHA.match(pin.lower()):
        return f"pin the PR head with {how} (the full 40-character sha) so a later push cannot ride along"
    if not sha or pin.lower() != sha.lower():
        return f"the pinned sha {pin[:10]} is not the PR head {(sha or 'unknown')[:10]}; fetch the PR, wait for its checks, and pin the live head"
    slug: str | None = repo_slug(selector, repo, cwd)
    if slug is None:
        return "cannot tell owner/repo for this PR; pass `-R owner/repo` or a PR URL"
    import policy_gate  # noqa: PLC0415 - policy_gate imports guard at module level
    refusal = policy_gate.required_checks_refusal(base, slug, sha.lower(), cwd)
    if refusal is not None:
        return refusal
    pr_url = PR_URL_PARTS.match(selector)
    number: str = pr_url.group(3) if pr_url else selector
    return sensitive_paths_refusal(slug, number, cwd, policy_gate)


def changed_paths(slug: str, number: str, cwd: Path) -> tuple[list[str], str | None]:
    """(every path the PR adds, changes, deletes or renames, old names included; None), or (nothing, why it cannot be told)."""
    raw: str | None = run([*binary("DTS2_GH_BIN", "gh"), "api", f"repos/{slug}/pulls/{number}/files?per_page=100"], cwd)
    try:
        files: Any = json.loads(raw) if raw else None
    except ValueError:
        files = None
    if not isinstance(files, list):
        return [], "cannot read the files this PR changes, so the sensitive-path check fails closed; retry, or merge with a per-PR approval"
    if len(files) >= 100:
        return [], "the PR lists 100 or more files, so the sensitive-path check may be cut short; merge with a per-PR approval"
    rows: list[dict[str, Any]] = [f for f in files if isinstance(f, dict)]
    return [str(row[key]) for row in rows for key in ("filename", "previous_filename") if row.get(key)], None


def sensitive_paths_refusal(slug: str, number: str, cwd: Path, policy_gate: Any) -> str | None:
    """Refusal when the PR touches an `auto_merge_never_paths` file (workflows, policy, settings, .env, migrations), the same
    list the policy gate's standing grant honours; fails closed when the file list cannot be read or may be cut short."""
    names, problem = changed_paths(slug, number, cwd)
    if problem is not None:
        return problem
    hit: str | None = policy_gate.never_path_hit(policy_gate.load_policy(), names)
    if hit is not None:
        return (f"the PR touches {hit}, a sensitive path (workflows, policy, settings, .env, migrations) that a green merge never covers; "
                f"merge with a per-PR approval: {OWNER_SAYS}")
    return None


def api_fields(args: list[str]) -> list[tuple[str, str]]:
    """The `key=value` body fields of a gh api call in any spelling (`api_parts`), and the ones in the endpoint's query."""
    options, plain = api_parts(args)
    pairs: list[str] = [value for name, value in options if name in ("--field", "--raw-field") and "=" in value]
    pairs += [pair for word in plain[:1] for pair in unquote(word.partition("?")[2]).split("&") if "=" in pair]
    return [(key, value) for key, _, value in (pair.partition("=") for pair in pairs)]


def api_field(args: list[str], name: str) -> str | None:
    """The last value a gh api call gives the field `name`, or None."""
    return next((value for key, value in reversed(api_fields(args)) if key == name), None)


def api_endpoint(args: list[str]) -> str:
    """The endpoint of a gh api call: its first positional argument, as written."""
    return next(iter(api_parts(args)[1]), "")


def api_path(endpoint: str) -> str:
    """An endpoint's path the way a server reads it: no query, percent-escapes decoded, no empty, `.` or `..` parts."""
    path: str = endpoint.split("?", 1)[0].split("#", 1)[0]
    for _ in range(API_DECODES):
        path = unquote(path)
    return posixpath.normpath("/" + re.sub(r"^https?://[^/]*", "", path, flags=re.I).replace("\\", "/")).replace("//", "/")


def api_parts(args: list[str]) -> tuple[list[tuple[str, str]], list[str]]:
    """((long flag name, value) pairs, positionals) of a gh api call, read the way gh reads them: `-X PUT`, `-XPUT`, `-X=PUT`,
    `-iXPUT`, `--method PUT` and `--method=PUT` are the same option."""
    options: list[tuple[str, str]] = []
    plain: list[str] = []
    rest: list[str] = list(args)
    while rest:
        arg: str = rest.pop(0)
        if arg == "--":
            return options, plain + rest
        if arg.startswith("--"):
            name, sep, value = arg.partition("=")
            if not sep and name in GH_API_VALUE_FLAGS:
                value = rest.pop(0) if rest else ""
            options.append((name, value))
        elif arg.startswith("-") and len(arg) > 1:
            at: int = next((i for i, letter in enumerate(arg) if letter in GH_API_SHORT), 0)
            if not at:
                options.append((arg, ""))
                continue
            value = arg[at + 1:].removeprefix("=") if arg[at + 1:] else (rest.pop(0) if rest else "")
            options.append((GH_API_SHORT[arg[at]], value))
        else:
            plain.append(arg)
    return options, plain


def api_writes(args: list[str]) -> bool:
    """True unless a gh api call is surely a GET: no body field without `-X GET`, no other method in any spelling, and no header
    asking the server for one."""
    options, _ = api_parts(args)
    methods: list[str] = [value.upper() for name, value in options if name == "--method"]
    if any(is_override(name, value) for name, value in options):
        return True
    if methods:
        return any(method != "GET" for method in methods)
    return any(name in API_BODY for name, _ in options)


def api_write_denial(args: list[str], protected: set[str]) -> str | None:
    """Non-GET gh api calls that name a protected branch and move it without a pull request: `/merges`, `/git/refs`,
    `/branches/<protected>/` and `/contents/` (which writes to the default branch when no `branch` is given)."""
    endpoint: str = api_path(api_endpoint(args)).lower()
    names: set[str] = {name.lower() for name in protected}

    def branches(field: str) -> list[str]:
        return [value.strip().lower().removeprefix("refs/").removeprefix("heads/") for key, value in api_fields(args) if key == field]

    if endpoint.endswith("/merges") and names & set(branches("base")):
        return "a gh api merge into a protected branch bypasses the merge gate; open a pull request and use `gh pr merge`"
    if "/git/refs" in endpoint and names & {endpoint.split("/git/refs", 1)[1].removeprefix("/heads").lstrip("/"), *branches("ref")}:
        return "a gh api write to git refs on a protected branch bypasses the merge gate; push another branch and open a pull request"
    if "/branches/" in endpoint and names & {endpoint.split("/branches/", 1)[1].split("/", 1)[0], *branches("new_name")}:
        return "a gh api write to a protected branch bypasses the merge gate; a person changes its settings on GitHub"
    whole: bool = not branches("branch") and not any(name == "--input" for name, _ in api_parts(args)[0])
    if "/contents/" in endpoint and (whole or names & set(branches("branch"))):
        return "a gh api contents write to a protected branch bypasses the merge gate; name another branch with -f branch=<branch>"
    return None


def api_merge_denial(args: list[str], cwd: Path) -> str | None:
    """`gh api` calls that merge or move a protected branch, given the words after `gh api`: a non-GET on .../pulls/<n>/merge is gated like
    `gh pr merge <n>` (in the repo the path names); a graphql query that merges or moves a branch cannot be matched to a PR and is denied."""
    endpoint: str = api_path(api_endpoint(args))
    if endpoint.lower().endswith("/graphql"):
        query: str = " ".join(value for key, value in api_fields(args) if key == "query")
        if API_MERGE_MUTATION.search(query):
            return "a graphql merge cannot be matched to a merge-go; use `gh pr merge` so the guard can check it"
        if API_BRANCH_MUTATION.search(query):
            return "a graphql call that moves, merges or unprotects a branch cannot be matched to a merge-go; use a pull request and `gh pr merge`"
        return None
    if not api_writes(args):
        return None
    found = API_MERGE_PATH.search(endpoint)
    pin: str | None = api_field(args, "sha")
    if API_OPEN_PATH.search(endpoint) or (found and not found.group(1).isdigit()) or (found and pin and expands(pin)):
        return MERGE_UNREADABLE
    if found:
        owner = API_REPO_PATH.search(endpoint)
        return gate_pr(found.group(1), f"{owner.group(1)}/{owner.group(2)}" if owner else "", cwd, pin, args, True)
    if api_method(args) == "DELETE" and "/git/refs" in endpoint.lower():
        return "an agent never deletes a ref (a branch or tag) through gh api; leave the branch for the owner to delete"
    return api_write_denial(args, protected_branches(cwd))


def git_ref_sha(ref: str, cwd: Path) -> str | None:
    if not SAFE_SRC.match(ref):
        return None
    out: str | None = run([*binary("DTS2_GIT_BIN", "git"), "rev-parse", f"{ref}^{{commit}}"], cwd)
    return out or None


PUSH_VALUE_FLAGS: Final[frozenset[str]] = frozenset({"-o", "--push-option", "--receive-pack", "--exec", "--repo"})
HEAD_NAMES: Final[frozenset[str]] = frozenset({"HEAD", "@"})


def push_specs(args: list[str]) -> list[str]:
    """The refspecs of a push as written, after its remote. A push that names none gives an empty one, which stands for the current branch."""
    plain: list[str] = []
    rest: list[str] = list(args)
    while rest:
        arg: str = rest.pop(0)
        if arg == "--":
            plain += rest
            break
        if arg in PUSH_VALUE_FLAGS:
            rest = rest[1:]
        elif not arg.startswith("-"):
            plain.append(arg)
    return plain[1:] or [""]


def push_refspecs(args: list[str], current: str) -> list[tuple[str, str]]:
    """(source ref, destination branch) for each refspec of a push; no refspec pushes the `current` branch, and a bare
    name pushes the same name."""
    pairs: list[tuple[str, str]] = []
    for spec in push_specs(args):
        src, _, dst = (spec or current).lstrip("+").partition(":")
        dst = (dst or src).removeprefix("refs/").removeprefix("heads/")
        pairs.append(("HEAD" if src == "@" else src, current if dst in HEAD_NAMES else dst))
    return pairs


def step(folder: Path | None, target: str) -> Path | None:
    """The folder `cd target` leads to; None when the line does not show it or it is not there yet."""
    if folder is None or expands(target) or target.startswith("-"):
        return None
    reached: Path = folder / os.path.expanduser(target or "~")
    return reached.resolve() if reached.is_dir() else None


def moved_to(words: list[str], current: str, folder: Path) -> str:
    """The branch checked out after a command that starts on `current`; empty when the line does not show it."""
    if Path(words[0]).name == "gh":
        return "" if gh_words(words)[0][:2] in (["pr", "checkout"], ["pr", "co"]) else current
    sub, args, _ = git_subcommand(words)
    plain: list[str] = [arg for arg in args if not arg.startswith("-")]
    flags: list[str] = [arg for arg in args if arg.startswith("-")]
    if sub == "rebase":
        return plain[1] if len(plain) == 2 else current
    if sub == "branch":
        return plain[-1] if {"-m", "-M", "--move"} & set(flags) and plain[:-1] in ([], [current]) else current
    if sub not in ("checkout", "switch") or "--" in args:
        return current
    made: str | None = next((args[i + 1] for i, arg in enumerate(args[:-1]) if arg in ("-b", "-B", "-c", "-C", "--create", "--orphan")), None)
    if made is None and (len(plain) != 1 or (sub == "checkout" and (folder / plain[0]).exists())):
        return "" if args == ["-"] else current  # `git checkout <file>` stays on the branch
    name: str = made or (plain[0].partition("/")[2] if {"-t", "--track"} & set(flags) else plain[0])
    return "" if expands(name) or {"-d", "--detach"} & set(flags) else name


def branches_at(parts: list[Part], cwd: Path) -> list[str]:
    """For each command, the branch checked out in its folder when it runs, as far as the line shows it; empty otherwise. git is asked
    only when the line has a push."""
    if not any("push" in part.words for part in parts):
        return [""] * len(parts)
    here: Path = Path.cwd()
    folders: dict[tuple[int, ...], Path | None] = {(): here if cwd in (here, *here.parents) else cwd}
    heads: dict[Path, str] = {}
    found: list[str] = []
    for part in parts:
        scope: tuple[int, ...] = part.scope
        while scope not in folders:
            scope = scope[:-1]
        folder: Path | None = folders[scope]
        words: list[str] = part.words
        name: str = Path(words[0]).name if words else ""
        current: str = ""
        if name in ("cd", "pushd", "popd"):
            folders[part.scope] = step(folder, "".join(words[1:2]) if name == "cd" else "".join(words[1:2]) or "-")
        elif name in ("git", "gh"):
            for i, word in enumerate(words[:-1]):
                folder = step(folder, words[i + 1]) if name == "git" and word == "-C" else folder
            if folder is not None and not any(word.startswith(("--git-dir", "GIT_DIR=")) for word in part.raw):
                root: Path = git_root(folder)
                current = heads[root] if root in heads else run([*binary("DTS2_GIT_BIN", "git"), "rev-parse", "--abbrev-ref", "HEAD"], folder) or ""
                heads[root] = moved_to(words, current, folder)
        found.append(current)
    return found


def push_denial(args: list[str], cwd: Path, current: str) -> str | None:
    if is_force(args):
        return "a force-push, or a push that deletes a branch, can lose work and is always refused; add a new commit and push without force"
    protected: set[str] = protected_branches(cwd)
    for src, dst in push_refspecs(args, current):
        if dst not in protected:
            continue
        reason: str | None = authorized(cwd, git_ref_sha(src or "HEAD", cwd), dst)
        if reason is not None:
            return reason
    return None


def repo_flag(args: list[str]) -> str:
    """The `-R` / `--repo` / `--repo=` value among a subcommand's own arguments."""
    for i, arg in enumerate(args):
        if arg in ("-R", "--repo") and i + 1 < len(args):
            return args[i + 1]
        if arg.startswith("--repo="):
            return arg.split("=", 1)[1]
    return ""


MERGE_UNREADABLE: Final[str] = (
    "this merge does not write out its pull request number or head commit. Read them with `gh pr view <branch> --json number,headRefOid`, then "
    "run `gh pr merge <number> --merge --match-head-commit <full sha>` with both values written out")


def hides_merge(args: list[str]) -> bool:
    """True when a `gh pr merge` names a pull request or a head commit that the line does not show."""
    selector: str | None = merge_selector(args)
    return selector is None or expands(selector) or expands(match_head_pin(args) or "")


def merge_bash_denial(words: list[str], cwd: Path, current: str = "") -> str | None:
    head: str = Path(words[0]).name
    if head == "gh":
        rest, repo = gh_words(words)
        if rest[:2] == ["pr", "merge"]:
            args: list[str] = rest[2:]
            if hides_merge(args):
                return MERGE_UNREADABLE
            return gate_pr(merge_selector(args) or "", repo_flag(args) or repo, cwd, match_head_pin(args), args)
        return api_merge_denial(rest[1:], cwd) if rest[:1] == ["api"] else None
    if head == "git":
        sub, args, _ = git_subcommand(words)
        return RAW_PUSH_DENIAL if sub in RAW_PUSH else push_denial(args, cwd, current) if sub == "push" else None
    return RAW_PUSH_DENIAL if head.startswith("git-") and head[4:] in ("push", *RAW_PUSH) else None


def merge_denial(payload: dict[str, Any], cwd: Path) -> str | None:
    if payload.get("tool_name") != "Bash":
        return None
    import merge_approval  # noqa: PLC0415 - merge_approval imports guard at module level
    approved, held = merge_approval.verdict(command_of(payload), cwd)
    if approved:
        return held
    parts: list[Part] = parts_of(command_of(payload))
    for part, current in zip(parts, branches_at(parts, cwd)):
        reason: str | None = merge_bash_denial(part.words, cwd, current) if part.words else None
        if reason is not None:
            return reason
    return None


def deny_output(reason: str) -> str:
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                              "permissionDecisionReason": f"dts2-harness guard: {reason}"}})


def decide(payload: dict[str, Any], mode: str, cwd: Path) -> str | None:
    return son_denial(payload, os.environ.get("DTS2_SON_BRANCH_PREFIX", "")) if mode == "son" else merge_denial(payload, cwd)


def command_of(payload: dict[str, Any]) -> str:
    tool_input: Any = payload.get("tool_input")
    return str(tool_input.get("command", "")) if isinstance(tool_input, dict) else ""


def command_name(command: str) -> str:
    """The first command a line runs, without assignments, wrappers, folder or arguments; empty when it is not a plain name."""
    first: list[str] = next(iter(segments(command)), [""])
    name: str = Path(first[0]).name
    return name if COMMAND_NAME.match(name) else ""


# A command that shows a push or a merge. The gates refuse it when they fail with an error; any other command passes then.
SHOWS_MERGE: Final[re.Pattern[str]] = re.compile(r"\bgit\b[^\n;&|]*\bpush\b|\bpr\s+merge\b|/pulls/[^\s/]+/merge\b")


def crash_denial(gate: str, error: Exception, payload: dict[str, Any]) -> str | None:
    if not SHOWS_MERGE.search(command_of(payload)):
        return None
    return f"the {gate} failed ({type(error).__name__}) on a push or a merge; a person runs this command in their own terminal"


def log_denial(cwd: Path, log: str, reason: str, payload: dict[str, Any]) -> None:
    """Append a refusal to `log` at the git root, only in a repo that opted in: the reason and the command's name, never its
    text, which can hold a password. A failed write must not turn the refusal into exit 1, which lets the call through."""
    root: Path | None = state_root(cwd)
    if root is None:
        return
    try:
        make_private(root / log)
        append_text(root / log, json.dumps({"event": "denied", "reason": reason, "command": command_name(command_of(payload))}) + "\n")
    except Exception:  # noqa: BLE001 - the refusal is already printed; a log must not undo it
        pass


def enter(raw: str) -> Path:
    """Go to the session's folder, so a relative path in the command is resolved the way the command will, and return the folder
    settings and state are read from. A folder that is gone is no reason to stop judging."""
    start: Path = Path(raw).absolute()
    try:
        os.chdir(start)
    except OSError:
        pass
    return project_dir(start)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("son", "merge"), required=True)
    parser.add_argument("--cwd", default=".")
    parser.add_argument("--deny-exit-code", type=int, choices=(0, 2), default=0,
                        help="exit code on a refusal; 2 for agents that block only on exit 2 (Muse)")
    args = parser.parse_args()
    raw: str = sys.stdin.read()
    try:
        payload: Any = json.loads(raw)
    except ValueError:
        return 0
    if not isinstance(payload, dict):
        return 0
    cwd: Path = enter(args.cwd)
    try:
        reason: str | None = decide(payload, args.mode, cwd)
    except Exception as exc:  # noqa: BLE001 - an uncaught error exits non-zero, which lets the call through
        reason = crash_denial("guard", exc, payload)
    if reason is not None:
        print(deny_output(reason))
        if args.deny_exit_code:
            print(reason, file=sys.stderr)
        if args.mode == "merge":
            log_denial(cwd, LOG_NAME, reason, payload)
    return args.deny_exit_code if reason is not None else 0


if __name__ == "__main__":
    sys.exit(main())
