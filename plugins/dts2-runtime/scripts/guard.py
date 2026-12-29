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

A denial is printed as the documented PreToolUse JSON and exits 0 (2 with --deny-exit-code 2, for Muse); anything the guard cannot parse is allowed through only
when it is not a command the guard watches (fail closed for the watched commands)."""
from __future__ import annotations

import argparse
import json
import os
import posixpath
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath
from typing import Any, Final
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
SEGMENT_SPLIT: Final[re.Pattern[str]] = re.compile(r"&&|\|\||(?<![&>])&(?![&>])|[;|\n]")  # unquoted operators; see split_segments
WRAPPERS: Final[frozenset[str]] = frozenset({"env", "sudo", "command", "exec", "timeout", "time", "nice", "nohup", "stdbuf",
                                             "builtin", "xargs"})
SHELLS: Final[frozenset[str]] = frozenset({"bash", "sh", "zsh", "dash", "ksh"})
WATCHED: Final[re.Pattern[str]] = re.compile(r"\b(push|merge|mergePullRequest)\b")
RESERVED: Final[frozenset[str]] = frozenset({"if", "then", "else", "elif", "fi", "do", "done", "while", "until", "for", "in",
                                             "case", "esac", "select", "!", "{", "}", "function"})  # `time` is a wrapper
DEF_OPEN: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z_][A-Za-z0-9_.:+-]*\(\)\{?$")
GLOB_CHARS: Final[frozenset[str]] = frozenset("{}*?[")
GH_API_VALUE_FLAGS: Final[frozenset[str]] = frozenset({"-f", "-F", "-H", "-X", "-q", "-t", "-p", "--field", "--raw-field", "--header",
                                                       "--method", "--jq", "--template", "--input", "--hostname", "--cache",
                                                       "--preview"})
GH_API_SHORT: Final[dict[str, str]] = {"X": "--method", "f": "--raw-field", "F": "--field", "H": "--header", "q": "--jq",
                                       "t": "--template", "p": "--preview"}
GIT_BUILTINS: Final[frozenset[str]] = frozenset("""add am annotate apply archive bisect blame branch bundle cat-file checkout
cherry cherry-pick clean clone commit config count-objects describe diff difftool fetch filter-branch for-each-ref format-patch
fsck gc grep hash-object help init log ls-files ls-remote ls-tree maintenance merge merge-base merge-file merge-tree mergetool
mv name-rev notes pull push range-diff read-tree rebase reflog remote repack replace request-pull reset restore rev-list
rev-parse revert rm send-email shortlog show show-branch show-ref sparse-checkout stash status submodule switch symbolic-ref tag
update-index update-ref var verify-commit verify-tag version whatchanged worktree write-tree""".split())
API_BODY: Final[tuple[str, ...]] = ("--field", "--raw-field", "--input")
API_DECODES: Final[int] = 3  # an escape of an escape is decoded again by some proxies
# GraphQL mutations that move or unprotect a branch, or merge, without a pull request number the guard can check.
API_BRANCH_MUTATION: Final[re.Pattern[str]] = re.compile(
    r"\b(?:updateRefs?|deleteRef|mergeBranch|createCommitOnBranch|enqueuePullRequest|(?:create|update|delete)BranchProtectionRule)\b")
PROTECTED_API: Final[tuple[str, ...]] = ("/merges", "/git/refs", "/branches/", "/contents/")
SHELL_C: Final[re.Pattern[str]] = re.compile(r"^-[A-Za-z]*c[A-Za-z]*$")
FLAG_WITH_VALUE: Final[frozenset[str]] = frozenset({"-s", "-k", "-n", "-o", "-e", "-i", "-u", "-g", "-C", "-I", "-L", "-P",
                                                    "--signal", "--kill-after", "--adjustment", "--unset", "--chdir"})
ENV_VALUE_FLAGS: Final[frozenset[str]] = frozenset({"-u", "-C", "-S", "--unset", "--chdir", "--split-string"})  # env's own; `-i` takes none
DURATION: Final[re.Pattern[str]] = re.compile(r"^\d+(\.\d+)?[smhd]?$")
MAX_DEPTH: Final[int] = 4
GH_GLOBAL_VALUE: Final[frozenset[str]] = frozenset({"-R", "--repo", "--hostname"})
MERGE_VALUE_FLAGS: Final[frozenset[str]] = frozenset({"-b", "--body", "-F", "--body-file", "-t", "--subject", "-A", "--author-email",
                                                      "--match-head-commit", "-R", "--repo"})
PR_URL: Final[re.Pattern[str]] = re.compile(r"^https://[^\s]+/pull/\d+$")
API_MERGE_PATH: Final[re.Pattern[str]] = re.compile(r"/pulls/(\d+)/merge/?(?:[?#].*)?$", re.I)
API_REPO_PATH: Final[re.Pattern[str]] = re.compile(r"(?:^|/)repos/([A-Za-z0-9._-]+)/([A-Za-z0-9._-]+)/pulls/")
API_FILE_FIELD: Final[re.Pattern[str]] = re.compile(r"^[^=\s]+=@")
GRANT_COMMANDS: Final[frozenset[str]] = frozenset({"merge-go", "merge-go-step", "merge-target", "gc-restore", "publish"})
SWEEP_COMMANDS: Final[frozenset[str]] = frozenset({"archive", "backup", "delete"})
BODY_VALUE_FLAGS: Final[frozenset[str]] = frozenset({"-b", "--body", "-F", "--body-file", "-t", "--subject", "-A", "--author-email"})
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
WRITE_TOOLS: Final[frozenset[str]] = frozenset({"Edit", "Write", "NotebookEdit", "MultiEdit"})
READ_TOOLS: Final[frozenset[str]] = frozenset({"Read", "Glob", "Grep"})
PATH_KEYS: Final[tuple[str, ...]] = ("file_path", "path", "notebook_path")
CONFIG_ESCAPES: Final[tuple[str, ...]] = ("core.hookspath", "git_external_diff")
INTERPRETERS: Final[frozenset[str]] = frozenset({"python", "python3", "node", "ruby", "perl"})
INLINE_CODE_FLAGS: Final[frozenset[str]] = frozenset({"-c", "-m", "-e", "--eval", "-E"})
PLUGIN_ROOT_SPELLINGS: Final[tuple[str, ...]] = ("${CLAUDE_PLUGIN_ROOT}", "$CLAUDE_PLUGIN_ROOT")
ENV_READER: Final[str] = "print" + "env"
STARTERS: Final[frozenset[str]] = frozenset({"pwd", "ls", "cat", "echo", ENV_READER})  # the read-only words son_launch.STARTER_ALLOWED lists
SAFE_ENV_NAME: Final[re.Pattern[str]] = re.compile(
    r"^(?:CLAUDE_PLUGIN_ROOT|DTS2_(?!PR_)(?![A-Z0-9_]*(?:TOKEN|KEY|SECRET|PASSWORD|CREDENTIAL))[A-Z0-9_]+|HOME|PWD|USER|PATH)$")
# A `$` in a starter's words: `$(` is left to the substitution check; anything else must be `$NAME` or `${NAME}` with a
# non-secret name, so an expanded token, `${!PREFIX*}` and `${X:-y}` are refused.
EXPANSION: Final[re.Pattern[str]] = re.compile(r"\$(?!\()(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))?")
# The shell expands a glob after the hook has seen the text, so `cat ~/.s?h/id_r[sv]a` would read a key the deny rules name.
PATH_STARTERS: Final[frozenset[str]] = frozenset({"cat", "ls"})
SUBSTITUTION_OK: Final[frozenset[str]] = frozenset({"date", "git"})  # allowed inside a starter's `$(...)`
HARNESS_SCRIPTS: Final[Path] = Path(__file__).resolve().parent  # the installed plugin's own scripts/ (lives under ~/.claude/)
SAFE_REF: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9._/@-]+$")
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


def join_continuations(text: str) -> str:
    """Remove backslash-newline pairs outside single quotes, the way the shell joins a continued line."""
    out: list[str] = []
    quote: str = ""
    i: int = 0
    while i < len(text):
        c: str = text[i]
        if quote == "'":
            quote = "" if c == "'" else quote
        elif c == "\\" and i + 1 < len(text):
            if text[i + 1] == "\n":
                i += 2
                continue
            out.append(c)
            i += 1
            c = text[i]
        elif c in "'\"":
            quote = c if quote != c else ""
        out.append(c)
        i += 1
    return "".join(out)


def watched(command: str) -> bool:
    """True when a line names push / merge, also through a continuation, quote or backslash split (`pu""sh`, `mer\\ge`)."""
    joined: str = join_continuations(command)
    return WATCHED.search(joined) is not None or WATCHED.search(re.sub(r"[\\'\"]", "", joined)) is not None


LITERAL_DOLLAR: Final[str] = "\ue000"  # stands for a `$` or backtick the shell leaves alone inside single quotes
LITERAL_TICK: Final[str] = "\ue001"


def mask_literals(text: str) -> str:
    """Swap each `$` and backtick inside single quotes for an inert stand-in, so `git commit -m '$(env)'` holds no expansion.
    Double quotes and bare text are left alone (the shell expands there); `unmask_literals` undoes it. The scan keeps a stack,
    so a quote inside a nested `$(...)` belongs to that substitution and a `'` inside double quotes stays literal.
    Only an unescaped `$(` opens a substitution; an escaped `\\$(` and the PID `$$` (as in `$$(`) do not."""
    out: list[str] = []
    stack: list[str] = []  # open contexts, innermost last: `'`, `"` or `(` (command text of a substitution or subshell)
    i: int = 0
    while i < len(text):
        c: str = text[i]
        top: str = stack[-1] if stack else "("
        if top == "'":
            stack = stack[:-1] if c == "'" else stack
            c = LITERAL_DOLLAR if c == "$" else LITERAL_TICK if c == "`" else c
        elif c == "\\" and i + 1 < len(text):
            out.append(c)
            i += 1
            c = text[i]
        elif top == '"' and c == '"':
            stack = stack[:-1]
        elif c == "$" and top in ('"', "(") and text[i + 1:i + 2] in ("(", "$"):
            stack = stack + ["("] if text[i + 1] == "(" else stack  # `$(` opens a substitution; `$$` is the PID
            out.append(c)
            i += 1
            c = text[i]
        elif top == "(" and c in "'\"":
            stack.append(c)
        elif top == "(" and c == "(":
            stack.append("(")
        elif top == "(" and c == ")" and stack:
            stack = stack[:-1]
        out.append(c)
        i += 1
    return "".join(out)


def unmask_literals(text: str) -> str:
    return text.replace(LITERAL_DOLLAR, "$").replace(LITERAL_TICK, "`")


# The shell reader. The quick readers above and below treat a line as flat text; the shell nests quotes, substitutions and comments.
# `views` gives the gates both: the line as written, and the line as the shell reads it. A command is refused when either is.
ANSI_ESCAPES: Final[dict[str, str]] = {"n": "\n", "t": "\t", "r": "\r", "a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f", "v": "\v"}
ANSI_CODE: Final[re.Pattern[str]] = re.compile(r"x([0-9A-Fa-f]{1,2})|u([0-9A-Fa-f]{1,4})|U([0-9A-Fa-f]{1,8})|([0-7]{1,3})")
CASE_WORD: Final[re.Pattern[str]] = re.compile(r"case(?=[ \t\n])")
CASE_BEFORE: Final[re.Pattern[str]] = re.compile(r"(?:^|[;&|({\n`]|\b(?:do|then|else|elif|if|while|until|time|!))[ \t]*$")
NEEDS_READER: Final[re.Pattern[str]] = re.compile(r"#|\$['\"]|\\\n|\$\(|`|\$\{[^}]*['\"]")


def ansi_word(text: str, i: int) -> tuple[str, int] | None:
    """(`$'...'` as a plain single-quoted word, position after it), with `i` just past the opening quote; None when it never closes."""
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
    return ("'" + "".join(out).replace("'", "'\\''") + "'", i + 1) if i < len(text) else None


def read_shell(text: str, start: int = 0, inside: bool = False) -> tuple[str, int | None]:
    """(the text from `start` with comments dropped, continued lines joined and `$'...'` written as a plain quoted word, where it ends).
    With `inside` the reading starts just past a `$(` and ends just past the `)` that closes it; None when that never comes."""
    out: list[str] = []
    stack: list[str] = ["("] if inside else []  # "'", '"', "(", "`", "{" (a `${`), "A" (arithmetic) and "c" (a case, whose arms end in `)`)
    pending: list[dict[str, Any]] = []
    fresh: bool = True  # a word may start here, so a `#` opens a comment
    i: int = start
    while i < len(text):
        char: str = text[i]
        top: str = stack[-1] if stack else ""
        was, fresh = fresh, False
        if top == "'":
            if char == "'":
                stack.pop()
        elif char == "\\":
            if text[i + 1:i + 2] == "\n":
                i, fresh = i + 2, was
                continue
            out.append(text[i:i + 2])
            i += 2
            continue
        elif char == '"':
            stack.pop() if top == '"' else stack.append('"')
        elif text.startswith("$((", i):
            stack.append("A")
            out.append("$((")
            i += 3
            continue
        elif text.startswith(("$(", "${"), i):
            stack.append(text[i + 1])
            out.append(text[i:i + 2])
            i, fresh = i + 2, text[i + 1] == "("
            continue
        elif char == "`":
            stack.pop() if top == "`" else stack.append("`")
            fresh = True
        elif top == "{" and char == "}":
            stack.pop()
        elif top == '"' or (top == "{" and '"' in stack[-2:-1]):
            pass
        elif text.startswith("$'", i):
            word = ansi_word(text, i + 2)
            if word is None:
                return "".join(out) + text[i:], None
            out.append(word[0])
            i = word[1]
            continue
        elif text.startswith('$"', i):
            i += 1
            continue
        elif char == "'":
            stack.append(char)
        elif top == "{":
            pass
        elif char == "#" and was and "A" not in stack:
            newline: int = text.find("\n", i)
            i = len(text) if newline < 0 else newline
            if "`" in stack and 0 <= (tick := text.find("`", i - 1 if newline < 0 else start)) < i:
                i = text.find("`", len(text) if tick < 0 else tick)
            fresh = True
            continue
        elif top == "A" and char == ")":
            stack.pop()
            if text.startswith("))", i):
                out.append("))")
                i += 2
                continue
            stack.append("(")  # `((a); b)`: a group in a group, and the inner one ends here
            stack.pop()
        elif char == "(":
            stack.append("A" if text.startswith("((", i) else "(")
            if stack[-1] == "A":
                out.append("((")
                i += 2
                continue
            fresh = True
        elif char == ")" and top == "(":
            stack.pop()
            if inside and not stack:
                return "".join(out), i + 1
            fresh = True
        elif top == "c" and text.startswith("esac", i) and was:
            stack.pop()
        elif char == "c" and was and CASE_WORD.match(text, i) and CASE_BEFORE.search("".join(out[-12:])):
            stack.append("c")
        elif text.startswith("<<<", i):
            out.append("<<<")
            i += 3
            continue
        elif text.startswith("<<", i) and "A" not in stack:
            operator = heredoc_operator(text, i)
            if operator is None:
                return "".join(out) + text[i:], None
            pending.append({"delimiter": operator[0], "quoted": operator[1], "strip_tabs": operator[2]})
            out.append(text[i:operator[3]])
            i = operator[3]
            continue
        elif char == "\n" and pending:
            after: int | None = read_bodies(text, i + 1, pending)
            if after is None:
                return "".join(out) + text[i:], None
            out.append(text[i:after])
            i, pending, fresh = after, [], True
            continue
        else:
            fresh = char in " \t\n;|&)<>"
        out.append(char)
        i += 1
    return "".join(out), None


def flatten(text: str) -> str:
    """`text` with every substitution, and every `${...}` that holds a quote, cut down to a stand-in, so the quotes inside cannot be
    taken for quotes of the line. The commands inside are judged on their own (`substitutions`)."""
    out: list[str] = []
    quote: str = ""
    i: int = 0
    while i < len(text):
        char: str = text[i]
        if quote == "'":
            quote = "" if char == "'" else quote
        elif char == "\\":
            out.append(text[i:i + 2])
            i += 2
            continue
        elif char == '"' or (char == "'" and not quote):
            quote = "" if quote == char else char
        elif text.startswith("$(", i):
            end: int | None = read_shell(text, i + 2, True)[1]
            if end is None:
                return "".join(out) + text[i:]
            out.append("$(:)")
            i = end
            continue
        elif char == "`":
            tick = re.compile(r"(?:\\.|[^`\\])*`", re.S).match(text, i + 1)
            if tick is None:
                return "".join(out) + text[i:]
            out.append("$(:)")
            i = tick.end()
            continue
        elif text.startswith("${", i):
            close: int = brace_end(text, i + 2, quote == '"')
            whole: str = text[i:close]
            out.append("${_}" if re.search(r"['\"\\`(]", whole) else whole)
            i = close
            continue
        out.append(char)
        i += 1
    return "".join(out)


def brace_end(text: str, i: int, quoted: bool) -> int:
    """The position after the `}` that closes the `${` opened before `i`; the end of the text when it never closes."""
    in_quotes: bool = False
    while i < len(text):
        char: str = text[i]
        if char == "\\":
            i += 2
            continue
        if char == '"':
            in_quotes = not in_quotes
        elif char == "'" and not quoted and not in_quotes:
            close: int = text.find("'", i + 1)
            if close < 0:
                return len(text)
            i = close
        elif text.startswith("$(", i):
            i = read_shell(text, i + 2, True)[1] or len(text)
            continue
        elif text.startswith("${", i):
            i = brace_end(text, i + 2, quoted or in_quotes)
            continue
        elif char == "}" and not in_quotes:
            return i + 1
        i += 1
    return len(text)


def views(command: str) -> list[tuple[str, str]]:
    """The readings of a line to judge, each as (the text to split into commands, the text to look for substitutions in)."""
    if not NEEDS_READER.search(command):
        return [(command, command)]
    read: str = read_shell(command)[0]
    flat: str = flatten(read)
    return [(command, command)] if flat == command else [(command, command), (flat, read)]


def substitutions(text: str) -> list[str]:
    """Inner texts of `$(...)` and backtick pairs, so commands hidden in them are checked too: up to the first `)` that balances
    the brackets, and up to the `)` that closes it for the shell when a quote or comment makes that another one."""
    found: list[str] = []
    pos: int = 0
    while (start := text.find("$(", pos)) != -1:
        depth, k = 1, start + 2
        while k < len(text) and depth:
            depth += {"(": 1, ")": -1}.get(text[k], 0)
            k += 1
        found.append(text[start + 2:k - 1 if depth == 0 else k])
        end: int | None = read_shell(text, start + 2, True)[1]
        if text[start + 2:len(text) if end is None else end - 1] != found[-1]:
            found.append(text[start + 2:len(text) if end is None else end - 1])
        pos = start + 2
    found += re.findall(r"`([^`]*)`", text)
    return found


ENV_VALUE_LETTERS: Final[str] = "uCS"  # env's short flags that take a value (`-u NAME`, `-C DIR`, `-S STR`)


def env_flag_width(flag: str) -> int:
    """Words an `env` flag consumes: 2 when its value is the next word (`-u`, `-iu`, `--unset`), else 1 (`-i`, `-uNAME`, `--unset=X`)."""
    if flag.startswith("--"):
        return 2 if flag in ENV_VALUE_FLAGS else 1
    letters: str = flag[1:]
    hit: list[int] = [i for i, ch in enumerate(letters) if ch in ENV_VALUE_LETTERS]
    return 2 if hit and hit[0] == len(letters) - 1 else 1


def strip_wrappers(words: list[str], seen: list[str] | None = None) -> list[str]:
    """Drop env assignments and the wrappers Claude Code strips (`timeout N`, `time`, `nice`, `nohup`, `stdbuf`, `builtin`,
    bare `xargs`) and their flags, leaving the command that actually runs. The wrapper names dropped are appended to `seen`."""
    while words:
        head: str = Path(words[0]).name
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0]):
            words = words[1:]
        elif head in WRAPPERS:
            if seen is not None:
                seen.append(head)
            words = words[1:]
            while words and (words[0].startswith("-") or (head in ("timeout", "nice") and DURATION.match(words[0]))
                             or (head == "env" and "=" in words[0])):
                width: int = env_flag_width(words[0]) if head == "env" else (2 if words[0] in FLAG_WITH_VALUE else 1)
                words = words[width:]
        else:
            break
    return words


def strip_reserved(words: list[str]) -> list[str]:
    """Drop shell reserved words, function definitions (`f()`, `f(){`, `function f`) and case-arm patterns (`x)`) from the front
    of a simple command, so `then git push` and `! git push` are seen as `git push`."""
    while words:
        head: str = words[0]
        if head in ("for", "select", "case"):
            if head == "case" and "in" in words[2:3]:
                words = words[3:]
                continue
            return []  # a loop header or a case subject: a word list, not a command
        if head == "function":
            words = words[2:]
        elif head in RESERVED:
            words = words[1:]
        elif DEF_OPEN.match(head):
            words = words[1:]
        elif len(words) > 1 and words[1].startswith("()"):
            words = words[2:] if words[1] == "()" or words[1] == "(){" else words[1:]
        elif ")" in head and not head.startswith(("$", "`")):
            rest: str = head.split(")", 1)[1]
            words = ([rest] if rest else []) + words[1:]
        else:
            break
    return words


def strip_leading(words: list[str], seen: list[str] | None = None) -> list[str]:
    """Reserved words, definitions and wrappers, repeated until the command word is stable."""
    while True:
        after: list[str] = strip_wrappers(strip_reserved(words), seen)
        if after == words:
            return after
        words = after


def read_word(text: str, start: int) -> tuple[str, int]:
    """One shell word from `start`, honouring quotes and backslashes; stops at unquoted whitespace, `<` or `>`.
    Raises ValueError on an unbalanced quote."""
    chars: list[str] = []
    quote: str = ""
    i: int = start
    while i < len(text):
        c: str = text[i]
        if quote:
            if c == quote:
                quote = ""
            elif quote == '"' and c == "\\" and i + 1 < len(text) and text[i + 1] in '"\\$`':
                i += 1
                chars.append(text[i])
            else:
                chars.append(c)
        elif c in "'\"":
            quote = c
        elif c == "\\" and i + 1 < len(text):
            i += 1
            chars.append(text[i])
        elif c.isspace() or c in "<>":
            break
        else:
            chars.append(c)
        i += 1
    if quote:
        raise ValueError("unbalanced quote")
    return "".join(chars), i


def tokenize(part: str) -> tuple[list[str], list[tuple[str, str]]]:
    """(words, redirects) of one simple command. A redirect operator (`>`, `>>`, `2>`, `&>`, `>&`, `<`, `<<`) and its target
    are not words, even when glued to the neighbouring word (`git push origin main>/dev/null`); they come back as
    (operator, target) so a caller can still check what is written or read. Raises ValueError on an unbalanced quote."""
    words: list[str] = []
    redirects: list[tuple[str, str]] = []
    i: int = 0
    while i < len(part):
        if part[i].isspace():
            i += 1
        elif part[i] in "<>":
            j: int = i
            while j < len(part) and part[j] in "<>&":
                j += 1
            op: str = part[i:j]
            while j < len(part) and part[j].isspace():
                j += 1
            target, i = read_word(part, j)
            redirects.append((op, target))
        else:
            word, i = read_word(part, i)
            if i < len(part) and part[i] in "<>" and (word.isdigit() or word == "&"):
                continue  # an fd number or `&` glued to its operator (`2>`, `&>`) belongs to the redirect
            words.append(word)
    return words, redirects


def split_segments(command: str) -> list[str]:
    """Split a shell line at `&&`, `||`, `|`, `&`, `;` and newlines that sit outside quotes and are not backslash-escaped, so a
    quoted `\\|` or `;` (a grep pattern) stays inside its word. An unbalanced quote swallows the rest of the line into one
    part, which then fails to tokenize (the fail-closed case `parse_failed` reports)."""
    parts: list[str] = []
    start: int = 0
    quote: str = ""
    i: int = 0
    while i < len(command):
        c: str = command[i]
        if c == "\\" and quote != "'":
            i += 2
            continue
        if quote:
            quote = "" if c == quote else quote
            i += 1
            continue
        if c in "'\"":
            quote = c
            i += 1
            continue
        if c == "#" and (i == 0 or command[i - 1].isspace() or command[i - 1] in ";|&("):
            # A shell comment runs to the newline; its quotes must not swallow the commands on the next lines.
            parts.append(command[start:i])
            newline: int = command.find("\n", i)
            i = start = len(command) if newline < 0 else newline
            continue
        match = SEGMENT_SPLIT.match(command, i)
        if match is None:
            i += 1
            continue
        parts.append(command[start:i])
        i = start = match.end()
    parts.append(command[start:])
    return parts


def cleaned(part: str) -> str:
    return part.strip().lstrip("({ \t").rstrip(")} \t")


class Words(list):  # type: ignore[type-arg]
    """The words of one simple command. `split`: its text holds an unquoted `$` or backtick, which the shell splits into any
    number of words (so it can add a flag). `braces`: it holds an unquoted `{a,b}`, which the shell also turns into more words.
    `masked`: the same words with every `$` and backtick that single quotes keep literal swapped for a stand-in. `pasted`: an outer
    shell put a variable into this text before the inner one read it, so the quotes seen here protect nothing."""

    def __init__(self, words: list[str], split: bool, masked: list[str] | None = None, braces: bool = False) -> None:
        super().__init__(words)
        self.split: bool = split
        self.masked: list[str] = words if masked is None else masked
        self.braces: bool = braces
        self.pasted: bool = False


def paste(commands: list[Any]) -> None:
    """Mark commands whose text an outer shell expanded first (`sh -c "gh api \"$x\""`): nothing in them is protected by quotes."""
    for words in commands:
        if isinstance(words, Words):
            words.split = words.pasted = True
            words.masked = list(words)


QUOTED_SPAN: Final[re.Pattern[str]] = re.compile(r"'[^']*'|\"(?:\\.|[^\"\\])*\"|\\.", re.S)
BRACE_LIST: Final[re.Pattern[str]] = re.compile(r"\{[^{}\s]*(?:,|\.\.)[^{}\s]*\}")


def described(text: str, words: list[str]) -> Words:
    """`words`, the last ones of the simple command `text`, with what its quoting says about them."""
    masked: str = mask_literals(text)
    try:
        inert: list[str] = tokenize(masked)[0][-len(words):]
    except ValueError:
        return Words(words, True, words, True)
    return Words(words, unquoted_expansion(argument_text(masked)), inert, BRACE_LIST.search(QUOTED_SPAN.sub("q", text)) is not None)


def unquoted_expansion(part: str) -> bool:
    """True when `part` holds a `$` or backtick outside double quotes (single-quoted ones are already masked). An expansion
    inside double quotes stays one word; one outside is split by the shell. `$(...)` inside double quotes is skipped, read the way
    the shell reads it. A quote or a substitution that never closes counts as True: what follows it cannot be told apart."""
    quote: bool = False
    i: int = 0
    while i < len(part):
        c: str = part[i]
        if c == "\\":
            i += 2
            continue
        if quote:
            if c == '"':
                quote = False
            elif part.startswith("$(", i):
                end: int | None = read_shell(part, i + 2, True)[1]
                if end is None:
                    return True
                i = end
                continue
            elif c == "`":
                close: int = part.find("`", i + 1)
                if close < 0:
                    return True
                i = close
        elif c == '"':
            quote = True
        elif c == "'":
            close = part.find("'", i + 1)
            if close < 0:
                return True
            i = close
        elif c in "$`":
            return True
        i += 1
    return quote


LEADING_ASSIGNMENT: Final[re.Pattern[str]] = re.compile(r"[A-Za-z_]\w*\+?=")


def argument_text(part: str) -> str:
    """The raw text of a simple command's words, without its redirects and leading assignments: an unquoted expansion in
    `X=$Y` or `> $OUT` cannot add arguments to the command, so it must not mark the command's arguments as split."""
    raw: list[str] = []
    i: int = 0
    try:
        while i < len(part):
            if part[i].isspace():
                i += 1
            elif part[i] in "<>":
                j: int = i
                while j < len(part) and part[j] in "<>&":
                    j += 1
                while j < len(part) and part[j].isspace():
                    j += 1
                _, i = read_word(part, j)
            else:
                start: int = i
                word, i = read_word(part, i)
                if i < len(part) and part[i] in "<>" and (word.isdigit() or word == "&"):
                    continue
                raw.append(part[start:i])
    except ValueError:
        return part
    while raw and LEADING_ASSIGNMENT.match(raw[0]):
        raw.pop(0)
    return " ".join(raw)


# gh sub-commands that only read. They count only when both words are written out right after `gh`.
GH_READS: Final[frozenset[tuple[str, str]]] = frozenset((noun, verb) for noun, verbs in {
    "pr": ("view", "list", "status", "checks", "diff"), "issue": ("view", "list", "status"), "run": ("view", "list", "watch"),
    "release": ("view", "list"), "repo": ("view", "list"), "workflow": ("view", "list"), "label": ("list",),
    "search": ("prs", "issues", "repos", "code", "commits")}.items() for verb in verbs)
LOOP_TEXT_HEADS: Final[frozenset[str]] = frozenset({"echo", "printf", "jq", "grep", "head", "tail", "wc", "sort", "cut", "tr", "sleep", "true"})
# A `for` loop over plain words is judged once per word, with the word in place of the variable. That is done only when the line holds
# one loop and nothing the reader below could take for something else (LOOP_PLAIN, LOOP_WORDS), the body just reads (GH_READS, a gh api
# GET, text tools) and nothing on the line can set the variable another way or split its value. Otherwise the `$` stays and the gates
# refuse it.
LOOP_HEAD: Final[re.Pattern[str]] = re.compile(
    r"(?:^|(?<=[;&|\n]))[ \t\n]*for[ \t]+([A-Za-z_]\w*)[ \t]+in((?:[ \t]+[A-Za-z0-9][\w./@:+-]*)+)[ \t]*[;\n][ \t\n]*do(?=[ \t\n])")
LOOP_END: Final[re.Pattern[str]] = re.compile(r"(?<=[;\n])[ \t\n]*done(?=[ \t\n;&|]|$)")
LOOP_WORDS: Final[re.Pattern[str]] = re.compile(r"\b(?:for|do|done)\b")
LOOP_NESTED: Final[re.Pattern[str]] = re.compile(r"\b(?:while|until|select(?!\()|case|esac|if|fi|then|elif|else)\b")
# Text whose quotes all close and that holds, outside single quotes, no escape, substitution, parenthesis, comment or special `$`.
LOOP_PLAIN: Final[re.Pattern[str]] = re.compile(
    r"(?:'[^']*'|\"(?:[^\"\\`$]|\$(?=[A-Za-z_])|\$\{\w+\})*\"|[^'\"\\`$()#]|\$(?=[A-Za-z_])|\$\{\w+\})*")
LOOP_UNSAFE: Final[re.Pattern[str]] = re.compile(
    r"\b(?:IFS|eval|source|read|readarray|mapfile|declare|typeset|local|export|readonly|printf|let|getopts|set|unset|shift|select(?!\()|"
    r"function|wait|trap|alias|enable|exec|coproc|shopt)\b|(?:^|[;&|(\n])\s*\.\s")
MAX_LOOP_WORDS: Final[int] = 50


def runs_text(command: str) -> bool:
    """True when a line starts a shell, an interpreter or a script, which could run what another command on it prints."""
    return any(name == "./script" or name in HEREDOC_EXECUTORS for name in line_heads(command))


def unroll(command: str) -> str:
    """The line with its one simple `for NAME in word word; do ...; done` written out, one copy of the body per word; any other line
    comes back as it is."""
    bare: str = re.sub(r"[\\'\"]", "", command)
    if "<<" in command or "#" in command or runs_text(command) or any(
            LOOP_UNSAFE.search(text) or LOOP_NESTED.search(text) for text in (command, bare)):
        return command
    if any(sorted(LOOP_WORDS.findall(text)) != ["do", "done", "for"] for text in (command, bare)):
        return command
    return unroll_loop(command) or command


def only_reads(words: list[str]) -> bool:
    head: str = words[0]
    return head in LOOP_TEXT_HEADS or (head == "gh" and (tuple(words[1:3]) in GH_READS or (words[1:2] == ["api"] and not api_writes(words[2:]))))


def unroll_loop(command: str) -> str | None:
    head = LOOP_HEAD.search(command)
    if head is None or re.search(r"['\"$<]", command[:head.start()]):
        return None
    done = LOOP_END.search(command, head.end())
    name, values = head.group(1), head.group(2).split()
    if done is None or len(values) > MAX_LOOP_WORDS:
        return None
    body: str = command[head.end():done.start()]
    # Each stretch must be plain on its own: a quote opened in one and closed in the next would change what the others mean.
    if not all(LOOP_PLAIN.fullmatch(text) for text in (command[:head.start()], body, command[done.end():])):
        return None
    rest: str = command[:head.start()] + "\n" + command[done.end():]
    use: str = rf"\$(?:{name}(?![\w\[:])|\{{{name}\}})"
    if re.search(rf"\$\{{?[!#]?{name}\b", rest) or re.search(rf"(?<![\w.$/{{-]){name}\b", body + rest) \
            or re.search(rf"\$\{{[!#]?{name}\b(?!\}})", body):
        return None
    pieces: list[str] = re.split(r"('[^']*'|\"(?:\\.|[^\"\\])*\"|\\.)", body, flags=re.S)

    def fill(piece: str, value: str) -> str:
        if piece.startswith(("'", "\\")):
            return piece
        return re.sub(r"(\\.)|" + use, lambda m: m.group(1) or value, piece, flags=re.S)

    copies: str = "\n".join("".join(fill(piece, value) for piece in pieces) for value in values)
    if not all(only_reads(words) for words in segments(copies)):
        return None
    return command[:head.start()] + "\n" + copies + " " + command[done.end():]


def parts_of(command: str, depth: int, notes: list[str] | None = None) -> list[tuple[list[str], list[tuple[str, str]]]]:
    """Each simple command of a shell line as (words, redirects), with reserved words and wrappers stripped and the text of
    `bash -c`, `sh -c`, `eval`, `$(...)` and backticks checked too. A part that does not tokenize falls back to a plain
    whitespace split. A part that is only redirects comes back with no words. Wrapper names dropped go into `notes`. Every reading of
    the line (`views`) adds its commands."""
    if depth > MAX_DEPTH:
        return []
    return [part for text, source in views(command) for part in parts_in(text, source, depth, notes)]


def parts_in(text: str, source: str, depth: int, notes: list[str] | None) -> list[tuple[list[str], list[tuple[str, str]]]]:
    """`parts_of` for one reading of the line."""
    found: list[tuple[list[str], list[tuple[str, str]]]] = []
    for hidden in substitutions(join_continuations(source)):
        found += parts_of(hidden, depth + 1, notes)
    for part in split_segments(join_continuations(text)):
        try:
            words, redirects = tokenize(cleaned(part))
        except ValueError:
            words, redirects = cleaned(part).split(), []
        words = strip_leading(words, notes)
        if not words:
            if redirects:
                found.append(([], redirects))
            continue
        command_words: Words = described(cleaned(part), words)
        found.append((command_words, redirects))
        head: str = Path(words[0]).name
        inner: list[tuple[list[str], list[tuple[str, str]]]] = []
        if head == "eval":
            inner = parts_of(" ".join(words[1:]), depth + 1, notes)
        elif head in SHELLS:
            flags = [i for i, w in enumerate(words[1:], 1) if SHELL_C.match(w)]
            if flags and flags[0] + 1 < len(words):
                inner = parts_of(words[flags[0] + 1], depth + 1, notes)
        if any(expands(word) for word in command_words.masked[1:]):
            paste([part_words for part_words, _ in inner])
        found += inner
    return found


def segments(command: str) -> list[list[str]]:
    """The words of each simple command of a shell line (redirects removed): split on `;`, `&&`, `||`, `|`, `&` and
    newlines, with leading `(` / `{` and wrappers stripped. See `parse_failed` for the fail-closed case."""
    return [words for words, _ in parts_of(command, 0) if words]


def parse_failed(command: str) -> bool:
    """True when a line names a watched word (push, merge) but a part of it cannot be parsed, or nesting runs too deep."""
    if not watched(command):
        return False
    return unparsable(command, 0)


def unparsable(command: str, depth: int) -> bool:
    if depth > MAX_DEPTH:
        return True
    for text, source in views(command):
        if any(unparsable(inner, depth + 1) for inner in substitutions(join_continuations(source))):
            return True
        for part in split_segments(join_continuations(text)):
            try:
                tokenize(cleaned(part))
            except ValueError:
                return True
    return False


# Heredocs. A heredoc body is input to its command, not shell lines. The gates only treat it as text when every command on
# the line matches the allowlist (`heredoc_allowlisted`, below `Heredocs`) and none of the checks here sees a way to run the
# body (a shell, an interpreter, eval, source, xargs, ssh, a script path, a pipe after the operator), and every operator on
# the line parses; otherwise the line is judged as written. The denylists stay as a second layer under the allowlist.
HEREDOC_DATA_HEADS: Final[frozenset[str]] = frozenset({"cat", "tee", "grep", "egrep", "fgrep", "rg", "wc", "head", "tail", "sort",
                                                       "uniq", "jq", "base64", "tr", "cut", "diff", "column", "less", "more"})
HEREDOC_GIT_SUBS: Final[frozenset[str]] = frozenset({"commit", "hash-object", "notes", "tag"})  # no apply/am: a patch can write a hook
HEREDOC_GH_SUBS: Final[frozenset[tuple[str, ...]]] = frozenset({
    ("pr", "create"), ("pr", "edit"), ("pr", "comment"), ("pr", "review"), ("pr", "merge"), ("issue", "create"),
    ("issue", "edit"), ("issue", "comment"), ("release", "create"), ("release", "edit"), ("api",)})
HEREDOC_INTERPRETERS: Final[frozenset[str]] = frozenset({
    "python", "python3", "python2", "py", "node", "nodejs", "deno", "bun", "perl", "ruby", "php", "lua", "pwsh", "powershell",
    "osascript", "awk", "gawk", "mawk", "sed", "Rscript", "tclsh", "expect", "irb", "xargs", "parallel"})
# Alternate and versioned interpreters: a trailing version or variant (`3.12`, `18`, `-4`, `_64`) is cut before the match.
HEREDOC_INTERPRETER_STEMS: Final[frozenset[str]] = frozenset({
    "python", "py", "pypy", "ipython", "jython", "micropython", "node", "nodejs", "deno", "bun", "tsx", "ts-node", "jshell",
    "perl", "ruby", "jruby", "php", "lua", "luajit", "julia", "r", "rscript", "groovy", "kotlin", "kotlinc", "scala", "swift",
    "guile", "racket", "ocaml", "ghci", "runghc", "elixir", "iex", "erl", "escript", "clojure", "bb", "nu", "fish", "tcsh",
    "csh", "mksh", "yash", "xonsh", "elvish", "pwsh", "powershell", "osascript", "awk", "gawk", "mawk", "nawk", "sed", "gsed",
    "tclsh", "wish", "expect", "irb", "xargs", "parallel", "busybox"})
INTERPRETER_VERSION: Final[re.Pattern[str]] = re.compile(r"[-_.]?[\d][\d._-]*$")
HEREDOC_EXECUTORS: Final[frozenset[str]] = SHELLS | HEREDOC_INTERPRETERS | frozenset({
    "eval", "source", ".", "exec", "ssh", "su", "doas", "make", "npx", "pnpx", "bunx", "watch", "script"})
# Outside the bodies, a process substitution (`> >(bash)`, `<(...)`) can hand a body to a program the tokenizer reports only as a
# redirect target, and anything under the git dir (a hook) can be written now and run by a later git command.
# A function definition, alias, hash or PATH change on the line can make `cat` mean something else.
# An editor, pager or startup-file variable, or an export/declare of one, can make a reader run the body.
HEREDOC_RUNS_LATER: Final[re.Pattern[str]] = re.compile(
    r"[<>]\(|\.git\b|\bgit[_-](?:dir|path|common-dir)\b|\bhooks?\b|hookspath"
    r"|\(\s*\)|\bfunction\b|\b(?:alias|hash|enable|export|declare|typeset)\b|\bPATH\+?="
    r"|\b(?:\w*EDITOR|VISUAL|GIT_\w+|BASH_ENV|ENV|LESSOPEN|LESSCLOSE|\w*PAGER)\+?=|core\.(?:editor|pager)"
    r"|(?<![\w-])--(?:pre|pre-glob|compress-program)\b", re.I)
# Reader options that hand the input to another program, and a git option that opens the editor on the body.
HEREDOC_READER_RUNS: Final[re.Pattern[str]] = re.compile(r"^--(?:pre|pre-glob|compress-program)(?:=|$)")
HEREDOC_GIT_EDIT: Final[re.Pattern[str]] = re.compile(r"^(?:--edit|-[A-Za-z]*e[A-Za-z]*)$")
# In an unquoted body, bash 5.3 `${ cmd; }` / `${| cmd; }` and arithmetic (`$((a[$(...)]))`, `$[...]`) can also run commands.
HEREDOC_BODY_RUNS: Final[re.Pattern[str]] = re.compile(r"\$\{[\s|]|\$\(\(|\$\[")
SCRIPT_SUFFIXES: Final[tuple[str, ...]] = (".sh", ".bash", ".zsh", ".py", ".js", ".mjs", ".cjs", ".ts", ".ps1", ".pl", ".rb", ".php")


class Heredocs:
    """What a line's heredocs mean for the gates. `text` is the line to judge: with every body and delimiter line removed when
    all bodies are data (`stripped`), plus each `$(...)` / backtick of an unquoted body as a line of its own (the shell runs
    those); otherwise the line as written. `bodies` are the body texts, `receivers` the command names fed by them and `heads`
    every command name on the line outside the bodies (wrappers such as xargs included)."""

    def __init__(self, text: str, stripped: bool = False, bodies: tuple[str, ...] = (), receivers: tuple[str, ...] = (),
                 heads: frozenset[str] = frozenset()) -> None:
        self.text, self.stripped, self.bodies, self.receivers, self.heads = text, stripped, bodies, receivers, heads

    @property
    def interpreter_fed(self) -> bool:
        """True when a body may reach a non-shell interpreter (or xargs), whose language the gates cannot parse."""
        return bool(self.bodies) and any(is_interpreter(name) for name in (*self.receivers, *self.heads))


def is_interpreter(name: str) -> bool:
    """True for a heredoc interpreter by name, also by path or with a version or variant suffix (`/usr/bin/python3.12`,
    `node18`, `Rscript-4`), and for the alternates in `HEREDOC_INTERPRETER_STEMS` (`pypy3`, `ipython`, `tsx`)."""
    base: str = name.replace("\\", "/").rsplit("/", 1)[-1]
    if base.lower().endswith(".exe"):
        base = base[:-4]
    stem: str = INTERPRETER_VERSION.sub("", base)
    return base in HEREDOC_INTERPRETERS or stem in HEREDOC_INTERPRETERS or stem.lower() in HEREDOC_INTERPRETER_STEMS


def heredoc_operator(text: str, i: int) -> tuple[str, bool, bool, int] | None:
    """(delimiter, quoted, strip_tabs, end) of the `<<` operator at `i`; None when its delimiter is missing or unbalanced. The
    delimiter of `<<''` is empty: an empty line ends that body."""
    j: int = i + 2
    strip_tabs: bool = text.startswith("-", j)
    j += strip_tabs
    while j < len(text) and text[j] in " \t":
        j += 1
    chars: list[str] = []
    quoted: bool = False
    while j < len(text) and text[j] not in " \t\n;|&<>()":
        if text[j] in "'\"":
            close: int = text.find(text[j], j + 1)
            if close < 0:
                return None
            chars.append(text[j + 1:close])
            quoted, j = True, close + 1
        elif text[j] == "\\":
            chars.append(text[j + 1:j + 2])
            quoted, j = True, j + 2
        else:
            chars.append(text[j])
            j += 1
    delimiter: str = "".join(chars)
    return (delimiter, quoted, strip_tabs, j) if (delimiter or quoted) and "\n" not in delimiter else None


def read_bodies(text: str, pos: int, pending: list[dict[str, Any]]) -> int | None:
    """Fill each pending heredoc's body span, reading lines from `pos`; the position after the last delimiter line, or None
    when a delimiter line never comes."""
    for doc in pending:
        doc["body_start"] = pos
        while True:
            if pos >= len(text) and (doc["delimiter"] or pos > len(text)):
                return None
            newline: int = text.find("\n", pos)
            end: int = len(text) if newline < 0 else newline
            line: str = text[pos:end]
            if (line.lstrip("\t") if doc["strip_tabs"] else line) == doc["delimiter"]:
                doc["body_end"], doc["end"] = pos, end
                pos = end
                break
            if newline < 0 or (not doc["quoted"] and line.endswith("\\")):
                return None  # bash joins `\`-newline in an unquoted body before it looks for the delimiter; do not guess
            pos = end + 1
    return pos


def scan_heredocs(text: str) -> list[dict[str, Any]] | None:
    """Every heredoc of a line with its receiver text and body span, read the way the shell reads it: quotes, `$'...'`,
    comments, `$(...)`, backticks and arithmetic `((...))` are tracked, so a `<<` there is not an operator. None when any part
    cannot be read with certainty (an unbalanced quote or delimiter, a body that never ends, a newline inside quotes)."""
    found: list[dict[str, Any]] = []
    pending: list[dict[str, Any]] = []
    stack: list[str] = []  # "'", '"', "(" (substitution or subshell), "`", "A"/"a" (arithmetic and its inner parens)
    starts: list[int] = [0]  # where the current simple command begins, per command context
    i: int = 0
    while i < len(text):
        c: str = text[i]
        top: str = stack[-1] if stack else ""
        if top == "'":
            if c == "\n" and pending:
                return None
            stack.pop() if c == "'" else None
            i += 1
            continue
        if c == "\\":
            i += 2
            continue
        if top == '"':
            if c == "\n" and pending:
                return None
            if c == '"':
                stack.pop()
            elif text.startswith("$((", i):
                stack.append("A")
                i += 3
                continue
            elif text.startswith("$(", i):
                stack.append("(")
                starts.append(i + 2)
                i += 2
                continue
            elif c == "`":
                stack.append("`")
                starts.append(i + 1)
            i += 1
            continue
        if top in ("A", "a"):
            if c == "\n" and pending:
                return None
            if c == "(":
                stack.append("a")
            elif c == ")" and top == "a":
                stack.pop()
            elif text.startswith("))", i):
                stack.pop()
                i += 2
                continue
            i += 1
            continue
        if text.startswith("$'", i):
            k: int = i + 2
            while k < len(text) and text[k] != "'":
                k += 2 if text[k] == "\\" else 1
            if k >= len(text):
                return None
            i = k + 1
            continue
        if c in "'\"":
            stack.append(c)
        elif c == "#" and (i == 0 or text[i - 1] in " \t\n;|&("):
            newline: int = text.find("\n", i)
            i = len(text) if newline < 0 else newline
            continue
        elif text.startswith("$((", i) or (text.startswith("((", i) and not text[starts[-1]:i].strip()):
            stack.append("A")
            i += 3 if c == "$" else 2
            continue
        elif text.startswith("$(", i) or c == "(":
            stack.append("(")
            i += 2 if c == "$" else 1
            starts.append(i)
            continue
        elif c == ")" and top == "(":
            stack.pop()
            starts.pop()
        elif c == "`":
            if top == "`":
                stack.pop()
                starts.pop()
            else:
                stack.append("`")
                starts.append(i + 1)
        elif text.startswith("<<", i) and not text.startswith("<<<", i):
            operator = heredoc_operator(text, i)
            if operator is None or not operator[0]:
                return None
            delimiter, quoted, strip_tabs, end = operator
            pending.append({"receiver": text[starts[-1]:i], "delimiter": delimiter, "quoted": quoted, "strip_tabs": strip_tabs,
                            "piped": False, "operator": (i, end)})
            i = end
            continue
        elif c == "|" and not text.startswith("||", i) and text[i - 1:i] != "|":
            for doc in pending:
                doc["piped"] = True
            starts[-1] = i + 1
        elif c in ";&|" and not (c == "&" and (text[i - 1:i] in ("<", ">") or text.startswith(">", i + 1))):
            starts[-1] = i + 1
        elif c == "\n":
            if pending:
                after: int | None = read_bodies(text, i + 1, pending)
                if after is None:
                    return None
                found += pending
                pending = []
                i = after
                starts[-1] = i
                continue
            starts[-1] = i + 1
        i += 1
    return None if pending or stack else found


def heredoc_receiver(receiver: str) -> tuple[str, bool]:
    """(the command name a heredoc feeds, whether it only reads the body as data). xargs in front turns the body into
    arguments, so it reports xargs and never data."""
    seen: list[str] = []
    try:
        words: list[str] = strip_leading(tokenize(cleaned(receiver))[0], seen)
    except ValueError:
        return "", False
    if "xargs" in seen:
        return "xargs", False
    if not words:
        return "", False
    head: str = Path(words[0]).name
    if head in HEREDOC_DATA_HEADS:
        return head, not any(HEREDOC_READER_RUNS.match(w) for w in words[1:])
    if head == "git":
        sub, _, config = git_subcommand(words)
        edits: bool = any(HEREDOC_GIT_EDIT.match(w) for w in words[1:])
        return head, not config and not edits and sub in HEREDOC_GIT_SUBS
    if head == "gh":
        positionals: list[str] = [w for w in gh_words(words)[0] if not w.startswith("-")]
        return head, tuple(positionals[:2]) in HEREDOC_GH_SUBS or tuple(positionals[:1]) in HEREDOC_GH_SUBS
    return head, False


def line_heads(text: str) -> frozenset[str]:
    """Every command name a line runs (its nested `bash -c`, `eval` and substitutions too), plus the wrappers in front of
    them; a path or a script file name is reported as `./script`, which counts as an executor."""
    notes: list[str] = []
    heads: set[str] = set()
    for words, _ in parts_of(text, 0, notes):
        if words:
            raw: str = words[0]
            hidden: bool = raw.startswith(("$", "`")) or "/" in raw or "\\" in raw or raw.endswith(SCRIPT_SUFFIXES)
            # A path, a script or an expanded command word may run anything; `.` has no Path name, so keep it as written.
            heads.add("./script" if hidden else Path(raw).name or raw)
    return frozenset(heads | set(notes))


# The allowlist. A heredoc body is read as text only when every command on the line (outside the bodies) has one of these
# shapes; anything else, including a command that can run or move a file, a wrapper or an assignment, keeps the whole line judged
# as written.
HEREDOC_SAFE_GH: Final[frozenset[tuple[str, ...]]] = frozenset({
    ("pr", "create"), ("pr", "edit"), ("pr", "comment"), ("pr", "review"), ("issue", "create"), ("issue", "edit"),
    ("issue", "comment"), ("release", "create"), ("release", "edit")})
HEREDOC_GH_NO: Final[frozenset[str]] = frozenset({"-e", "--editor", "-w", "--web"})
HEREDOC_COMMIT_FLAGS: Final[frozenset[str]] = frozenset({
    "-F", "--file", "-", "--file=-", "-m", "--message", "-s", "--signoff", "-q", "--quiet", "-a", "--all", "--allow-empty"})
HEREDOC_ASSIGNMENT: Final[re.Pattern[str]] = re.compile(r"(?:^|[\s;&|(`])[A-Za-z_]\w*\+?=")


# The client-side hook names git runs (githooks(5)); a file with one of these names can become a hook through core.hooksPath.
GIT_HOOK_NAMES: Final[frozenset[str]] = frozenset({
    "applypatch-msg", "pre-applypatch", "post-applypatch", "pre-commit", "pre-merge-commit", "prepare-commit-msg",
    "commit-msg", "post-commit", "pre-rebase", "post-checkout", "post-merge", "pre-push", "pre-receive", "update",
    "proc-receive", "post-receive", "post-update", "reference-transaction", "push-to-checkout", "pre-auto-gc",
    "post-rewrite", "sendemail-validate", "fsmonitor-watchman", "p4-changelist", "p4-prepare-changelist",
    "p4-post-changelist", "p4-pre-submit", "post-index-change",
})


def heredoc_safe_path(raw: str, base: str = "") -> bool:
    """A literal file path, read from `base`, that does not resolve into a git dir or a hooks-like folder (symlinks followed) and is not
    named like a git hook."""
    if not raw or any(c in raw for c in "$`*?[{~") or raw.startswith("-"):
        return False
    target: Path = Path(os.path.realpath(os.path.join(base, raw)))
    root: Path = git_root(Path.cwd())
    if (root / ".git").exists() and target.is_relative_to(root):
        target = target.relative_to(root)  # the folders above the repo say nothing about what the file is
    real: list[str] = norm_path(str(target))
    if Path(raw).name in GIT_HOOK_NAMES or any(part == ".git" or "hook" in part.lower() or part == ".husky" for part in real):
        return False  # core.hooksPath can name any folder, so a hook-named file is never plain text
    return not is_protected_write(raw) and not is_protected_write(str(target))


# Commands that may share a line with a heredoc: they print, list, count or make a folder, and never run or move a file.
HEREDOC_COMPANIONS: Final[frozenset[str]] = frozenset({"echo", "mkdir", "ls", "wc", "head", "tail", "grep", "true", "pwd"})
MAX_HEREDOC_BASES: Final[int] = 8


def heredoc_safe_part(words: list[str], redirects: list[tuple[str, str]], bases: list[str]) -> bool:
    """True when one simple command has an allowlisted shape (see the comment above `HEREDOC_SAFE_GH`). `bases` are the folders
    the line can be in at this point; a `cd` to a plain path adds to them."""
    if not words or Path(words[0]).name != words[0]:
        return False
    head, args = words[0], words[1:]
    outs: list[str] = [target for op, target in redirects if "<<" not in op]

    def safe(path: str) -> bool:
        return all(heredoc_safe_path(path, base) for base in bases)

    if head == "cat":
        return not args and all(safe(t) for t in outs)
    if head == "tee":
        return all(a == "-a" or safe(a) for a in args) and all(t == "/dev/null" for t in outs)
    if outs:
        return False
    feeds: bool = bool(redirects)  # the heredoc goes to this command itself
    if head == "cd" and not feeds:
        if len(args) != 1 or args[0].startswith("-") or not safe(os.path.join(args[0], "x")):
            return False
        bases += [os.path.join(base, args[0]) for base in bases]
        return len(bases) <= MAX_HEREDOC_BASES
    if head in HEREDOC_COMPANIONS and not feeds:
        return not any(expands(a) for a in args)
    if head == "git" and args[:1] in (["add"], ["status"]):
        return not any(expands(a) or a.startswith("-") for a in args[1:])
    if head == "git":
        values: list[str] = [a for i, a in enumerate(args[1:], 1) if args[i - 1] in ("-m", "--message")]
        return bool(args) and args[0] == "commit" and all(a in HEREDOC_COMMIT_FLAGS or a in values for a in args[1:])
    if head == "gh":
        return tuple(args[:2]) in HEREDOC_SAFE_GH and not any(a in HEREDOC_GH_NO for a in args)
    return False


def heredoc_allowlisted(outside: str, docs: list[dict[str, Any]]) -> bool:
    """True when every heredoc is quoted and unpiped and every command on the line is an allowlisted shape."""
    if not all(doc["quoted"] and not doc["piped"] for doc in docs) or HEREDOC_ASSIGNMENT.search(outside):
        return False
    notes: list[str] = []
    parts = parts_of(outside, 0, notes)
    bases: list[str] = [""]
    return bool(parts) and not notes and all(heredoc_safe_part(words, redirects, bases) for words, redirects in parts)


def heredoc_view(command: str) -> Heredocs:
    """The line the gates should judge, given its heredocs (see `Heredocs`)."""
    if "<<" not in command:
        return Heredocs(command)
    docs: list[dict[str, Any]] | None = scan_heredocs(command)
    if not docs:
        return Heredocs(command)
    # Each body goes and an empty line stays, so its operator becomes `<<''`: the line can still be read as a whole (`read_shell`).
    pieces: list[str] = []
    last: int = 0
    for start, end, text in sorted([(*doc["operator"], "<<''") for doc in docs] + [(doc["body_start"], doc["end"], "") for doc in docs]):
        pieces += [command[last:start], text]
        last = end
    runs: list[str] = []
    for doc in docs:
        if not doc["quoted"]:
            runs += substitutions(join_continuations(command[doc["body_start"]:doc["body_end"]]))
    outside: str = "".join(pieces) + command[last:]
    receivers: list[tuple[str, bool]] = [heredoc_receiver(doc["receiver"]) for doc in docs]
    heads: frozenset[str] = line_heads(outside)
    bodies: tuple[str, ...] = tuple(command[doc["body_start"]:doc["body_end"]] for doc in docs)
    names: tuple[str, ...] = tuple(name for name, _ in receivers)
    body_runs: bool = any(not doc["quoted"] and HEREDOC_BODY_RUNS.search(body) for doc, body in zip(docs, bodies))
    data: bool = all(ok for _, ok in receivers) and not any(doc["piped"] for doc in docs) and not body_runs \
        and not any(h in HEREDOC_EXECUTORS or h == "./script" for h in heads) and not HEREDOC_RUNS_LATER.search(outside) \
        and heredoc_allowlisted(outside, docs)
    if not data:
        return Heredocs(command, False, bodies, names, heads)
    return Heredocs(outside + "".join("\n" + run for run in runs), True, bodies, names, heads)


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


def looks_like_path(word: str) -> bool:
    return not word.startswith("-") or "=" in word


def path_words(words: list[str]) -> list[str]:
    """Words that can name a path, including the value after `--flag=`, `>` and `>>`."""
    found: list[str] = []
    for word in words:
        value: str = word.split("=", 1)[1] if word.startswith("--") and "=" in word else word
        found += [piece.lstrip("&") for piece in re.split(r"[<>]+", value)]
    return [w for w in found if w]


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


def gh_api_denial(words: list[str]) -> str | None:
    method: str = api_method(words)
    return None if method == "GET" else f"gh api with method {method} is denied for a son"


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


def git_alias_config(words: list[str]) -> bool:
    """True when a global `-c alias.*=...` or `--config-env` precedes the git subcommand (an alias can hide a push)."""
    i: int = 1
    while i < len(words) and words[i].startswith("-"):
        word: str = words[i]
        if word.startswith("--config-env"):
            return True
        value: str = words[i + 1] if word == "-c" and i + 1 < len(words) else (word[2:] if word.startswith("-c") else "")
        if value.lower().startswith("alias."):
            return True
        i += 2 if word in ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path") else 1
    return False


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
            return "git -c / --config-env can switch hooks or external tools on and is denied for a son"
        if sub in RAW_PUSH:
            return RAW_PUSH_DENIAL
        if sub == "push":
            return "a son never pushes: it commits, and the head pushes the lane branch"
    if head.startswith("git-") and head[4:] in ("push", *RAW_PUSH):
        return RAW_PUSH_DENIAL
    if head == "gh":
        return "a son never runs gh: the head talks to GitHub and merges after merge-go"
    for i, word in enumerate(words):
        if Path(word).name == "lanes.py" and any(w in GRANT_COMMANDS for w in words[i + 1:]):
            return "merge-go, merge-target, gc-restore and publish are the head's alone"
        if Path(word).name == "ask_expert.py" and any(w in SWEEP_COMMANDS for w in words[i + 1:]):
            return "archive, backup and delete are the head's alone"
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


def son_path_denial(tool: str, tool_input: dict[str, Any], command: str, prefix: str) -> str | None:
    lowered: str = command.lower()
    if any(token in lowered for token in CONFIG_ESCAPES):
        return "core.hooksPath and GIT_EXTERNAL_DIFF are denied for a son"
    paths: list[str] = [str(tool_input[k]) for k in PATH_KEYS if isinstance(tool_input.get(k), str)]
    if tool in READ_TOOLS | WRITE_TOOLS and any(is_secret_path(p) for p in paths):
        return "reading credentials (ssh keys, .env files, cloud credential paths) is denied for a son"
    if tool in WRITE_TOOLS and any(is_protected_write(p) and not (tool in ("Edit", "Write") and is_lane_handoff(p, prefix))
                                   for p in paths):
        return "writing .claude/, .mcp.json, merge-go.md or .git/hooks is denied for a son"
    for words, redirects in parts_of(command, 0) if tool == "Bash" else []:
        flat: list[str] = [*path_words(words), *(t for _op, t in redirects if t)]
        if any(is_secret_path(w) for w in flat if looks_like_path(w)):
            return "reading credentials (ssh keys, .env files, cloud credential paths) is denied for a son"
        writes: bool = bool(words) and Path(words[0]).name in WRITE_COMMANDS
        script: str | None = interpreter_script(words)
        exempt: str | None = script if script is not None and is_harness_script(script) else None
        route = lane_root_argument(words, exempt)
        write_words = [word for index, word in enumerate(words) if index != route]
        written: list[str] = [*(w for w in path_words(write_words) if writes and w != exempt),
                              *(t for op, t in redirects if ">" in op and t)]
        if any(is_protected_write(w) for w in written if looks_like_path(w)):
            return "writing .claude/, .mcp.json, merge-go.md or .git/hooks is denied for a son"
    return None


def escapes_worktree(target: str) -> bool:
    """A redirect target outside the lane's own tree: absolute, `~`, a variable, or a `..` step."""
    return target.startswith(("/", "~", "$")) or ".." in Path(target).parts


def starter_denial(command: str) -> str | None:
    """The allow rules for pwd, ls, cat, echo and the one-variable environment reader are plain globs over the command text, which
    do not split off a redirect or a substitution. So here: no output redirect that leaves the lane's tree (a relative path
    stays; /dev/null and descriptors are fine), a substitution holds only starter words, `date` or `git`, and the
    environment reader names only non-secret variables, never none."""
    found: bool = False
    for words, redirects in parts_of(command, 0):
        if not words or Path(words[0]).name not in STARTERS:
            continue
        found = True
        if any(">" in op and target not in ("/dev/null",) and not target.startswith("&") and escapes_worktree(target)
               for op, target in redirects):
            return "a read-only starter (pwd, ls, cat, echo) may not redirect its output outside the lane's tree; use the Write tool"
        if any(not SAFE_ENV_NAME.match(m.group(1) or m.group(2) or "") for w in words[1:] for m in EXPANSION.finditer(w)):
            return "a read-only starter may expand only a non-secret variable (CLAUDE_PLUGIN_ROOT, DTS2_* without TOKEN, KEY or SECRET, HOME, PWD, USER, PATH)"
        if Path(words[0]).name in PATH_STARTERS and any(
                not w.startswith("-") and (GLOB_CHARS & set(w) or escapes_worktree(w)) for w in words[1:]):
            return "cat and ls take plain paths inside the lane's tree (no glob, ~, absolute path or ..); use the Read or Glob tool"
        if Path(words[0]).name == ENV_READER and (len(words) < 2 or not all(SAFE_ENV_NAME.match(w) for w in words[1:])):
            return "name one non-secret variable; dumping the environment can print secrets"
    if found:
        for inner in substitutions(join_continuations(command)):
            if any(Path(w[0]).name not in STARTERS | SUBSTITUTION_OK for w, _r in parts_of(inner, 1) if w):
                return "a command substitution inside a read-only starter hides a second command; run one command per call"
    return None


def son_denial(payload: dict[str, Any], prefix: str) -> str | None:
    tool: str = str(payload.get("tool_name", ""))
    tool_input: Any = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return None
    command: str = str(tool_input.get("command", "")) if tool == "Bash" else ""
    reason: str | None = son_path_denial(tool, tool_input, command, prefix)
    if reason is not None:
        return reason
    if tool == "Bash" and parse_failed(command):
        return "a command naming push or merge could not be parsed, so the guard denies it"
    if tool == "Bash":
        reason = hidden_tool_denial(command)
        if reason is not None:
            return reason
    for words in segments(command):
        reason = son_bash_denial(words, prefix)
        if reason is not None:
            return reason
    return starter_denial(command) if tool == "Bash" else None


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
        return f"the PR touches {hit}, a sensitive path (workflows, policy, settings, .env, migrations) that a green merge never covers; merge with a per-PR approval"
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


SIMPLE_EXPANSION: Final[re.Pattern[str]] = re.compile(r"\$(?:\w+|\{\w+\})")
API_FREE_VALUES: Final[frozenset[str]] = frozenset({"--jq", "--template", "--preview", "--cache", "--field", "--raw-field"})  # in a GET
API_REPO_PLACEHOLDER: Final[re.Pattern[str]] = re.compile(r"\{(?:owner|repo)\}")
API_PLACEHOLDER: Final[re.Pattern[str]] = re.compile(r"\{(?:owner|repo|branch)\}")  # gh fills these in with the current repo
API_VARIABLE_WRITE: Final[str] = ("a variable in a gh api call that can write hides what it writes to; write the endpoint and the "
                                  "fields out")


def expands(word: str) -> bool:
    return "$" in word or "`" in word


def api_variable_denial(args: list[str], words: Words) -> str | None:
    """For a gh api call with a `$` in it: None when no variable can change its method, its target's kind or its number of words.
    That holds for a GET with double-quoted `$NAME` parts, and for a graphql query (not a mutation) whose `$` are GraphQL's own."""
    masked: list[str] = words.masked[-len(args):]
    mutation: bool = "mutation" in " ".join(args)
    if not any(expands(word) for word in masked) and api_endpoint(args) == "graphql" and not mutation:
        return None
    if mutation or api_writes(args):
        return API_VARIABLE_WRITE
    if words.split or words.braces:
        return ("a gh api argument has a shell variable outside double quotes, which can add options to the call; put double quotes "
                "around it, or write the value out")
    if any(expands(SIMPLE_EXPANSION.sub("", word)) for word in masked):
        return "a gh api argument is built by the shell in a way the guard cannot read; put it in a plain variable first, or write it out"
    options, plain = api_parts(masked)
    for name, value in options:
        if expands(name) or (expands(value) and name not in API_FREE_VALUES):
            return f"a variable sets {name.split('=')[0]} of a gh api call, so the guard cannot tell what it does; write that value out"
    if any(word.startswith(("$", "`")) for word in plain):
        return ("a gh api argument starts with a variable, so it could be an option; write the start of the endpoint out and use double "
                "quotes, as in \"repos/$NAME\"")
    return None


# The last part of an endpoint that a variable may stand for in a write: an item of a kind that never holds a branch or a merge.
API_ITEM_KINDS: Final[frozenset[str]] = frozenset({"comments", "issues", "labels", "runs", "jobs", "releases", "reviews", "milestones", "check-runs",
                                                   "caches", "artifacts"})
API_BRANCH_FIELDS: Final[frozenset[str]] = frozenset({"base", "branch", "ref", "new_name"})


def api_hidden_write(args: list[str], words: Words) -> str | None:
    """`api_variable_denial` for a line that names no push, merge or ref: a read passes, and so does a write whose variables are double-quoted
    values of an endpoint the guard can place. A variable that can set the method, the kind of target, a branch or the query does not."""
    masked: list[str] = words.masked[-len(args):]
    if not any(expands(word) for word in masked):
        return None
    options, plain = api_parts(masked)
    if any(expands(name) or (name == "--method" and expands(value)) or (name == "--header" and expands(value.partition(":")[0]))
           for name, value in options):
        return API_VARIABLE_WRITE
    if not api_writes(masked):
        return None
    if words.split or words.braces:
        return ("a gh api write has a shell variable outside double quotes, which can add options to the call; put double quotes "
                "around it, or write the value out")
    fields: list[tuple[str, str]] = api_fields(masked)
    path: str = api_path(next(iter(plain), ""))
    if path.lower().endswith("/graphql"):
        return API_VARIABLE_WRITE if any(expands(key) or (key == "query" and expands(value)) for key, value in fields) \
            or any(name in ("--field", "--raw-field") and "=" not in value for name, value in options) else None
    parent, _, last = path.rpartition("/")
    if not last or (expands(last) and parent.rpartition("/")[2] not in API_ITEM_KINDS):
        return API_VARIABLE_WRITE
    if any(marker.rstrip("/") in path.lower() for marker in PROTECTED_API) and (
            expands(path) or any(expands(key) or (key in API_BRANCH_FIELDS and expands(value)) for key, value in fields)):
        return API_VARIABLE_WRITE
    return None


def api_write_denial(args: list[str], protected: set[str]) -> str | None:
    """Non-GET gh api calls that move a protected branch without a pull request: `/merges`, `/git/refs`,
    `/branches/<protected>/` and `/contents/` (which writes to the default branch unless `branch=` names another)."""
    endpoint: str = api_path(api_endpoint(args)).lower()
    kinds: list[str] = [marker for marker in PROTECTED_API if marker.rstrip("/") in endpoint]
    if not kinds:
        return None
    names: set[str] = {name.lower() for name in protected}
    if any(name == "--input" for name, _ in api_parts(args)[0]):
        return "a gh api write whose body is read from a file or stdin cannot be inspected, so the merge gate denies it"

    def branch(name: str) -> str:
        return name.strip().lower().removeprefix("refs/").removeprefix("heads/")

    def values(field: str) -> list[str]:
        return [branch(value) for key, value in api_fields(args) if key == field]

    def hits(found: list[str]) -> bool:
        """True for a protected branch, or a value gh fills in itself (`@file`, `{branch}`)."""
        return any(name in names or name.startswith("@") or "{" in name for name in found)

    if endpoint.endswith("/merges") and (not any(values("base")) or hits(values("base"))):
        return "a gh api merge into a protected branch bypasses the merge gate; use `gh pr merge`"
    if "/git/refs" in kinds:
        refs: list[str] = [ref for ref in (branch(endpoint.split("/git/refs", 1)[1].lstrip("/")), *values("ref")) if ref]
        if not refs or hits(refs):
            return "a gh api write to git refs on a protected branch bypasses the merge gate"
    if "/branches/" in kinds:
        rest: str = endpoint.split("/branches", 1)[1].lstrip("/")
        if any(rest == name or rest.startswith(name + "/") for name in names) or hits(values("new_name")):
            return "a gh api write to a protected branch bypasses the merge gate"
    if "/contents/" in kinds and (not any(values("branch")) or hits(values("branch"))):
        return "a gh api contents write to a protected branch bypasses the merge gate"
    return None


def api_merge_denial(rest: list[str], cwd: Path) -> str | None:
    """`gh api` calls that merge: a non-GET on .../pulls/<n>/merge is gated like `gh pr merge <n>` (in the repo the path
    names); a graphql mergePullRequest cannot be matched to a PR and is denied, and so is any graphql call whose query
    text sits in a file or stdin (`-F query=@file`, `--input`), which the guard cannot read. A non-GET to `/merges`, `/git/refs`,
    `/branches/<protected>/` or `/contents/` aimed at a protected branch is denied, and so is a glob or brace in the endpoint."""
    text: str = " ".join(rest)
    if "mergePullRequest" in text or "enablePullRequestAutoMerge" in text:
        return "a graphql merge cannot be matched to a merge-go; use `gh pr merge` so the guard can check it"
    args: list[str] = rest[1:]
    if "graphql" in args or api_path(api_endpoint(args)).lower().endswith("/graphql"):
        if any(name == "--input" or API_FILE_FIELD.match(value) for name, value in [*api_parts(args)[0], *(("", a) for a in args)]):
            return "a graphql query read from a file or stdin cannot be inspected, so the merge gate denies it"
        if API_BRANCH_MUTATION.search(text):
            return "a graphql call that moves, merges or unprotects a branch cannot be matched to a merge-go; use a pull request and `gh pr merge`"
    method: str = gh_api_denial(args) or ""
    endpoint: str = next((path for path in (api_path(w) for w in (api_endpoint(args), *args)) if API_MERGE_PATH.search(path)), "")
    found = API_MERGE_PATH.search(endpoint)
    if found and method:
        owner = API_REPO_PATH.search(endpoint)
        return gate_pr(found.group(1), f"{owner.group(1)}/{owner.group(2)}" if owner else "", cwd,
                       api_field(args, "sha"), args, True)
    if method:
        if api_method(args) == "DELETE" and "/git/refs" in api_path(api_endpoint(args)).lower():
            return "an agent never deletes a ref (a branch or tag) through gh api; leave the branch for the owner to delete"
        if has_glob([api_endpoint(args).split("?", 1)[0]]):
            return "a glob or brace in this gh api endpoint hides what it writes to; write the endpoint out"
        return api_write_denial(args, protected_branches(cwd))
    return None


def git_ref_sha(ref: str, cwd: Path) -> str | None:
    if not SAFE_SRC.match(ref):
        return None
    out: str | None = run([*binary("DTS2_GIT_BIN", "git"), "rev-parse", f"{ref}^{{commit}}"], cwd)
    return out or None


PUSH_VALUE_FLAGS: Final[frozenset[str]] = frozenset({"-o", "--push-option", "--receive-pack", "--exec", "--repo"})
HEAD_NAMES: Final[frozenset[str]] = frozenset({"HEAD", "@"})


def push_specs(args: list[str]) -> list[str]:
    """The refspecs of a push as written, after its remote. The value of an option (`-o ci.skip origin`) may look like the remote, so a
    push that names nothing once those values are skipped gives an empty spec too, which stands for the current branch."""
    specs: list[str] = [a for a in args if not a.startswith("-")][1:]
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
    return [*specs, *([] if plain[1:] else [""])]


def push_refspecs(args: list[str], current: str) -> list[tuple[str, str]]:
    """(source ref, destination branch) for each refspec of a push; no refspec pushes the current branch, and a bare
    name pushes the same name."""
    pairs: list[tuple[str, str]] = []
    for spec in push_specs(args):
        src, _, dst = (spec or current).lstrip("+").partition(":")
        dst = (dst or src).removeprefix("refs/").removeprefix("heads/")
        pairs.append(("HEAD" if src == "@" else src, current if dst in HEAD_NAMES else dst))
    return pairs


# A push that names no branch sends the branch checked out when it runs, which is not the one checked out now when the same line
# changes branch or folder first.
MOVED_PUSH: Final[str] = ("this line changes the branch, the folder or git's push settings and then pushes without naming a branch, so the guard "
                          "cannot tell what the push sends; run the push as its own command, or name the branch: git push origin <branch>")
PUSH_CONFIG: Final[re.Pattern[str]] = re.compile(r"^(?:remote|push|branch|url|include|includeif|alias)\.", re.I)
BRANCH_MOVES: Final[frozenset[str]] = frozenset({"-m", "-M", "--move", "-u", "--set-upstream-to", "--unset-upstream"})
MOVE_ANYWHERE: Final[re.Pattern[str]] = re.compile(  # what comes later in the text can run earlier, or again
    r"\b(?:for|while|until|select|function|trap|coproc|alias)\b|\(\s*\)|(?<![&><])&(?![&>])")
MOVE_VARIABLES: Final[re.Pattern[str]] = re.compile(r"\bGIT_(?:DIR|WORK_TREE|COMMON_DIR|NAMESPACE|CONFIG\w*)\b|\b(?:env|sudo)\b[^;|&\n]*\s(?:-C|-D|--chdir)")
KEEPS_FOLDER: Final[frozenset[str]] = frozenset({"echo", "ls", "pwd", "true", "cat", "head", "tail", "wc", "grep"})
KEEPS_FOLDER_GIT: Final[frozenset[str]] = frozenset({"add", "commit", "status", "diff", "log", "fetch", "show", "rev-parse", "push"})


def git_folder(words: list[str]) -> list[str] | None:
    """The `-C` values before the subcommand of a git call; None when an option moves it to another repo in another way or sets
    something a push reads."""
    folders: list[str] = []
    i: int = 1
    while i < len(words) and words[i].startswith("-"):
        word: str = words[i]
        value: str = words[i + 1] if i + 1 < len(words) else ""
        if word.startswith(("--git-dir", "--work-tree", "--namespace", "--config-env")):
            return None
        if word == "-C":
            folders.append(value)
        elif word.startswith("-c") and PUSH_CONFIG.match(value if word == "-c" else word[2:]):
            return None
        i += 2 if word in ("-C", "-c", "--exec-path") else 1
    return folders


def same_repo(folders: list[str], bases: set[Path], root: Path | None) -> set[Path] | None:
    """The folders the line may be in after going to `folders` one after the other from any of `bases`; None unless each is a plain
    path that exists now and every way there stays in the work tree `root`. A step that fails leaves the line where it was."""
    reached: set[Path] = set(bases)
    for folder in folders:
        if not re.fullmatch(r"(?!-)[\w./@:+ -]+", folder) or (os.environ.get("CDPATH") and not folder.startswith(("/", "./", "../"))):
            return None
        targets: set[Path] = {(base / folder).resolve() for base in reached if (base / folder).is_dir()}
        if not targets or any(git_root(target) != root for target in targets):
            return None
        reached |= targets
    return reached


def moves_branch(words: list[str]) -> bool:
    """True when a command can leave another branch checked out, or change what a bare push sends."""
    if Path(words[0]).name == "gh":
        rest: list[str] = gh_words(words)[0]
        return rest[:2] in (["pr", "checkout"], ["pr", "co"]) or rest[:1] == ["co"]
    if Path(words[0]).name != "git":
        return False
    sub, args, _ = git_subcommand(words)
    if sub in ("checkout", "switch"):
        flags: list[str] = args[:args.index("--")] if "--" in args else args
        restores: bool = sub == "checkout" and "--" in args[:-1] and not any(re.match(r"-[a-zA-Z]*[bBdt]|--(?:orp|de|tra)", f) for f in flags)
        return not restores
    if sub == "branch":
        return any(a.split("=", 1)[0] in BRANCH_MOVES or re.match(r"-[a-zA-Z]*[mMu]", a) for a in args)
    if sub == "stash":
        return args[:1] == ["branch"]
    if sub == "config":
        reads: bool = args[:1] in (["get"], ["list"]) or any(a == "-l" or a.startswith(("--get", "--list")) for a in args)
        return not reads and any(PUSH_CONFIG.match(a) for a in args)
    if sub == "rebase":
        return len([a for a in args if not a.startswith("-")]) > 1 or any(a.startswith(("--c", "--a", "--s", "--q")) for a in args)
    return sub in ("symbolic-ref", "bisect") or (sub is not None and sub not in GIT_BUILTINS)


def starts_branch(words: list[str], cwd: Path) -> bool:
    """True for `git checkout -b <name>` or `git switch -c <name>` with a plain name that is not protected and no start point. The line
    then goes on on that new branch or, when the command fails, on the one checked out now, which push_denial judges."""
    return (len(words) == 4 and words[:3] in (["git", "checkout", "-b"], ["git", "switch", "-c"])
            and re.fullmatch(r"[A-Za-z0-9][\w./-]*", words[3]) is not None and words[3] not in protected_branches(cwd))


def moved_push_denial(command: str, cwd: Path) -> str | None:
    """Refuse a push that names no branch (or only `HEAD`) on a line that may run it on another branch, in another folder or with
    other push settings than the ones the guard can see. A `cd` or `-C` to a folder of the same work tree is no move."""
    if "push" not in command:
        return None
    bare: str = re.sub(r"[\\'\"]", "", command)
    root: Path | None = git_root(Path.cwd()) if git_root(Path.cwd()) == git_root(cwd) else None
    for text, source in views(command):
        hidden: list[list[str]] = [w for inner in substitutions(join_continuations(source)) for w, _ in parts_of(inner, 1) if w]
        lines: list[list[str]] = [w for part in split_segments(join_continuations(text)) for w, _ in parts_of(part, 0) if w]
        anywhere: bool = bool(hidden) or MOVE_ANYWHERE.search(bare) is not None
        moved: bool = MOVE_VARIABLES.search(bare) is not None
        folders: set[Path] = {Path.cwd()}
        # While only commands ran that change no folder, a folder is what it is now. A redefined `cd` ends that too.
        plain: bool = "CDPATH" not in bare and not re.search(r"\(\s*\)|\b(?:function|alias)\b", QUOTED_SPAN.sub("q", text))
        pushes: list[bool] = []  # for each push that names no branch: may something have moved before it
        for words in [*hidden, *lines]:
            head: str = Path(words[0]).name
            sub, args, _ = git_subcommand(words) if head == "git" else (None, [], False)
            if sub == "push" and not names_branch(args, cwd):
                steps: list[str] | None = git_folder(words)
                pushes.append(moved or steps is None or (steps != [] and not (plain and same_repo(steps, folders, root))))
            if head in ("cd", "pushd", "popd"):
                reached: set[Path] | None = same_repo(words[1:], folders, root) if head == "cd" and plain and len(words) == 2 else None
                moved = moved or reached is None
                folders = reached or folders
            moved = moved or (moves_branch(words) and not starts_branch(words, cwd))
            plain = plain and (head in KEEPS_FOLDER or head == "cd" or sub in KEEPS_FOLDER_GIT)
        if any(pushes) or (pushes and moved and anywhere):
            return MOVED_PUSH
    return None


def names_branch(args: list[str], cwd: Path) -> bool:
    """True when a push writes out where every refspec goes: a branch by name, or `HEAD:<branch>` with an unprotected one, for which the
    checked-out branch does not matter."""
    protected: set[str] = protected_branches(cwd)
    for spec in push_specs(args):
        src, _, dst = spec.lstrip("+").partition(":")
        if not spec or (src in HEAD_NAMES and (dst in ("", *HEAD_NAMES) or dst.removeprefix("refs/").removeprefix("heads/") in protected)):
            return False
    return True


def push_denial(args: list[str], cwd: Path) -> str | None:
    if is_force(args):
        return "a force-push, or a push that deletes a branch, can lose work and is always refused; add a new commit and push without force"
    current: str = run([*binary("DTS2_GIT_BIN", "git"), "rev-parse", "--abbrev-ref", "HEAD"], cwd) or ""
    if not current and not [a for a in args if not a.startswith("-")][1:]:
        return "cannot tell which branch this push sends; name it, as in `git push origin <branch>`"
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


def has_expansion(args: list[str], skip_values: frozenset[str] = frozenset()) -> bool:
    """True when an argument holds a `$`, so the real value (a branch, a PR number, an endpoint) is not what the guard sees.
    The values of the flags in `skip_values` (free text such as a merge body) are not looked at."""
    skip: bool = False
    for arg in args:
        if skip:
            skip = False
        elif arg in skip_values:
            skip = True
        elif arg.split("=", 1)[0] in skip_values and "=" in arg:
            continue
        elif "$" in arg:
            return True
    return False


def has_glob(args: list[str]) -> bool:
    """True when an argument holds a glob or brace character, so the real destination is not what the guard sees."""
    return any(GLOB_CHARS & set(arg) for arg in args)


def is_tool_word(word: str) -> bool:
    return word in ("git", "gh") or (word.startswith(("/", "./", "../", "~")) and Path(word).name in ("git", "gh"))


def hidden_tool_denial(command: str) -> str | None:
    """Deny a `git` / `gh` word that is not the command word of its segment on a line naming push or merge (`ssh h git push`,
    a construct this parser does not understand), and `xargs` standing in front of such a command."""
    if not watched(command):
        return None
    notes: list[str] = []
    for words, _ in parts_of(command, 0, notes):
        if any(is_tool_word(w) for w in words[1:]):
            return "git or gh comes after another command on a line that names push or merge, so the guard cannot see what runs; run it as its own command"
    if "xargs" in notes:
        return "xargs in front of a push or merge hides its arguments; run the push or merge with the values written out"
    return None


HANDED_WORDS: Final[tuple[str, ...]] = ("push", "merge", "git/refs")


def handed_over(command: str) -> bool:
    """True for a line that names push, merge or a ref, quotes and backslashes left out: every gh api call on it gets the strict reading."""
    bare: str = re.sub(r"[\\'\"]", "", join_continuations(command))
    return any(word in text for word in HANDED_WORDS for text in (command, bare))


def api_denial(rest: list[str], known: Words, cwd: Path, strict: bool) -> str | None:
    """Judge a `gh api` call. `strict` is off on a line that is not `handed_over`: there a read passes as it is, and gh's own
    `{owner}` and `{repo}` may stand in a write."""
    args: list[str] = rest[1:]
    if has_expansion(args):
        reason: str | None = api_variable_denial(args, known) if strict else api_hidden_write(args, known)
        if reason is not None:
            return reason
    writes: bool = api_writes(args)
    if not strict and not writes:
        return None
    if writes and not api_endpoint(args):
        return "this gh api call names no endpoint the guard can read; write the endpoint out"
    if not strict:
        args = [API_REPO_PLACEHOLDER.sub("x", arg) for arg in args]
    endpoint: str = api_endpoint(args).split("?", 1)[0]
    if has_glob([endpoint if writes else API_PLACEHOLDER.sub("", endpoint)]):
        return "a glob or brace in this gh api endpoint hides what it calls; write the endpoint out"
    return api_merge_denial(["api", *args], cwd)


def merge_bash_denial(words: list[str], cwd: Path, line_watched: bool = False, strict: bool = True) -> str | None:
    head: str = Path(words[0]).name
    known: Words = words if isinstance(words, Words) else Words(words, True)
    if head == "gh":
        rest, repo = gh_words(words)
        if rest[:2] == ["pr", "merge"]:
            if known.split or has_expansion(rest[2:], BODY_VALUE_FLAGS):
                return "a variable in this merge command hides which pull request it merges; write the number out"
            if has_glob([a for a in rest[2:] if not a.startswith("-")]):
                return "a glob or brace in this merge command hides which pull request it merges; write the number out"
            selector: str | None = merge_selector(rest[2:])
            if selector is None:
                return "this merge does not name a pull request the guard can read; use its number, as in `gh pr merge 12`"
            return gate_pr(selector, repo_flag(rest[2:]) or repo, cwd, match_head_pin(rest[2:]), rest[2:])
        if rest[:1] == ["api"]:
            return api_denial(rest, known, cwd, strict)
        return None
    if head == "git":
        sub, args, _ = git_subcommand(words)
        if git_alias_config(words):
            return "git -c alias.* and --config-env can hide a push or merge behind another name; run the command without them"
        if line_watched and sub is not None and sub not in GIT_BUILTINS:
            return f"git {sub} is not a git command the guard knows and may be an alias for push or merge; use the full command instead"
        if sub in RAW_PUSH:
            return RAW_PUSH_DENIAL
        if sub != "push":
            return None
        if has_expansion(args):
            return "a variable in this push hides where it goes; write the branch name out"
        if has_glob([a for a in args if not a.startswith("-")]):
            return "a glob or brace in this push hides where it goes; write the branch name out"
        return push_denial(args, cwd)
    return RAW_PUSH_DENIAL if head.startswith("git-") and head[4:] in ("push", *RAW_PUSH) else None


def merge_denial(payload: dict[str, Any], cwd: Path) -> str | None:
    tool_input: Any = payload.get("tool_input")
    if payload.get("tool_name") != "Bash" or not isinstance(tool_input, dict):
        return None
    command: str = unroll(heredoc_view(str(tool_input.get("command", ""))).text)  # a data heredoc's body is text, not commands
    if parse_failed(command):
        return ("this command names push or merge and has a quote the guard cannot match, so it cannot tell what runs. If the words are only "
                "text for a file, write the file with the Write tool, or with `cat > plain/path <<'EOF'` on its own line")
    reason: str | None = hidden_tool_denial(command)
    if reason is not None:
        return reason
    line_watched: bool = watched(command)
    strict: bool = handed_over(str(tool_input.get("command", "")))
    reason = moved_push_denial(command, cwd)
    if reason is not None:
        return reason
    lines: list[list[str]] = segments(command)
    if runs_text(command):
        paste(lines)
    for words in lines:
        if "$" in words[0] and line_watched:
            return "the command name is a variable on a line that names push or merge; write the command name out"
        reason = merge_bash_denial(words, cwd, line_watched, strict)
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
        named: bool = handed_over(command_of(payload)) or bool(re.search(r"send-pack|\bgh\b.*\bapi\b", command_of(payload), re.S))
        reason = f"the guard failed ({type(exc).__name__}) on a command that can push or merge" if named else None
    if reason is not None:
        print(deny_output(reason))
        if args.deny_exit_code:
            print(reason, file=sys.stderr)
        if args.mode == "merge":
            log_denial(cwd, LOG_NAME, reason, payload)
    return args.deny_exit_code if reason is not None else 0


if __name__ == "__main__":
    sys.exit(main())
