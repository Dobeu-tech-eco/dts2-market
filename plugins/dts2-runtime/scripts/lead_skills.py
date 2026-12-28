#!/usr/bin/env python3
"""Replicate the orchestrator's current dts2 plugin and skill list onto another agent.

Claude is the source. Codex reads its own plugin cache under ~/.codex, so a lead
switch used to leave it on an older dts2-harness install. `gaps` names agents that
lack the current plugin, marketplace repo, or skill names, with the exact plan a
sync would carry out. `sync` prints that plan and stops (exit 3); `sync --apply`
writes the snapshot into the agent's backend and turns the legacy plugin ids off.
It does not change Claude's own install.

A sync never deletes. A skill or plugin copy that differs is first moved to
`<agent root>/skills-archive/<name>` (`<name>-<stamp>` when that exists), one that
is the same is not written, and config.toml keeps a `.bak-<stamp>` copy. Links are
not followed out of a skills folder: such a skill is reported under `skipped`.

config.toml is edited key by key and the plan lists each key with its old and new
value. A plugin the user switched off stays off, and an existing marketplace source
stays. When the plugin cannot be installed, or config.toml cannot be edited safely,
config.toml and the manifest are left as they were and the result is `partial`.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import re
import shutil
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Final

try:
    import tomllib
except ImportError:  # Python 3.10: the line checks below are all there is
    tomllib = None  # type: ignore[assignment]

sys.path.insert(0, str(Path(__file__).resolve().parent))
import state_io  # noqa: E402

PLUGIN_ROOT: Final[Path] = Path(__file__).resolve().parent.parent
MARKETPLACE: Final[str] = "dts2-market"
SOURCE_AGENT: Final[str] = "claude"
OLD_MARKETPLACE: Final[str] = "dts2"  # held this plugin before 5.0; its `dt` is another plugin and is left alone
LEGACY_NAMES: Final[tuple[str, ...]] = ("dts2-harness",)  # `dts2` was an old name too, and is the current one again
SKIP_DIRS: Final[set[str]] = {"__pycache__", ".git", ".pytest_cache", "tests", "evals"}
AGENT_NAME: Final[str] = r"^[a-z0-9][a-z0-9-]{0,31}$"
ARCHIVE_DIR: Final[str] = "skills-archive"
OVERLAY: Final[str] = ".codex-plugin/plugin.json"
STAMP_FORMAT: Final[str] = "%Y%m%dT%H%M%SZ"
EXIT_NEEDS_APPLY: Final[int] = 3
TOML_KEY: Final[str] = r"""(?:[A-Za-z0-9_-]+|"(?:\\.|[^"\\])*"|'[^']*')"""
TOML_PATH: Final[str] = rf"{TOML_KEY}(?:\s*\.\s*{TOML_KEY})*"
TABLE_LINE: Final[re.Pattern[str]] = re.compile(rf"^\s*\[\s*({TOML_PATH})\s*\]\s*(?:#.*)?$")
ASSIGN_LINE: Final[re.Pattern[str]] = re.compile(rf"^\s*({TOML_PATH})\s*=[ \t]*")


def plugin_identity(plugin_root: Path) -> dict[str, Any]:
    meta: dict[str, Any] = json.loads((plugin_root / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    name: str = str(meta["name"])
    repo: str = str(meta.get("repository") or "")
    return {
        "name": name,
        "plugin": f"{name}@{MARKETPLACE}",
        "version": str(meta["version"]),
        "repo": repo,
        "source": github_source(repo),
        "skills": skill_names(plugin_root / "skills"),
    }


def github_source(repo: str) -> str:
    marker: str = "github.com/"
    if marker in repo:
        return repo.split(marker, 1)[1].strip("/")
    return repo


def skill_names(root: Path) -> list[str]:
    if not root.is_dir():
        return []
    names: list[str] = []
    for path in sorted(root.iterdir()):
        if path.is_dir() and (path / "SKILL.md").is_file():
            names.append(path.name)
    return names


def user_home_skills(home: Path) -> list[str]:
    """The user's skills that can be copied; one that links out of the folder is reported in the plan instead."""
    source: Path = home / ".claude" / "skills"
    return [name for name in skill_names(source) if source_problem(source / name, source) is None]


def agent_root(home: Path, agent: str) -> Path:
    if agent == "codex":
        override: str = os.environ.get("DTS2_CODEX_HOME", "")
        return Path(override) if override else home / ".codex"
    if agent == SOURCE_AGENT:
        return home / ".claude"
    return home / ".dts2" / "agent-plugins" / agent


def cache_dir(root: Path, name: str, version: str) -> Path:
    return root / "plugins" / "cache" / MARKETPLACE / name / version


def read_plugin_json(path: Path) -> dict[str, Any] | None:
    target: Path = path / ".claude-plugin" / "plugin.json"
    if not target.is_file():
        return None
    try:
        loaded: Any = json.loads(target.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
    return loaded if isinstance(loaded, dict) else None


def installed_copies(root: Path) -> list[dict[str, Any]]:
    cache: Path = root / "plugins" / "cache"
    found: list[dict[str, Any]] = []
    current: list[Path] = sorted((cache / MARKETPLACE).iterdir()) if (cache / MARKETPLACE).is_dir() else []
    for plugin_dir in (p for p in (*(cache / OLD_MARKETPLACE / name for name in LEGACY_NAMES), *current) if p.is_dir()):
        for version_dir in sorted(p for p in plugin_dir.iterdir() if p.is_dir()):
            meta: dict[str, Any] | None = read_plugin_json(version_dir)
            if meta is None:
                continue
            found.append({
                "folder": plugin_dir.name,
                "name": str(meta.get("name") or plugin_dir.name),
                "version": str(meta.get("version") or version_dir.name),
                "repo": str(meta.get("repository") or ""),
                "skills": skill_names(version_dir / "skills"),
                "path": version_dir,
            })
    return found


def current_copy(copies: list[dict[str, Any]], identity: dict[str, Any]) -> dict[str, Any] | None:
    matches: list[dict[str, Any]] = [c for c in copies if c["name"] == identity["name"] and c["version"] == identity["version"]]
    return matches[-1] if matches else None


def gap_for(agent: str, home: Path, identity: dict[str, Any], orchestrator_skills: list[str]) -> dict[str, Any] | None:
    if agent == SOURCE_AGENT:
        return None
    root: Path = agent_root(home, agent)
    copies: list[dict[str, Any]] = installed_copies(root)
    current: dict[str, Any] | None = current_copy(copies, identity)
    present: set[str] = set(current["skills"]) if current else set()
    present.update(skill_names(root / "skills"))
    missing: list[str] = [name for name in orchestrator_skills if name not in present]
    legacy: list[str] = sorted({c["name"] for c in copies if c["name"] in LEGACY_NAMES or c["folder"] in LEGACY_NAMES})
    if current is None:
        installed: str = ", ".join(f"{copy['name']} {copy['version']}" for copy in copies) or "not installed"
        reason = f"plugin is {installed}, not {identity['plugin']} {identity['version']}"
    elif current["repo"] and identity["repo"] and current["repo"] != identity["repo"]:
        reason = f"marketplace repo is {current['repo']}, not {identity['repo']}"
    elif missing:
        reason = "missing skills: " + ", ".join(missing)
    else:
        return None
    return {"agent": agent, "reason": reason, "missing_skills": missing, "legacy": legacy}


def orchestrator_skill_list(plugin_root: Path, home: Path) -> list[str]:
    identity: dict[str, Any] = plugin_identity(plugin_root)
    return list(dict.fromkeys([*identity["skills"], *user_home_skills(home)]))


def ignore_copy(_dir: str, names: list[str]) -> set[str]:
    return {name for name in names if name in SKIP_DIRS or name.endswith(".pyc")}


def source_problem(source: Path, folder: Path) -> str | None:
    """Why `source` must not be copied: it, or something in it, is a link that leaves `folder`."""
    limit: Path = folder.resolve()
    if not source.resolve().is_relative_to(limit):
        return f"{source} is a link out of {folder}"
    for base, dirs, files in os.walk(source):
        skipped: set[str] = ignore_copy(base, [*dirs, *files])
        dirs[:] = [name for name in dirs if name not in skipped]
        for name in [*dirs, *(name for name in files if name not in skipped)]:
            path: Path = Path(base) / name
            if path.is_symlink() and not (path.is_file() and path.resolve().is_relative_to(limit)):
                return f"{path} is a link that a copy would follow out of {folder}"
    return None


def dest_problem(dest: Path, root: Path) -> str | None:
    """Why `dest` must not be written: it is a link, or a folder between it and the agent's root is one."""
    if dest.is_symlink():
        return f"{dest} is a link; it was left as it is"
    if dest.parent.resolve() != root.resolve() / dest.parent.relative_to(root):
        return f"{dest.parent} is reached through a link; it was left as it is"
    return None


def contents(folder: Path, *, follow: bool) -> dict[str, bytes]:
    """Relative path to bytes for every file a copy would carry. An unfollowed link never equals a file."""
    found: dict[str, bytes] = {}
    for base, dirs, files in os.walk(folder):
        skipped: set[str] = ignore_copy(base, [*dirs, *files])
        links: list[str] = [name for name in dirs if (Path(base) / name).is_symlink()]
        dirs[:] = [name for name in dirs if name not in skipped]
        for name in [*links, *(name for name in files if name not in skipped)]:
            path: Path = Path(base) / name
            is_link: bool = path.is_symlink() and not follow
            found[path.relative_to(folder).as_posix()] = b"link\0" + os.fsencode(os.readlink(path)) if is_link else path.read_bytes()
    return found


def overlay_text(plugin_root: Path) -> str:
    return json.dumps({"name": str(plugin_identity(plugin_root)["name"])}) + "\n"


def action_for(wanted: dict[str, bytes], dest: Path) -> str:
    if not os.path.lexists(dest):
        return "add"
    return "keep" if dest.is_dir() and contents(dest, follow=False) == wanted else "replace"


def has_work(plan: dict[str, Any]) -> bool:
    return (plan["plugin"]["action"] in ("add", "replace") or bool(plan["add_skills"] or plan["replace_skills"])
            or plan["config"]["changes"])


def blocked_reason(plan: dict[str, Any]) -> str | None:
    """Why the agent cannot be switched over, so its config and manifest must stay as they are."""
    if plan["plugin"]["action"] == "skip":
        reasons: str = "; ".join(row["reason"] for row in plan["skipped"] if row["name"] == plan["plugin"]["name"])
        return f"the plugin was not installed: {reasons}"
    error: str | None = plan["config"].get("error")
    return f"config.toml was not changed: {error}" if error else None


def build_plan(agent: str, home: Path, plugin_root: Path) -> tuple[dict[str, Any], ConfigEdit]:
    """The one plan `gaps`, `sync` and `sync --apply` all use, from what is on disk now. Reads only."""
    identity: dict[str, Any] = plugin_identity(plugin_root)
    root: Path = agent_root(home, agent)
    source: Path = home / ".claude" / "skills"
    archive: Path = root / ARCHIVE_DIR
    archive_problem: str | None = dest_problem(archive / "x", root)
    adds: list[str] = []
    replaces: list[dict[str, str]] = []
    skipped: list[dict[str, str]] = []

    def decide(name: str, origin: Path, folder: Path, dest: Path, extra: dict[str, bytes]) -> str:
        problem: str | None = source_problem(origin, folder) or dest_problem(dest, root)
        action: str = "skip" if problem else action_for({**contents(origin, follow=True), **extra}, dest)
        if action == "replace" and archive_problem:
            problem, action = archive_problem, "skip"
        if problem:
            skipped.append({"name": name, "reason": problem})
        return action

    cached: Path = cache_dir(root, identity["name"], identity["version"])
    overlay: dict[str, bytes] = {OVERLAY: overlay_text(plugin_root).encode("utf-8")}
    plugin_action: str = decide(identity["plugin"], plugin_root, plugin_root, cached, overlay)
    for name in skill_names(source):
        dest: Path = root / "skills" / name
        action: str = decide(name, source / name, source, dest, {})
        if action == "add":
            adds.append(name)
        elif action == "replace":
            replaces.append({"name": name, "path": str(dest)})
    edit: ConfigEdit = config_change(root, identity)
    if plugin_action == "skip":
        edit = ConfigEdit(edit.path, edit.before, edit.before,
                          kept=["config.toml is left as it is, because the plugin cannot be installed"])
    config: dict[str, Any] = {"path": str(edit.path), "changes": edit.before != edit.after,
                              "changed": edit.changed, "kept": edit.kept}
    if edit.error:
        config["error"] = edit.error
    return {
        "agent": agent,
        "plugin": {"name": identity["plugin"], "version": identity["version"], "path": str(cached), "action": plugin_action},
        "add_skills": adds,
        "replace_skills": replaces,
        "archive": str(archive),
        "config": config,
        "skipped": skipped,
    }, edit


def plan_for(agent: str, home: Path, plugin_root: Path) -> dict[str, Any]:
    """Exactly what `sync --apply` does for this agent. Reads only."""
    return build_plan(agent, home, plugin_root)[0]


def stamp() -> str:
    return datetime.now(timezone.utc).strftime(STAMP_FORMAT)


def free_path(path: Path, suffix: str) -> Path:
    """`path`, or a stamped sibling when it is taken: an earlier archive or backup is never replaced."""
    target: Path = path
    counter: int = 0
    while os.path.lexists(target):
        target = path.with_name(f"{path.name}{suffix}{stamp()}" + (f"-{counter}" if counter else ""))
        counter += 1
    return target


def install(source: Path, dest: Path, root: Path, archive_name: str, overlay: str | None = None) -> dict[str, str] | None:
    """Copy `source` beside `dest`, move an existing `dest` to the archive, then swap the copy in."""
    root.mkdir(parents=True, exist_ok=True)
    staging: Path = Path(tempfile.mkdtemp(prefix=".dts2-sync-", dir=root))
    try:
        fresh: Path = staging / "new"
        shutil.copytree(source, fresh, ignore=ignore_copy)
        if overlay is not None:
            (fresh / OVERLAY).parent.mkdir(exist_ok=True)
            (fresh / OVERLAY).write_text(overlay, encoding="utf-8")
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not os.path.lexists(dest):
            os.rename(fresh, dest)
            return None
        kept: Path = free_path(root / ARCHIVE_DIR / archive_name, "-")
        kept.parent.mkdir(exist_ok=True)
        os.rename(dest, kept)
        try:
            os.rename(fresh, dest)
        except OSError:
            os.rename(kept, dest)
            raise
        return {"name": archive_name, "path": str(dest), "archived_to": str(kept)}
    finally:
        shutil.rmtree(staging, ignore_errors=True)


class ConfigError(ValueError):
    """config.toml cannot be edited without risking what is in it."""


@dataclass
class ConfigEdit:
    path: Path
    before: str
    after: str
    changed: list[dict[str, Any]] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)
    error: str | None = None
    newline: str = "\n"


@dataclass
class Layout:
    """Where each table header and each `key = value` statement is."""
    headers: list[tuple[int, tuple[str, ...]]] = field(default_factory=list)
    # line number, table, key path inside it, where the value starts, where the comment starts
    values: list[tuple[int, tuple[str, ...], tuple[str, ...], int, int]] = field(default_factory=list)


def key_path(text: str) -> tuple[str, ...]:
    return tuple(part[1:-1] if part[0] in "\"'" else part for part in re.findall(TOML_KEY, text))


def scan_line(line: str, quote_open: str, depth: int) -> tuple[str, int, int]:
    """(multi-line string still open, open brackets, where a comment starts) after one line."""
    index: int = 0
    while index < len(line):
        char: str = line[index]
        if quote_open:
            if char == "\\" and quote_open.startswith('"'):
                index += 2
            elif line.startswith(quote_open, index):
                index += len(quote_open)
                quote_open = ""
            else:
                index += 1
            continue
        if char == "#":
            return "", depth, index
        if char in "\"'":
            quote_open = char * 3 if line.startswith(char * 3, index) else char
            index += len(quote_open)
            continue
        depth += (char in "[{") - (char in "]}")
        index += 1
    return (quote_open if len(quote_open) == 3 else ""), depth, len(line)


def layout(lines: list[str]) -> Layout:
    found: Layout = Layout()
    table: tuple[str, ...] = ()
    quote_open: str = ""
    depth: int = 0
    for number, line in enumerate(lines):
        top: bool = not quote_open and depth == 0
        quote_open, depth, comment = scan_line(line, quote_open, depth)
        if not top or not line.strip() or line.lstrip().startswith("#"):
            continue
        header: re.Match[str] | None = TABLE_LINE.match(line)
        if header:
            table = key_path(header.group(1))
            found.headers.append((number, table))
            continue
        if line.lstrip().startswith("[["):
            name: str = line.strip().lstrip("[").split("]")[0]
            if key_path(name)[:1] in (("plugins",), ("marketplaces",)):
                raise ConfigError(f"line {number + 1} is an array of tables where a table is expected")
            table = ("[[]]",)
            found.headers.append((number, table))
            continue
        assign: re.Match[str] | None = ASSIGN_LINE.match(line)
        if not assign or assign.end() >= comment:
            raise ConfigError(f"line {number + 1} is not a table or a `key = value` line")
        found.values.append((number, table, key_path(assign.group(1)), assign.end(), comment))
    if quote_open or depth:
        raise ConfigError("a string or bracket is not closed")
    return found


def check_editable(found: Layout, tables: list[tuple[str, ...]]) -> None:
    """Each table to edit must be written as a `[table]`, or not at all."""
    headers: list[tuple[str, ...]] = [table for _, table in found.headers]
    for wanted in tables:
        if headers.count(wanted) > 1:
            raise ConfigError(f"[{'.'.join(wanted)}] appears twice")
        for number, table, key, _start, _comment in found.values:
            full: tuple[str, ...] = (*table, *key)
            inline: bool = full == wanted[: len(full)]
            dotted: bool = full[: len(wanted)] == wanted and table[: len(wanted)] != wanted
            if inline or dotted:
                raise ConfigError(f"line {number + 1} sets {'.'.join(wanted)} without its own [table]")


def quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def dotted_name(table: tuple[str, ...], key: str) -> str:
    return ".".join([*(part if re.fullmatch(r"[A-Za-z0-9_-]+", part) else quote(part) for part in table), key])


def current_values(lines: list[str], found: Layout, wanted: tuple[str, ...]) -> dict[str, tuple[int, int, str]]:
    """key to (line, value start, value text) for the plain keys of one table."""
    return {key[0]: (number, start, lines[number][start:comment].rstrip())
            for number, table, key, start, comment in found.values if table == wanted and len(key) == 1}


def parses_as_intended(before: str, after: str, edits: dict[tuple[str, ...], dict[str, str]]) -> None:
    """With tomllib: both texts parse, and the only difference is the keys meant to change."""
    if tomllib is None:
        return
    try:
        expected: dict[str, Any] = copy.deepcopy(tomllib.loads(before))
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"it is not valid TOML ({error})") from error
    try:
        result: dict[str, Any] = tomllib.loads(after)
        for table, values in edits.items():
            node: dict[str, Any] = expected
            for part in table:
                node = node.setdefault(part, {})
            for key, literal in values.items():
                node[key] = tomllib.loads(f"v = {literal}")["v"]
    except (tomllib.TOMLDecodeError, AttributeError, TypeError) as error:
        raise ConfigError(f"the edited text would not be valid TOML ({error})") from error
    if result != expected:
        raise ConfigError("the edit would change more than the keys listed")


def edit_config(text: str, identity: dict[str, Any]) -> tuple[str, list[dict[str, Any]], list[str]]:
    """(new text, changed keys, what was deliberately left). Every other line stays as it was."""
    lines: list[str] = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    found: Layout = layout(lines)
    plugin: tuple[str, ...] = ("plugins", str(identity["plugin"]))
    legacy: list[tuple[str, ...]] = [("plugins", name) for name in state_io.LEGACY_HARNESS_PLUGINS]
    market: tuple[str, ...] = ("marketplaces", MARKETPLACE)
    check_editable(found, [plugin, *legacy, market])
    wanted: dict[tuple[str, ...], dict[str, str]] = {}
    kept: list[str] = []
    if current_values(lines, found, plugin).get("enabled", (0, 0, ""))[2] == "false":
        kept.append(f"{identity['plugin']} is switched off and stays off; the older plugin ids are left as they are")
    else:
        wanted[plugin] = {"enabled": "true"}
        wanted.update({table: {"enabled": "false"} for table in legacy})
    if identity["source"]:
        have: dict[str, tuple[int, int, str]] = current_values(lines, found, market)
        source: dict[str, str] = {"source_type": quote("git"), "source": quote(str(identity["source"])), "ref": quote("main")}
        if "source" in have:
            if have["source"][2] != source["source"]:
                kept.append(f"[marketplaces.{MARKETPLACE}] keeps its own source {have['source'][2]}")
        else:
            wanted[market] = {key: value for key, value in source.items() if key not in have}

    changed: list[dict[str, Any]] = []
    edits: dict[tuple[str, ...], dict[str, str]] = {}
    inserts: dict[int, list[str]] = {}
    appended: list[str] = []
    for table, values in wanted.items():
        have = current_values(lines, found, table)
        missing: list[str] = []
        for key, literal in values.items():
            old: str | None = have[key][2] if key in have else None
            if old == literal:
                continue
            changed.append({"key": dotted_name(table, key), "old": old, "new": literal})
            edits.setdefault(table, {})[key] = literal
            if key in have:
                number, start, value = have[key]
                lines[number] = lines[number][:start] + literal + lines[number][start + len(value):]
            else:
                missing.append(f"{key} = {literal}")
        if not missing:
            continue
        header: int | None = next((number for number, name in found.headers if name == table), None)
        if header is not None:
            inserts[header] = missing
        else:
            gap: list[str] = [""] if (appended or lines) and (appended or lines)[-1] != "" else []
            leaf: str = quote(table[1]) if table[0] == "plugins" else table[1]
            appended += [*gap, f"[{table[0]}.{leaf}]", *missing]
    if not changed:
        return text, [], kept
    merged: list[str] = []
    for number, line in enumerate(lines):
        merged.append(line)
        merged.extend(inserts.get(number, []))
    after: str = "\n".join([*merged, *appended]) + "\n"
    parses_as_intended(text, after, edits)
    return after, changed, kept


def config_change(root: Path, identity: dict[str, Any]) -> ConfigEdit:
    """The real config file (a linked one is edited in place), its text now, and its text after a sync."""
    path: Path = (root / "config.toml").resolve()
    raw: str = ""
    try:
        if path.is_file():
            raw = path.read_bytes().decode("utf-8")
        newline: str = "\r\n" if "\r\n" in raw else "\n"
        before: str = raw.replace("\r\n", "\n")
        after, changed, kept = edit_config(before, identity)
    except (ConfigError, UnicodeDecodeError) as error:
        return ConfigEdit(path, raw, raw, error=str(error))
    return ConfigEdit(path, before, after, changed, kept, newline=newline)


def write_config(edit: ConfigEdit) -> Path | None:
    """Write the planned text atomically. Returns the backup of the old text, or None when there was nothing to back up."""
    if edit.before == edit.after:
        return None
    backup: Path | None = None
    if edit.path.is_file():
        backup = free_path(edit.path.with_name(f"{edit.path.name}.bak-{stamp()}"), "-")
        shutil.copy2(edit.path, backup)
    state_io.atomic_write(edit.path, edit.after, newline=edit.newline)
    return backup


def write_manifest(home: Path, agent: str, identity: dict[str, Any], skills: list[str]) -> None:
    payload: dict[str, Any] = {
        "agent": agent,
        "plugin": identity["plugin"],
        "version": identity["version"],
        "repo": identity["repo"],
        "skills": skills,
        "synced_from": SOURCE_AGENT,
    }
    state_io.atomic_write(home / ".dts2" / "lead-skills" / f"{agent}.json", json.dumps(payload, indent=2) + "\n")


def sync_agent(agent: str, home: Path, plugin_root: Path) -> dict[str, Any]:
    if agent == SOURCE_AGENT:
        return {"agent": agent, "updated": False, "reason": "orchestrator"}
    identity: dict[str, Any] = plugin_identity(plugin_root)
    root: Path = agent_root(home, agent)
    plan, edit = build_plan(agent, home, plugin_root)
    blocked: str | None = blocked_reason(plan)
    if blocked is None and not has_work(plan):
        return {"agent": agent, "updated": False, "reason": "already current", "skipped": plan["skipped"]}
    archived: list[dict[str, str] | None] = []
    if plan["plugin"]["action"] in ("add", "replace"):
        archived.append(install(plugin_root, Path(plan["plugin"]["path"]), root, f"{identity['name']}-{identity['version']}",
                                overlay_text(plugin_root)))
    for name in [*plan["add_skills"], *(row["name"] for row in plan["replace_skills"])]:
        archived.append(install(home / ".claude" / "skills" / name, root / "skills" / name, root, name))
    moved: list[dict[str, str]] = [row for row in archived if row]
    if blocked is not None:
        return {"agent": agent, "updated": False, "partial": True,
                "reason": f"{blocked}. config.toml and the manifest were left as they were",
                "archived": moved, "skipped": plan["skipped"]}
    backup: Path | None = write_config(edit)
    left_out: set[str] = {row["name"] for row in plan["skipped"]}
    skills: list[str] = [name for name in orchestrator_skill_list(plugin_root, home) if name not in left_out]
    write_manifest(home, agent, identity, skills)
    return {"agent": agent, "updated": True, "plugin": identity["plugin"], "version": identity["version"], "skills": skills,
            "archived": moved, "skipped": plan["skipped"], "kept": plan["config"]["kept"],
            "config_backup": str(backup) if backup else None}


def plan_summary(plan: dict[str, Any]) -> str:
    parts: list[str] = []
    if plan["plugin"]["action"] in ("add", "replace"):
        parts.append(f"{plan['plugin']['action']} the plugin copy")
    if plan["add_skills"]:
        parts.append("add skills " + ", ".join(plan["add_skills"]))
    if plan["replace_skills"]:
        parts.append("replace skills " + ", ".join(row["name"] for row in plan["replace_skills"]))
    if plan["config"]["changes"]:
        parts.append("edit config.toml")
    return "; ".join(parts) or str(blocked_reason(plan))


def valid_agent(name: str) -> bool:
    return re.fullmatch(AGENT_NAME, name) is not None


def parse_agents(text: str) -> list[str]:
    names: list[str] = [part.strip() for part in text.split(",") if part.strip()]
    bad: list[str] = [name for name in names if not valid_agent(name)]
    if bad or not names:
        raise SystemExit(f"agent names must be lowercase kebab-case, got {text!r}")
    return list(dict.fromkeys(names))


def main(argv: list[str] | None = None) -> int:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(description="Match an agent's skills to the orchestrator")
    parser.add_argument("command", choices=("gaps", "sync"))
    parser.add_argument("--agents", required=True, help="comma-separated agent names")
    parser.add_argument("--home", type=Path, default=Path.home())
    parser.add_argument("--plugin-root", type=Path, default=PLUGIN_ROOT)
    parser.add_argument("--apply", action="store_true", help="sync: make the changes (without it, only print the plan)")
    args: argparse.Namespace = parser.parse_args(argv)
    home: Path = args.home
    plugin_root: Path = args.plugin_root
    agents: list[str] = parse_agents(args.agents)
    identity: dict[str, Any] = plugin_identity(plugin_root)
    skills: list[str] = orchestrator_skill_list(plugin_root, home)
    behind: list[dict[str, Any]] = []
    for agent in agents:
        if agent == SOURCE_AGENT:
            continue
        plan: dict[str, Any] = plan_for(agent, home, plugin_root)
        row: dict[str, Any] | None = gap_for(agent, home, identity, skills)
        if row is None and (has_work(plan) or blocked_reason(plan)):
            row = {"agent": agent, "reason": plan_summary(plan), "missing_skills": [], "legacy": []}
        if row is not None:
            behind.append({**row, "plan": plan})
    if args.command == "gaps":
        json.dump({"orchestrator": {**identity, "skills": skills}, "behind": behind}, sys.stdout, indent=2)
        sys.stdout.write("\n")
        return 0
    if not args.apply:
        json.dump({"plan": [row["plan"] for row in behind], "applied": False,
                   "next": "nothing was written; show this plan, then run the same command with --apply"}, sys.stdout, indent=2)
        sys.stdout.write("\n")
        return EXIT_NEEDS_APPLY
    results: list[dict[str, Any]] = [sync_agent(agent, home, plugin_root) for agent in agents]
    json.dump({"updated": results}, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
