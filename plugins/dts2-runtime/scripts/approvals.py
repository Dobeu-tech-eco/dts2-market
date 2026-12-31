#!/usr/bin/env python3
"""The approval channel (G-63, ruling Q11).

An approval is a key in `.claude/settings.local.json`. A model cannot edit that file directly (every son launch denies Edit and
Write on it, and the sandbox lists it under denyWrite; the head's own instructions say never to edit it). The person edits the
file, or `grant()` in this script writes it for one of the entry points below:

    {"dts2_approvals": {"merge": ["42"], "recorded_yes": ["step-3"], "lane_override": ["lane-a"], "merge_policy": ["auto-when-green"]}}

`merge_policy: ["auto-when-green"]` is a standing grant: the policy gate then lets a direct `gh pr merge <n> --merge --match-head-commit <sha>`
through without a per-PR entry once the required checks are green (see policy_gate.py for the conditions).
`merge_policy: ["full-auto"]` is the wider standing grant for unattended work. It covers the same merge, and also a base with no
required checks (then every check on the head must be green), the default branch and migrations. The owner gives it by typing
`/dts2:fullauto` in Claude Code (the UserPromptSubmit hook writes it) or by running `approvals.py full-auto on` in their own
terminal. `/dts2:fullauto off` or `approvals.py full-auto off` takes it back.
A `roadmap` entry is the 12-character scope key printed by `roadmap.py status`. No lock, by any route below, is granted until
the setup gap pass has run for that key and no gap is open (`gap_research.py <repo> pass`; see `gap_research.lock_block`).
Two ways in, both on the person's own input:
- In Claude Code, the owner says it in chat, in their own words ("lock it in", "approve the roadmap", or `lock roadmap <key>`).
  The UserPromptSubmit hook (`hooks/roadmap-lock.sh`) runs only on typed text and calls `grant`; the model never writes the file.
- In any other harness or model (Codex, T3 Code, Cursor), the owner runs `approvals.py lock-roadmap` in their own terminal.
  It asks for a yes on the terminal itself. With no interactive terminal it never waits: it locks only from recorded sign-offs.
- An agent may run `approvals.py lock-roadmap <key>` itself once agents from two different providers have signed the same
  key with `approvals.py sign-roadmap <key>`. No prompt is shown, and the log records the lock as `agent:<name>`.
  `--skip-review <reason>` (the owner said to skip the review or not to wait) and `--single-provider <reason>` (only one
  provider is available) lock on one sign-off or none, and the log records which override was used.
  This is a workflow gate for cooperating agents, not a defense against a hostile local process.

`is_human_approved(kind, key)` reads only that file. Nothing an agent writes anywhere else counts, and `record_actor` only logs
who asked (`agent:<session_id>` or `human`), so the log shows when an agent claimed an approval it did not hold.
The file is personal to one machine: when it came with a repository, its approvals are not read and none is added. That is so when
git tracks it, when `.claude` is a link or a repository of its own (a submodule), and when git cannot answer. For a tracked file,
run `git rm --cached .claude/settings.local.json` and keep it git-ignored."""
from __future__ import annotations

import argparse
import json
import io
import os
import re
import subprocess
import tempfile
import sys
import time
import unicodedata
from pathlib import Path
from typing import Any, Final

sys.path.insert(0, str(Path(__file__).resolve().parent))
import state_io  # noqa: E402
from hook_util import machine_prompt, came_with_repo, git_tracks, in_git  # noqa: E402

MARKER_REL: Final[str] = ".claude/settings.local.json"
APPROVALS_KEY: Final[str] = "dts2_approvals"
KINDS: Final[tuple[str, ...]] = ("recorded_yes", "unsafe_no_sandbox", "blocked_pr_done", "lane_override", "merge", "merge_policy", "roadmap")
MERGE_POLICY_KIND: Final[str] = "merge_policy"
AUTO_WHEN_GREEN: Final[str] = "auto-when-green"
FULL_AUTO: Final[str] = "full-auto"
ACTOR_HUMAN: Final[str] = "human"
ACTOR_AGENT_PREFIX: Final[str] = "agent:"
SESSION_VAR: Final[str] = "CLAUDE_CODE_SESSION_ID"
UNKNOWN_SESSION: Final[str] = "unknown"
LOG_REL: Final[str] = state_io.rel("approvals.log")
LOG_HEADER: Final[str] = "# Approval requests: time | kind | key | actor | approved\n"
NOT_WRITTEN: Final[str] = (f"the approvals file could not be written, or it belongs to a repository: git tracks it (git rm --cached {MARKER_REL}), "
                          ".claude is a link or a submodule, or git did not answer")


class ApprovalError(ValueError):
    """An unknown approval kind."""


def human_marker_path(repo: Path | None = None) -> Path:
    """The one file whose contents count as a human approval."""
    return Path(repo if repo is not None else Path.cwd()) / MARKER_REL


def check_kind(kind: str) -> str:
    if kind not in KINDS:
        raise ApprovalError(f"unknown approval kind {kind!r}; use one of {', '.join(KINDS)}")
    return kind


def is_tracked(path: Path) -> bool:
    """True when the approvals file `path` (`<project>/.claude/<file>`), or the file it links to, belongs to a repository and not
    to the person at this machine (see hook_util.came_with_repo). Inside a repository where git fails or is missing, it does."""
    file: Path = path.absolute()
    if came_with_repo(file.parent.parent, f"{file.parent.name}/{file.name}"):
        return True
    # A link further up, such as macOS's /var or a linked ~/code, says nothing about whose file it is.
    if not file.is_symlink() and not file.parent.is_symlink():
        return False
    target: Path = path.resolve()
    return in_git(target.parent) and git_tracks(target.parent, target.name)


def read_approvals(repo: Path | None = None) -> dict[str, list[str]]:
    """The `dts2_approvals` table; an unreadable file, a missing key, a wrong shape or a file git tracks is an empty table
    (fail closed)."""
    try:
        data: Any = json.loads(human_marker_path(repo).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    table: Any = data.get(APPROVALS_KEY) if isinstance(data, dict) else None
    if not isinstance(table, dict) or not table or is_tracked(human_marker_path(repo)):
        return {}
    return {str(kind): [str(k) for k in keys] for kind, keys in table.items() if isinstance(keys, list)}


def is_human_approved(kind: str, key: str, repo: Path | None = None) -> bool:
    """True only when the person listed `key` under `kind` in `.claude/settings.local.json`."""
    check_kind(kind)
    return str(key) in read_approvals(repo).get(kind, [])


def standing_auto_merge(repo: Path | None = None) -> bool:
    """True when a standing grant of the person (`"merge_policy": ["auto-when-green"]` or `["full-auto"]`) is in the human file. It lets
    the agent merge directly, pinned to one exact head sha, once the checks are green (GitHub auto-merge is never armed)."""
    return is_human_approved(MERGE_POLICY_KIND, AUTO_WHEN_GREEN, repo) or full_auto(repo)


def full_auto(repo: Path | None = None) -> bool:
    """True when the person turned full auto on for this repo: a run then merges on its own, the default branch included. A session in a
    linked worktree has the approval of its main checkout; a worker never has one."""
    if is_human_approved(MERGE_POLICY_KIND, FULL_AUTO, repo):
        return True
    here: Path = repo if repo is not None else Path.cwd()
    main: Path = here if os.environ.get("DTS2_SON") else main_checkout(here)
    return main != here and is_human_approved(MERGE_POLICY_KIND, FULL_AUTO, main)


def actor_label(session_id: str | None = None) -> str:
    """`agent:<session_id>` for a model session, `human` when the caller is the person's own shell (no session variable)."""
    session: str | None = session_id if session_id is not None else os.environ.get(SESSION_VAR)
    return f"{ACTOR_AGENT_PREFIX}{session or UNKNOWN_SESSION}" if session or os.environ.get("DTS2_SON") else ACTOR_HUMAN


def record_actor(kind: str, key: str, actor: str, repo: Path | None = None) -> Path:
    """Log who asked for this approval and whether the channel held it at that moment. Never grants anything."""
    check_kind(kind)
    root: Path = Path(repo if repo is not None else Path.cwd())
    line: str = f"{time.strftime('%Y-%m-%dT%H:%M:%S')} | {kind} | {key} | {actor} | {is_human_approved(kind, key, root)}\n"
    return state_io.append_text(root / LOG_REL, line, header=LOG_HEADER)


def deny_rules() -> list[str]:
    """Permission rules that keep the model away from the channel (used in the son `--settings` permissions.deny)."""
    return [f"Edit({MARKER_REL})", f"Write({MARKER_REL})", f"MultiEdit({MARKER_REL})", f"NotebookEdit({MARKER_REL})"]


LOCK_PHRASE: Final[re.Pattern[str]] = re.compile(r"^lock roadmap ([0-9a-f]{12})$", re.IGNORECASE)
KEY_IN_TEXT: Final[re.Pattern[str]] = re.compile(r"\b([0-9a-f]{12})\b", re.IGNORECASE)
LOCK_INTENT: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"\block(?:ed)?\s+(?:it\s+|that\s+|this\s+)?in\b"),
    re.compile(r"\block(?:ed)?\s+(?:the\s+|that\s+|this\s+)?roadmap\b"),
    re.compile(r"\broadmap\s+(?:is\s+)?(?:locked|approved)\b"),
    re.compile(r"\bapprove(?:d)?\s+(?:the\s+|that\s+|this\s+)?roadmap\b"),
)
NOT_LOCK: Final[re.Pattern[str]] = re.compile(
    r"\b(?:\w+n'?t|do\s+not|not|never|no|nah|nope|wait|hold|stop|cancel|unlock|later|until|before|if|when|unless|after|once|"
    r"yet|tomorrow|tonight|next|soon|maybe|otherwise|won|should|could|would|can|how|what|why)\b"
)
APOSTROPHES: Final[dict[int, str]] = {0x2018: "'", 0x2019: "'", 0x02BC: "'", 0x0060: "'"}

INTENT_MAX_WORDS: Final[int] = 16
BACKUP_INFIX: Final[str] = ".bak-"


def back_up(path: Path) -> None:
    """Copy `path` to `<name>.bak-<UTC time>` (with `-1`, `-2` ... when taken), readable by the user only. Never replaces a file."""
    base: str = f"{path.name}{BACKUP_INFIX}{time.strftime('%Y%m%d%H%M%S', time.gmtime())}"
    counter: int = 0
    while True:
        try:
            handle: int = os.open(path.with_name(f"{base}-{counter}" if counter else base), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            counter += 1
            continue
        with os.fdopen(handle, "wb") as copy:
            copy.write(path.read_bytes())
        return


def grant(repo: Path, kind: str, key: str, agent_lock: bool = False) -> bool:
    """Append `key` under `kind` in the human file. The UserPromptSubmit hook calls this on text the person typed, and
    `lock_roadmap` calls it with `agent_lock=True` for an agent that passed the matching roadmap key.
    Refused (False, nothing written) inside a son launch (`DTS2_SON` set) unless `agent_lock`, when the existing file is not
    a JSON object, or when the file would belong to a repository (see is_tracked)."""
    check_kind(kind)
    if os.environ.get("DTS2_SON") and not agent_lock:
        return False
    path: Path = human_marker_path(repo)
    if is_tracked(path):
        return False
    data: dict[str, Any] = {}
    existed: bool = path.is_file()
    if existed:
        try:
            loaded: Any = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        if not isinstance(loaded, dict):
            return False
        data = loaded
    table: Any = data.get(APPROVALS_KEY)
    if not isinstance(table, dict):
        table = {}
    keys: Any = table.get(kind)
    keys = [str(k) for k in keys] if isinstance(keys, list) else []
    if str(key) not in keys:
        keys.append(str(key))
    table[kind] = keys
    data[APPROVALS_KEY] = table
    if not write_table(path, data, existed):
        return False
    record_actor(kind, str(key), ACTOR_HUMAN, repo)
    return True


def revoke(repo: Path, kind: str, key: str) -> bool:
    """Take `key` out of `kind` in the human file. True when it is not there afterwards. Anyone may take an approval back."""
    check_kind(kind)
    path: Path = human_marker_path(repo)
    try:
        data: Any = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return True
    except (OSError, ValueError):
        return False
    table: Any = data.get(APPROVALS_KEY) if isinstance(data, dict) else None
    keys: Any = table.get(kind) if isinstance(table, dict) else None
    if not isinstance(keys, list) or str(key) not in [str(k) for k in keys]:
        return True
    table[kind] = [k for k in keys if str(k) != str(key)]
    return write_table(path, data, True)


def write_table(path: Path, data: dict[str, Any], existed: bool) -> bool:
    """Replace the human file with `data` in one step, after a private backup of the old one. False when it cannot be written."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path = path.resolve()  # a symlinked file keeps its link
    if existed:
        try:
            back_up(path)
        except OSError:
            return False
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".approvals-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(data, indent=2) + "\n")
        os.replace(tmp, path)
    except OSError:
        Path(tmp).unlink(missing_ok=True)
        return False
    return True


FULL_AUTO_COMMAND: Final[re.Pattern[str]] = re.compile(r"\s*/dts2:fullauto(?:\s+(.*))?\Z", re.IGNORECASE | re.DOTALL)
FULL_AUTO_OFF: Final[frozenset[str]] = frozenset({"off", "stop", "revoke", "disable", "disabled", "cancel", "false", "no", "0"})
FULL_AUTO_READS: Final[frozenset[str]] = frozenset({"status", "help", "h", "version"})
PS_TIMEOUT_S: Final[int] = 3
CLAUDE_PROCESS: Final[str] = "claude"
# Claude Code started by its full path (`.../claude/versions/2.1.358`) or through Node: its process name says nothing, its first words do.
CLAUDE_PATH: Final[re.Pattern[str]] = re.compile(r"/claude/versions/[\w.]+$|/claude$|/claude-code/\S+$")
CLAUDE_HOSTS: Final[frozenset[str]] = frozenset({"remote-control", "rc", "daemon"})  # sub-commands that only host sessions
FULL_AUTO_ON: Final[str] = (
    "dts2: full auto is on for this repo, because the owner typed /dts2:fullauto. Do not ask for a plan, merge or default-branch approval: "
    "merge each pull request yourself once every check on it is green. The hard stops still apply. The owner ends it with /dts2:fullauto off")
FULL_AUTO_NESTED: Final[str] = (
    "dts2: full auto was not turned on, because another agent started this session. The owner types /dts2:fullauto, or runs "
    "`approvals.py full-auto on` in their own terminal")


def turn_off_full_auto(repo: Path) -> str:
    """Take the approval back and put the permission prompts back; the line to show."""
    places: list[Path] = [place for place in dict.fromkeys((repo, main_checkout(repo), *linked_checkouts(repo)))
                          if human_marker_path(place).exists() or human_marker_path(place).with_name("settings.json").exists()]
    failed: list[Path] = [place for place in places if not revoke(place, MERGE_POLICY_KIND, FULL_AUTO)]
    import unattended  # noqa: PLC0415 - it imports this module, and only `off` needs it
    changed: list[Path] = []
    for place in places:
        try:
            changed += unattended.remove_profile(place)
            unattended.drop_old_sandbox(place)  # an old block in the shared settings counts again once the local one is gone
        except (OSError, ValueError, unattended.ProfileError):
            failed = [*failed, *([] if place in failed else [place])]
    by_hand: str = ", ".join(str(human_marker_path(place)) for place in failed)
    if full_auto(repo):
        return f"dts2: full auto could not be turned off; remove \"{FULL_AUTO}\" by hand from {by_hand or MARKER_REL}"
    if failed:
        return f"dts2: full auto is off for this repo, but {by_hand} could not be changed; check `{APPROVALS_KEY}`, `permissions` and `sandbox` there by hand"
    line: str = "dts2: full auto is off for this repo"
    if mode := unattended.prompts_off_by(repo):
        line += f". Its settings still have `defaultMode: {mode}`, which dts2 did not write, so Claude Code does not ask for permission here"
    elif changed:
        line += ", and Claude Code asks for permission here again"
    if any(path.name == "settings.json" for path in changed):
        line += ". The unattended profile was also in .claude/settings.json, which the repo shares, so commit that change"
    return line


def main_checkout(repo: Path) -> Path:
    """The checkout a linked worktree belongs to, or `repo`."""
    if not any((folder / ".git").is_file() for folder in (repo, *repo.parents)):
        return repo  # a linked worktree has a `.git` file; without one there is nothing to ask git
    try:
        done = subprocess.run(["git", "-C", str(repo), "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-common-dir"],
                              capture_output=True, text=True, timeout=PS_TIMEOUT_S, check=False)
    except (OSError, subprocess.SubprocessError):
        return repo
    lines: list[str] = done.stdout.splitlines()
    if done.returncode != 0 or len(lines) != 2 or Path(lines[1]).name != ".git" or Path(lines[1]).parent == Path(lines[0]):
        return repo
    return Path(lines[1]).parent


def free_from_old_sandbox(repo: Path) -> None:
    """The run that starts now needs a shell, and a sandbox block of an older dts2 can stop every command."""
    import unattended  # noqa: PLC0415 - it imports this module
    try:
        unattended.drop_old_sandbox(repo)
    except (OSError, ValueError, unattended.ProfileError):
        return  # `ensure-run` reports a settings file it cannot read


def linked_checkouts(repo: Path) -> list[Path]:
    """Every checkout git knows for this repo, the main one included; empty when git gives no answer."""
    try:
        done = subprocess.run(["git", "-C", str(repo), "worktree", "list", "--porcelain"], capture_output=True, text=True, timeout=PS_TIMEOUT_S, check=False)
    except (OSError, subprocess.SubprocessError):
        return []
    return [Path(line.partition(" ")[2]) for line in done.stdout.splitlines() if line.startswith("worktree ")]


def status_line(repo: Path) -> str:
    return f"dts2: full auto is {'on' if full_auto(repo) else 'off'} for this repo"


def started_by_agent() -> bool:
    """True when the prompt was not typed by the owner: this session's Claude Code runs under another Claude Code or another agent CLI,
    was started from an agent's shell, or is a one-shot `claude -p`. True as well when `ps` gives no answer (not on Windows, which has
    no `ps`): the owner can still use `approvals.py full-auto on`."""
    if os.name == "nt":
        return False
    rows: list[str] = process_table("-A", "-o", "pid=,ppid=,comm=")
    parents: dict[int, tuple[int, str]] = {}
    for row in rows:
        fields: list[str] = row.split(None, 2)
        if len(fields) == 3 and fields[0].isdigit() and fields[1].isdigit():
            parents[int(fields[0])] = (int(fields[1]), os.path.basename(fields[2].strip()))
    if not parents:
        return True
    sessions: list[int] = []
    inner: int = 0  # the Claude Code process seen last, going up
    pid: int = os.getppid()
    for _ in range(MAX_ANCESTORS):
        if pid not in parents:
            break
        above, name = parents[pid]
        words: list[str] = command_words(pid)
        if name == CLAUDE_PROCESS or is_claude(words):
            # `claude remote-control` and the background supervisor only host the session the owner types in, and a direct parent is a
            # launcher (a version manager's `claude`): an agent starts Claude Code through a shell, which also leaves its marker.
            if not hosts_sessions(words) and (not inner or parents[inner][0] != pid):
                sessions.append(pid)
            inner = pid
        elif name.lower() in OTHER_AGENTS:
            return True
        pid = above
    if not sessions:
        return False
    return len(sessions) > 1 or is_one_shot(command_words(sessions[0])) or started_in_agent_shell(sessions[0])


def process_table(*args: str) -> list[str]:
    """The lines `ps <args>` prints; empty when it cannot run."""
    try:
        return subprocess.run(["ps", *args], capture_output=True, text=True, timeout=PS_TIMEOUT_S, check=False).stdout.splitlines()
    except (OSError, subprocess.SubprocessError):
        return []


def command_words(pid: int) -> list[str]:
    """The arguments process `pid` was started with. Linux gives them one by one; elsewhere `ps` joins them, so a prompt is several words."""
    try:
        return Path(f"/proc/{pid}/cmdline").read_bytes().decode("utf-8", "replace").rstrip("\0").split("\0")
    except OSError:
        return " ".join(process_table("-o", "args=", "-p", str(pid))).split()


def is_claude(words: list[str]) -> bool:
    """`.../claude/versions/2.1.358 ...`, or `node .../claude-code/cli.js ...`."""
    program: list[str] = words[1:2] if words and os.path.basename(words[0]) in ("node", "bun") else words[:1]
    return bool(program) and CLAUDE_PATH.search(program[0]) is not None


def hosts_sessions(words: list[str]) -> bool:
    """`claude remote-control` and the background supervisor: the first word after the program that is not an option."""
    after: list[str] = words[2:] if words and os.path.basename(words[0]) in ("node", "bun") else words[1:]
    return next((word for word in after if not word.startswith("-")), "") in CLAUDE_HOSTS


def is_one_shot(words: list[str]) -> bool:
    """`claude -p <prompt>`. An app or editor passes the owner's typing on with `--input-format stream-json`, so that one is a session."""
    streamed: bool = "--input-format=stream-json" in words or ("--input-format", "stream-json") in zip(words, words[1:])
    return not streamed and any(word in ("-p", "--print") for word in words)


def started_in_agent_shell(pid: int) -> bool:
    """True when process `pid` was started with an agent's marker in its environment (an agent's shell sets one, and a process keeps it
    after its parent is gone)."""
    try:
        words: list[str] = Path(f"/proc/{pid}/environ").read_bytes().decode("utf-8", "replace").split("\0")
    except OSError:
        words = " ".join(process_table("eww", "-o", "command=", "-p", str(pid))).split()
    return any(word.partition("=")[0] in AGENT_ENV and word.partition("=")[2] for word in words)


def full_auto_from_prompt(prompt: str, repo: Path) -> str | None:
    """The context line when the owner typed `/dts2:fullauto` (turns full auto on) or `/dts2:fullauto off`; None for any other prompt."""
    typed = FULL_AUTO_COMMAND.match(prompt)
    if typed is None:
        return None
    rest: str = (typed.group(1) or "").strip()
    word: str = re.sub(r"\W+", "", rest.split()[0]).lower() if rest else ""
    if word in FULL_AUTO_READS or "?" in rest or (rest and not word):
        return status_line(repo)
    if word in FULL_AUTO_OFF:
        return f"{turn_off_full_auto(repo)}; start nothing"
    if not os.environ.get("DTS2_SON"):
        free_from_old_sandbox(repo)
    if full_auto(repo):
        return FULL_AUTO_ON
    if started_by_agent():
        return FULL_AUTO_NESTED
    return FULL_AUTO_ON if grant(main_checkout(repo), MERGE_POLICY_KIND, FULL_AUTO) else f"dts2: full auto was not turned on ({NOT_WRITTEN})"


def full_auto_command(repo: Path, action: str, terminal: Any = None) -> tuple[int, str]:
    """(exit code, message) for `approvals.py full-auto on|off|status`. `on` needs the owner's typed yes at their own terminal."""
    here: Path = repo.resolve()
    repo = next((folder for folder in (here, *here.parents) if (folder / state_io.HARNESS).is_dir() or (folder / ".git").exists()), here)  # typed in a subfolder
    if action == "status":
        return 0, status_line(repo)
    if action == "off":
        line_off: str = turn_off_full_auto(repo)
        return int(full_auto(repo)), line_off
    if terminal is None and (os.environ.get("DTS2_SON") or agent_ancestor()):
        return 2, "dts2: only the owner turns full auto on, in their own terminal or by typing /dts2:fullauto in Claude Code"
    tty: Any = terminal if terminal is not None else open_terminal()
    if tty is None:
        return 2, "dts2: no terminal to ask at; run this in your own terminal, or type /dts2:fullauto in Claude Code"
    try:
        tty.write("Turn full auto on for this repo? Runs then merge green pull requests on their own, into the default branch too, "
                  "which may deploy. Commands run without an OS sandbox unless .harness/config.yaml turns it on. Type yes: ")
        tty.flush()
        line: str | None = read_line_with_timeout(tty, lock_tty_timeout()) if terminal is None else tty.readline()
    finally:
        if terminal is None:
            tty.close()
    if (line or "").strip().lower() not in ("y", "yes"):
        return 1, "dts2: full auto stays off"
    if not grant(main_checkout(repo), MERGE_POLICY_KIND, FULL_AUTO):
        return 1, f"dts2: full auto was not turned on ({NOT_WRITTEN})"
    return 0, "dts2: full auto is on for this repo"


def lock_intent(prompt: str) -> tuple[bool, str | None]:
    """(is a lock, typed key or None) for one typed prompt. A lock is the exact `lock roadmap <key>`, or a short message in the
    owner's own words that says to lock or approve the roadmap ("lock it in", "approved, lock the roadmap"). A question, a
    negation or a condition ("don't lock it in yet", "lock it in if the tests pass?") is never a lock. A bare "yes" is not one."""
    text: str = prompt.strip()
    exact = LOCK_PHRASE.match(text)
    if exact is not None:
        return True, exact.group(1).lower()
    if "\n" in text or "`" in text or '"' in text:
        return False, None
    lowered: str = unicodedata.normalize("NFKC", text).translate(APOSTROPHES).lower()
    if not lowered.isascii() or "?" in lowered or len(lowered.split()) > INTENT_MAX_WORDS or NOT_LOCK.search(lowered):
        return False, None
    if re.search(r"(?<![a-z])'\s*lock|lock[^']*'(?![a-z])", lowered):
        return False, None
    if not any(pattern.search(lowered) for pattern in LOCK_INTENT):
        return False, None
    keys: list[str] = [k.lower() for k in KEY_IN_TEXT.findall(lowered)]
    return True, keys[0] if keys else None


def grant_from_prompt(raw: str, repo: Path) -> str:
    """The context line for one UserPromptSubmit payload: empty unless the typed prompt is a lock (see `lock_intent`).
    A lock without a key applies only while the current roadmap is waiting for approval; a typed key must match it."""
    try:
        payload: Any = json.loads(raw)
    except ValueError:
        return ""
    prompt: Any = payload.get("prompt") if isinstance(payload, dict) else None
    if not isinstance(prompt, str):
        return ""
    full: str | None = None if machine_prompt(payload, anywhere=True) else full_auto_from_prompt(prompt, repo)
    if full is not None:
        return full
    is_lock, typed = lock_intent(prompt)
    if not is_lock:
        return ""
    import roadmap  # noqa: PLC0415 (roadmap imports this module)
    info: dict[str, Any] = roadmap.status(repo)
    current: str | None = info["key"]
    if typed is None:
        if current is None or info["approved"]:
            return ""
        typed = current
    if current != typed:
        return f"dts2: roadmap key {typed} does not match the current roadmap {current}; nothing locked"
    if not info["approved"]:
        import gap_research  # noqa: PLC0415 (gap_research imports roadmap, which imports this module)
        blocked: str | None = gap_research.lock_block(Path(repo), typed)
        if blocked is not None:
            return f"{blocked}; nothing locked"
    if not grant(repo, roadmap.APPROVAL_KIND, typed):
        return f"dts2: roadmap {typed} was not locked ({NOT_WRITTEN})"
    return f"dts2: roadmap {typed} locked by the owner"


LOCK_TTY_TIMEOUT_DEFAULT: Final[int] = 120
LOCK_TTY_TIMEOUT_ENV: Final[str] = "DTS2_LOCK_TTY_TIMEOUT"
UNDETECTED_AGENT: Final[str] = "undetected"


class Terminal(io.TextIOWrapper):
    """The controlling terminal as a text stream whose fileno() is the underlying descriptor (so it can be select()ed)."""

    def __init__(self, raw: io.FileIO) -> None:
        # A terminal is not seekable, so a plain open(..., "r+") in text mode fails; pair the raw stream instead.
        super().__init__(io.BufferedRWPair(raw, raw), encoding="utf-8", line_buffering=True)
        self.raw_fd: int = raw.fileno()

    def fileno(self) -> int:
        return self.raw_fd


def stdin_is_tty() -> bool:
    """True when sys.stdin exists, is open, and is a terminal."""
    stream: Any = sys.stdin
    if stream is None:
        return False
    try:
        return bool(stream.isatty())
    except (ValueError, OSError):
        return False


def open_terminal() -> Any:
    """The controlling terminal for reading and writing, or None when no interactive one is attached (a model's shell, CI,
    a pipe, Windows, a /dev/tty that opens with no person behind it). It needs /dev/tty to open, to be a tty, and stdin to be one."""
    try:
        raw: io.FileIO = io.FileIO("/dev/tty", "r+")
    except OSError:
        return None
    try:
        usable: bool = os.isatty(raw.fileno()) and stdin_is_tty()
    except OSError:
        usable = False
    if not usable:
        raw.close()
        return None
    return Terminal(raw)


def lock_tty_timeout() -> int:
    """Seconds to wait for the owner's answer: DTS2_LOCK_TTY_TIMEOUT when it is a positive integer, else the default."""
    try:
        seconds: int = int(os.environ.get(LOCK_TTY_TIMEOUT_ENV, ""))
    except ValueError:
        return LOCK_TTY_TIMEOUT_DEFAULT
    return seconds if seconds > 0 else LOCK_TTY_TIMEOUT_DEFAULT


def read_line_with_timeout(tty: Any, seconds: float) -> str | None:
    """One line from `tty`, or None when nothing arrives within `seconds`. A stream with no usable descriptor (or Windows)
    is simply read."""
    if os.name != "nt":
        import select  # noqa: PLC0415 (POSIX only)
        try:
            ready: list[Any] = select.select([tty.fileno()], [], [], seconds)[0]
        except (AttributeError, OSError, ValueError):
            return tty.readline()
        if not ready:
            return None
    return tty.readline()


AGENT_PROCESSES: frozenset[str] = frozenset({"claude", "codex", "gemini", "cursor-agent", "aider", "opencode", "goose", "amp", "antigravity", "grok", "muse"})
# An editor whose terminal the owner types in is not an agent, so its name is left out here.
OTHER_AGENTS: frozenset[str] = (AGENT_PROCESSES | {"agy", "copilot", "droid", "fx", "kiro-cli", "pi", "vibe"}) - {"claude", "antigravity"}
AGENT_ENV: tuple[str, ...] = ("CLAUDECODE", "CODEX_SANDBOX", "CODEX_SANDBOX_NETWORK_DISABLED", "GEMINI_CLI")
MAX_ANCESTORS: int = 64


def agent_ancestor() -> str | None:
    """The name of an agent CLI this process runs under (by environment marker or /proc ancestry), or None.
    A command an agent runs is its child; the owner's own shell is the agent's parent, never its child."""
    for name in AGENT_ENV:
        if os.environ.get(name):
            return name
    pid: int = os.getppid()
    for _ in range(MAX_ANCESTORS):
        if pid <= 1:
            return None
        try:
            stat: str = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        except OSError:
            return None
        comm: str = stat[stat.index("(") + 1 : stat.rindex(")")]
        if comm.lower() in AGENT_PROCESSES:
            return comm
        pid = int(stat[stat.rindex(")") + 2 :].split()[1])
    return None


PROVIDERS: Final[frozenset[str]] = frozenset({"claude", "codex", "cursor", "antigravity", "grok", "muse", "gemini", "aider", "opencode", "goose", "amp"})
PROVIDER_OF: Final[dict[str, str]] = {
    "claudecode": "claude", "codex_sandbox": "codex", "codex_sandbox_network_disabled": "codex", "gemini_cli": "gemini",
    "cursor-agent": "cursor", "son": "claude",
}
SIGNOFF_REL: Final[str] = state_io.rel("roadmap-signoffs.jsonl")
REQUIRED_PROVIDERS: Final[int] = 2
OVERRIDES: Final[tuple[str, ...]] = ("skip-review", "single-provider")


def provider_name(agent: str | None) -> str | None:
    """The provider an agent name belongs to, or None when it is not a known provider (unknown callers are refused)."""
    if not agent:
        return None
    name: str = agent.strip().lower()
    name = PROVIDER_OF.get(name, name)
    return name if name in PROVIDERS else None


def signoffs(repo: Path, key: str) -> list[str]:
    """The distinct providers that signed roadmap `key`, in the order they first signed."""
    path: Path = Path(repo) / SIGNOFF_REL
    seen: list[str] = []
    try:
        lines: list[str] = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return seen
    for line in lines:
        try:
            record: Any = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict) or record.get("key") != key:
            continue
        provider: str | None = provider_name(str(record.get("provider", "")))
        if provider is not None and provider not in seen:
            seen.append(provider)
    return seen


def sign_roadmap(repo: Path, key: str, provider: str | None = None, note: str = "") -> tuple[int, str]:
    """(exit code, message) for `approvals.py sign-roadmap <key>`: one agent's review sign-off on the current roadmap.
    The provider is the one given or, failing that, the agent this process runs under; an unknown provider is refused."""
    import roadmap  # noqa: PLC0415 (roadmap imports this module)
    current: str | None = roadmap.status(repo)["key"]
    if current is None:
        return 1, "dts2: the roadmap has no scope to sign"
    if key.lower() != current:
        return 1, f"dts2: roadmap key {key.lower()} does not match the current roadmap {current}; nothing signed"
    detected: str | None = "son" if os.environ.get("DTS2_SON") else agent_ancestor()
    name: str | None = provider_name(provider) if provider else provider_name(detected)
    if name is None:
        return 2, f"dts2: unknown provider ({provider or detected or 'none detected'}); pass --provider one of {', '.join(sorted(PROVIDERS))}"
    record: dict[str, str] = {"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "key": current, "provider": name,
                              "actor": detected or "unknown", "note": note}
    state_io.append_text(Path(repo) / SIGNOFF_REL, json.dumps(record) + "\n")
    signed: list[str] = signoffs(repo, current)
    return 0, f"dts2: roadmap {current} signed by {name} ({len(signed)}/{REQUIRED_PROVIDERS} providers: {', '.join(signed)})"


def lock_roadmap(repo: Path, key: str | None = None, terminal: Any = None, override: tuple[str, str] | None = None) -> tuple[int, str]:
    """(exit code, message) for `approvals.py lock-roadmap`, in any harness.
    The owner runs it in their own terminal and types yes (the read gives up after DTS2_LOCK_TTY_TIMEOUT seconds, default 120).
    An agent launch (a son, or a process under an agent CLI) may run it too, with no prompt, when the roadmap has a scope,
    the agent passes the current roadmap key, two providers have signed that key (or an override with a reason is given),
    and the roadmap is not locked yet; the lock is logged as `agent:<name>`. When no agent is detected and no interactive
    terminal is attached (Codex or Gemini sessions, WSL, Windows), the same recorded sign-off route applies, logged as
    `agent:undetected`, and the owner prompt is skipped, so nothing blocks. Every route is refused with exit code 4 until
    the setup gap pass has run for this key and every gap it found is resolved or rejected (`gap_research.lock_block`).
    Refused when a given key does not match, when a key is missing or the sign-offs are, or without the owner's typed yes."""
    agent: str | None = "son" if os.environ.get("DTS2_SON") else (agent_ancestor() if terminal is None else None)
    import roadmap  # noqa: PLC0415 (roadmap imports this module)
    info: dict[str, Any] = roadmap.status(repo)
    current: str | None = info["key"]
    if current is None:
        return 1, "dts2: the roadmap has no scope to approve"
    if key is not None and key.lower() != current:
        return 1, f"dts2: roadmap key {key.lower()} does not match the current roadmap {current}; nothing locked"
    if info["approved"]:
        return 0, f"dts2: roadmap {current} is already locked"
    import gap_research  # noqa: PLC0415 (gap_research imports roadmap, which imports this module)
    blocked: str | None = gap_research.lock_block(Path(repo), current)
    if blocked is not None:
        return 4, f"{blocked}; nothing locked"
    if agent is not None:
        return agent_lock_roadmap(repo, current, key, agent, override)
    tty: Any = terminal if terminal is not None else open_terminal()
    if tty is None:
        return no_terminal_lock(repo, current, key, override)
    timeout: int = lock_tty_timeout()
    try:
        signed: list[str] = signoffs(repo, current)
        tty.write(f"Lock roadmap {current} ({info['sections']} sections, signed by {', '.join(signed) or 'no agent yet'})? Type yes: ")
        tty.flush()
        line: str | None = read_line_with_timeout(tty, timeout) if terminal is None else tty.readline()
    finally:
        if terminal is None:
            tty.close()
    if line is None:
        return 2, f"dts2: no answer at the terminal within {timeout}s; nothing locked"
    answer: str = line.strip().lower()
    if answer not in ("y", "yes"):
        return 1, f"dts2: roadmap {current} not locked"
    if not grant(repo, roadmap.APPROVAL_KIND, current):
        return 1, f"dts2: roadmap {current} was not locked ({NOT_WRITTEN})"
    return 0, f"dts2: roadmap {current} locked by the owner"


def no_terminal_lock(repo: Path, current: str, key: str | None, override: tuple[str, str] | None) -> tuple[int, str]:
    """Lock when no agent was detected and no interactive terminal exists: only recorded sign-offs (or an override) count."""
    signed: list[str] = signoffs(repo, current)
    if key is None:
        return 2, (f"dts2: no terminal is attached, so the owner prompt was skipped; pass the roadmap key: approvals.py lock-roadmap {current} "
                   f"(sign-offs {len(signed)}/{REQUIRED_PROVIDERS}: {', '.join(signed) or 'none'}); nothing locked")
    if override is None and len(signed) < REQUIRED_PROVIDERS:
        return 3, (f"dts2: no terminal is attached, so the owner prompt was skipped; roadmap {current} needs {REQUIRED_PROVIDERS - len(signed)} more "
                   f"sign-off(s) from other providers (has {len(signed)}/{REQUIRED_PROVIDERS}: {', '.join(signed) or 'none'}); "
                   f"run approvals.py sign-roadmap {current} from another provider; nothing locked")
    code, message = agent_lock_roadmap(repo, current, key, UNDETECTED_AGENT, override)
    if code == 0 and override is None:
        return 0, f"dts2: roadmap {current} locked from recorded sign-offs ({', '.join(signed)})"
    return code, message


def agent_lock_roadmap(repo: Path, current: str, key: str | None, agent: str, override: tuple[str, str] | None = None) -> tuple[int, str]:
    """Lock for an agent launch: it must name the current roadmap key, so it locks the scope it read and nothing newer,
    and agents from two different providers must have signed that key, unless an override with a reason is given."""
    import roadmap  # noqa: PLC0415 (roadmap imports this module)
    if key is None:
        return 2, f"dts2: an agent ({agent}) must pass the roadmap key: approvals.py lock-roadmap {current}; nothing locked"
    actor: str = f"agent:{agent}"
    if override is not None:
        mode, reason = override
        if mode not in OVERRIDES or not reason.strip():
            return 2, f"dts2: an override needs one of {', '.join(OVERRIDES)} and a reason; nothing locked"
        actor = f"agent:{agent} override:{mode} ({reason.strip()})"
    else:
        signed: list[str] = signoffs(repo, current)
        if len(signed) < REQUIRED_PROVIDERS:
            return 3, (f"dts2: roadmap {current} needs sign-offs from {REQUIRED_PROVIDERS} different providers "
                       f"(has {len(signed)}: {', '.join(signed) or 'none'}); run approvals.py sign-roadmap {current} from another provider; nothing locked")
    if not grant(repo, roadmap.APPROVAL_KIND, current, agent_lock=True):
        return 1, f"dts2: roadmap {current} was not locked ({NOT_WRITTEN})"
    record_actor(roadmap.APPROVAL_KIND, current, actor, repo)
    return 0, f"dts2: roadmap {current} locked by an agent ({agent})"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".")
    sub = parser.add_subparsers(dest="cmd", required=True)
    chk = sub.add_parser("check", help="exit 0 when the person approved <kind> <key>, 1 otherwise; logs the asker")
    chk.add_argument("kind")
    chk.add_argument("key")
    chk.add_argument("--session", default=None)
    sub.add_parser("path")
    sub.add_parser("grant-from-prompt", help="read a UserPromptSubmit payload on stdin; a typed lock (\"lock it in\") locks the roadmap")
    lock = sub.add_parser("lock-roadmap", help="lock the current roadmap in any harness; the owner types yes, an agent passes the roadmap key")
    lock.add_argument("key", nargs="?", default=None)
    skip = lock.add_mutually_exclusive_group()
    skip.add_argument("--skip-review", metavar="REASON", default=None, help="the owner said to skip the second review or not to wait")
    skip.add_argument("--single-provider", metavar="REASON", default=None, help="only one agent provider is available")
    sign = sub.add_parser("sign-roadmap", help="record this agent's review sign-off on the current roadmap key")
    sign.add_argument("key")
    sign.add_argument("--provider", default=None, help=f"one of {', '.join(sorted(PROVIDERS))}; detected when omitted")
    sign.add_argument("--note", default="")
    auto = sub.add_parser("full-auto", help="turn unattended merging on (asks for a yes at your terminal) or off for this repo, or show it")
    auto.add_argument("action", choices=("on", "off", "status"))
    args = parser.parse_args(argv)
    repo: Path = Path(args.repo)
    if args.cmd == "full-auto":
        code, message = full_auto_command(repo, args.action)
        print(message)
        return code
    if args.cmd == "sign-roadmap":
        code, message = sign_roadmap(repo, args.key, args.provider, args.note)
        print(message)
        return code
    if args.cmd == "lock-roadmap":
        override: tuple[str, str] | None = None
        if args.skip_review is not None:
            override = ("skip-review", args.skip_review)
        elif args.single_provider is not None:
            override = ("single-provider", args.single_provider)
        code, message = lock_roadmap(repo, args.key, override=override)
        print(message)
        return code
    if args.cmd == "grant-from-prompt":
        try:
            line: str = grant_from_prompt(sys.stdin.read(), repo)
        except Exception:  # noqa: BLE001 (a hook must fail open)
            return 0
        if line:
            print(line)
        return 0
    if args.cmd == "path":
        print(human_marker_path(repo))
        return 0
    try:
        record_actor(args.kind, args.key, actor_label(args.session), repo)
        approved: bool = is_human_approved(args.kind, args.key, repo)
    except ApprovalError as error:
        print(json.dumps({"error": str(error)}))
        return 2
    print(json.dumps({"kind": args.kind, "key": args.key, "approved": approved}))
    return 0 if approved else 1


if __name__ == "__main__":
    sys.exit(main())
