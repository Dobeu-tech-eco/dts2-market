#!/usr/bin/env python3
"""Small helpers the hooks/*.sh scripts call, so no hook carries an inline program.

json-field KEY [--file PATH] [--or-empty]   print one top-level field of a JSON object (stdin or PATH); exit 1 on bad JSON
lessons-tail N                              scope-check --lessons JSON on stdin -> the last N lessons, one per line
open-items FILE N                           the last N `- ` bullets under the `## Open items` heading of FILE
open-action-items FILE N                    the first N open rows of an action-items table
stop-timeout HOOKS_JSON DEFAULT             the Stop hook timeout from hooks.json, DEFAULT when unreadable
block-reply                                 red-check output on stdin -> the Stop `decision: block` JSON
typed-prompt                                a UserPromptSubmit payload on stdin, printed back only when no part of it is machine text"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Final

ENCODING: Final[str] = "utf-8"
OPEN_HEADING: Final[str] = "## Open items"
SECTION: Final[str] = "## "
ROW_START: Final[re.Pattern[str]] = re.compile(r"^(open|done)")
BLOCK_TAIL_CHARS: Final[int] = 2000
BLOCK_REASON: Final[str] = "dts2-harness stop checks are red; fix before stopping:\n"
ROW_WINDOW: Final[int] = 3
# UserPromptSubmit also fires on turns nobody typed. Claude Code wraps those in one of these tags; `poll_event` is the `source`
# older versions set on code output. A hand-back or a message from another session can also open with a plain sentence.
MACHINE_TAG: Final[str] = (r"(?:<(?:task-notification|cross-session-message|webhook-payload|teammate-message|agent-message|"
                           r"routine-fire-payload|github-trigger-context)\b|\[SYSTEM NOTIFICATION\b|Another Claude session sent a message\b)")
MACHINE_ANYWHERE: Final[re.Pattern[str]] = re.compile(MACHINE_TAG)
MACHINE_START: Final[re.Pattern[str]] = re.compile(r"(?:\s*<system-reminder>.*?</system-reminder>)*\s*" + MACHINE_TAG, re.S)
MACHINE_SOURCES: Final[frozenset[str]] = frozenset({"poll_event"})
SETTINGS_FILE: Final[str] = ".claude/dts2-harness.local.md"
SAFETY_FIELDS: Final[frozenset[str]] = frozenset({"enabled", "merge_guard", "policy_gate"})
PRIVATE_MODE: Final[int] = 0o600
EXCLUDE_NOTE: Final[str] = "# dts2-harness: your own words and commands, kept on this machine"
PATTERN_CHARS: Final[re.Pattern[str]] = re.compile(r"([\\*?\[\] ])")  # what a gitignore line would not read as itself
GIT_TIMEOUT_S: Final[int] = 10
# These would make git answer about another repository, or read a pathspec with magic as a plain file name.
GIT_REPO_VARS: Final[frozenset[str]] = frozenset({"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_LITERAL_PATHSPECS"})


def git_root(cwd: Path) -> Path:
    """The folder at or above `cwd` that holds `.git` (a file in a worktree); `cwd` itself outside git."""
    start: Path = cwd.resolve()
    return next((folder for folder in (start, *start.parents) if (folder / ".git").exists()), start)


def opted_in(folder: Path) -> bool:
    """True when the harness was set up here. A bare `.harness` folder does not count. Same list as opted_in in lib-settings.sh."""
    if (folder / SETTINGS_FILE).exists():
        return True
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import state_io  # only here: most runs of this module never need it
    return any((folder / name).exists() for name in (state_io.CONFIG_REL, state_io.RUNS_REL))


def project_dir(cwd: Path) -> Path:
    """Where a hook reads settings, approvals and state: the git root when it opted in, else `cwd` as given."""
    root: Path = git_root(cwd)
    return root if opted_in(root) else cwd


def state_root(cwd: Path) -> Path | None:
    """Where a hook may create `.harness` files: the git root when it opted in, else nowhere."""
    root: Path = git_root(cwd)
    return root if opted_in(root) else None


def in_git(folder: Path) -> bool:
    return (git_root(folder) / ".git").exists()


def ask_git(folder: Path, *args: str) -> subprocess.CompletedProcess[str] | None:
    """One git question about `folder`, or None when git is missing or does not answer in time."""
    env: dict[str, str] = {k: v for k, v in os.environ.items() if k not in GIT_REPO_VARS}
    try:
        return subprocess.run(["git", *args], cwd=folder, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              errors="replace", timeout=GIT_TIMEOUT_S, check=False)
    except (OSError, subprocess.SubprocessError):
        return None


def git_tracks(folder: Path, name: str) -> bool:
    """True when the repo of `folder` tracks `name` in any letter case, and when git cannot say."""
    done = ask_git(folder, "ls-files", "--", f":(icase,literal){name}")
    return done is None or done.returncode != 0 or bool(done.stdout.strip())


def came_with_repo(folder: Path, name: str) -> bool:
    """True when `<folder>/<name>` (a file in `.claude`) belongs to a repository and not to the person at this machine: git
    tracks it, or its top folder is a link or has its own `.git` (a submodule, a nested clone). Outside git nothing does.
    Inside a repo where git cannot answer, it counts as the repo's."""
    top: Path = folder / Path(name).parts[0]
    if os.path.lexists(top / ".git"):
        return True
    return in_git(folder) and (top.is_symlink() or git_tracks(folder, name))


def settings_from_repo(folder: Path) -> bool:
    """True when the settings file of `folder` came with the repo (see came_with_repo). Same rule as settings_from_repo in
    lib-settings.sh."""
    return (folder / SETTINGS_FILE).is_file() and came_with_repo(folder, SETTINGS_FILE)


def owner_setting(folder: Path, field: str, default: str) -> str:
    """One field of the settings file in `folder` (a project root) that only the owner may set, such as an opt-in to something
    risky. A missing, empty or non-text value, and any value in a file that came with the repo, reads as `default`."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import miniyaml  # only here: most runs of this module never need it
    try:
        value: Any = miniyaml.parse_frontmatter((folder / SETTINGS_FILE).read_text(encoding=ENCODING)).get(field)
    except (OSError, UnicodeDecodeError):
        return default
    text: str = value.strip() if isinstance(value, str) else ""
    if not text or text == default or settings_from_repo(folder):
        return default
    return text


class NotIgnored(OSError):
    """A file with the person's own words in it would end up in git; the caller skips the write."""


def ignored(root: Path, names: list[str]) -> set[str]:
    """Those of `names` (relative to the git root `root`) that git ignores. A tracked file is never ignored."""
    done = ask_git(root, "-c", "core.quotePath=false", "check-ignore", "--", *names)
    if done is None or done.returncode not in (0, 1):
        raise NotIgnored("git cannot say whether it ignores " + ", ".join(names))
    return set(done.stdout.splitlines())


def keep_out_of_git(*paths: Path) -> None:
    """Make sure git ignores `paths` (files in one folder) before private text goes into them. What the repo does not ignore gets a
    line in `.git/info/exclude`, which is local and never committed. Raises NotIgnored, with no file made, when git tracks a path
    or the line cannot be added. Outside git there is nothing to do."""
    folder: Path = paths[0].parent.resolve()
    root: Path = git_root(folder)
    if not in_git(root):
        return
    names: list[str] = [(folder / path.name).relative_to(root).as_posix() for path in paths]
    missing: list[str] = [name for name in names if name not in ignored(root, names)]
    if not missing:
        return
    if any(git_tracks(root, name) for name in missing):
        raise NotIgnored(f"git tracks {', '.join(missing)}")
    where = ask_git(root, "rev-parse", "--git-path", "info/exclude")
    if where is None or where.returncode != 0:
        raise NotIgnored("git does not name its exclude file")
    exclude: Path = root / where.stdout.rstrip("\n")
    exclude.parent.mkdir(parents=True, exist_ok=True)
    old: str = exclude.read_text(encoding=ENCODING, errors="replace") if exclude.exists() else ""
    lines: list[str] = [*([] if EXCLUDE_NOTE in old else [EXCLUDE_NOTE]), *("/" + PATTERN_CHARS.sub(r"\\\1", name) for name in missing)]
    with exclude.open("a", encoding=ENCODING) as handle:
        handle.write(("\n" if old and not old.endswith("\n") else "") + "\n".join(lines) + "\n")
    if set(missing) - ignored(root, missing):
        raise NotIgnored(f"git does not ignore {', '.join(missing)}")


def make_private(path: Path) -> None:
    """Create `path` readable by the user only, or narrow it to that, before prompt or command text goes into it. Raises
    NotIgnored, and creates nothing, when git would not ignore it."""
    keep_out_of_git(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor: int = os.open(path, os.O_WRONLY | os.O_CREAT, PRIVATE_MODE)
    os.close(descriptor)
    if path.stat().st_mode & 0o077:
        path.chmod(PRIVATE_MODE)


def read_text(path: str) -> str:
    with open(path, encoding=ENCODING, errors="replace") as handle:
        return handle.read()


def machine_prompt(payload: Any, anywhere: bool = False) -> bool:
    """True when a UserPromptSubmit payload is a machine turn: its text starts with a machine tag (after any system reminder).
    `anywhere` is the strict form for approvals: a tag in any place makes the turn machine text."""
    if not isinstance(payload, dict):
        return False
    if payload.get("source") in MACHINE_SOURCES:
        return True
    prompt: Any = payload.get("prompt")
    if not isinstance(prompt, str):
        return False
    return (MACHINE_ANYWHERE.search(prompt) if anywhere else MACHINE_START.match(prompt)) is not None


def typed_prompt() -> int:
    raw: str = sys.stdin.read()
    if not machine_prompt(json.loads(raw), anywhere=True):
        sys.stdout.write(raw)
    return 0


def json_field(args: list[str]) -> int:
    path: str | None = None
    or_empty: bool = "--or-empty" in args
    positional: list[str] = [a for a in args if a != "--or-empty"]
    if "--file" in positional:
        index: int = positional.index("--file")
        path = positional[index + 1]
        del positional[index:index + 2]
    data: Any = json.loads(read_text(path) if path else sys.stdin.read())
    value: Any = data.get(positional[0], "")
    print("" if or_empty and not value else value)
    return 0


def lessons_tail(count: int) -> int:
    lessons: list[str] = json.load(sys.stdin)["lessons"][-count:]
    for line in lessons:
        print(line)
    return 0


def open_items(path: str, count: int) -> int:
    inside: bool = False
    bullets: list[str] = []
    for line in read_text(path).splitlines():
        if inside:
            if line.startswith(SECTION):
                inside = False
                continue
        elif line.startswith(OPEN_HEADING):
            inside = True
            continue
        if inside and line.startswith("- "):
            bullets.append(line)
    for line in bullets[-count:]:
        print(line)
    return 0


def row_is_open(line: str) -> bool:
    fields: list[str] = line.split("|")
    if len(fields) <= ROW_WINDOW:
        return False
    for index in range(len(fields) - 2, len(fields) - ROW_WINDOW - 2, -1):
        if index < 1:
            break
        cell: str = fields[index].strip(" \t")
        if ROW_START.match(cell):
            return cell.startswith("open")
    return False


def open_action_items(path: str, count: int) -> int:
    shown: int = 0
    for line in read_text(path).splitlines():
        if shown >= count:
            break
        if row_is_open(line):
            print(line)
            shown += 1
    return 0


def stop_timeout(path: str, default: str) -> int:
    try:
        value: Any = json.loads(read_text(path))["hooks"]["Stop"][0]["hooks"][0]["timeout"]
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        value = default
    print(value)
    return 0


def block_reply() -> int:
    print(json.dumps({"decision": "block", "reason": BLOCK_REASON + sys.stdin.read()[-BLOCK_TAIL_CHARS:]}))
    return 0


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__, file=sys.stderr)
        return 2
    verb, rest = argv[0], argv[1:]
    try:
        if verb == "json-field":
            return json_field(rest)
        if verb == "lessons-tail":
            return lessons_tail(int(rest[0]))
        if verb == "open-items":
            return open_items(rest[0], int(rest[1]))
        if verb == "open-action-items":
            return open_action_items(rest[0], int(rest[1]))
        if verb == "stop-timeout":
            return stop_timeout(rest[0], rest[1])
        if verb == "block-reply":
            return block_reply()
        if verb == "typed-prompt":
            return typed_prompt()
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError):
        return 1
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
