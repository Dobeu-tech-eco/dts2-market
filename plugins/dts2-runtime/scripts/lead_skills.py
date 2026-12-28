#!/usr/bin/env python3
"""Replicate the orchestrator's current dt plugin and skill list onto another agent.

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
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Final

sys.path.insert(0, str(Path(__file__).resolve().parent))
import state_io  # noqa: E402

PLUGIN_ROOT: Final[Path] = Path(__file__).resolve().parent.parent
MARKETPLACE: Final[str] = "dts2"
SOURCE_AGENT: Final[str] = "claude"
LEGACY_NAMES: Final[tuple[str, ...]] = tuple(
    plugin_id.split("@", 1)[0] for plugin_id in state_io.LEGACY_HARNESS_PLUGINS
)
SKIP_DIRS: Final[set[str]] = {"__pycache__", ".git", ".pytest_cache", "tests", "evals"}
AGENT_NAME: Final[str] = r"^[a-z0-9][a-z0-9-]{0,31}$"
ARCHIVE_DIR: Final[str] = "skills-archive"
OVERLAY: Final[str] = ".codex-plugin/plugin.json"
STAMP_FORMAT: Final[str] = "%Y%m%dT%H%M%SZ"
EXIT_NEEDS_APPLY: Final[int] = 3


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
    base: Path = root / "plugins" / "cache" / MARKETPLACE
    found: list[dict[str, Any]] = []
    if not base.is_dir():
        return found
    for plugin_dir in sorted(p for p in base.iterdir() if p.is_dir()):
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


def config_change(root: Path, identity: dict[str, Any]) -> tuple[Path, str, str]:
    """The real config file (a linked one is edited in place), its text now, and its text after a sync."""
    path: Path = (root / "config.toml").resolve()
    before: str = path.read_text(encoding="utf-8") if path.is_file() else ""
    return path, before, config_text(before, identity)


def plan_for(agent: str, home: Path, plugin_root: Path) -> dict[str, Any]:
    """Exactly what `sync --apply` does for this agent. Reads only."""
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
    config, before, after = config_change(root, identity)
    return {
        "agent": agent,
        "plugin": {"name": identity["plugin"], "version": identity["version"], "path": str(cached), "action": plugin_action},
        "add_skills": adds,
        "replace_skills": replaces,
        "archive": str(archive),
        "config": {"path": str(config), "changes": before != after},
        "skipped": skipped,
    }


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


def upsert_table(text: str, header: str, values: dict[str, str]) -> str:
    """Set these keys in one table. Every other line, in this table and outside it, stays as it was."""
    lines: list[str] = text.splitlines()
    start: int | None = None
    end: int = len(lines)
    for index, line in enumerate(lines):
        if line.strip() == header:
            start = index
            for follow in range(index + 1, len(lines)):
                if lines[follow].startswith("["):
                    end = follow
                    break
            break
    if start is None:
        addition: list[str] = ([] if not lines or lines[-1] == "" else [""]) + [header, *(f"{key} = {value}" for key, value in values.items())]
        merged: list[str] = [*lines, *addition]
    else:
        left: dict[str, str] = dict(values)
        body: list[str] = []
        for line in lines[start + 1:end]:
            key: str = line.split("=", 1)[0].strip()
            body.append(f"{key} = {left.pop(key)}" if key in left else line)
        merged = [*lines[: start + 1], *(f"{key} = {value}" for key, value in left.items()), *body, *lines[end:]]
    rendered: str = "\n".join(merged)
    return rendered + ("\n" if rendered else "")


def quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def config_text(text: str, identity: dict[str, Any]) -> str:
    text = upsert_table(text, f'[plugins."{identity["plugin"]}"]', {"enabled": "true"})
    for legacy in state_io.LEGACY_HARNESS_PLUGINS:
        text = upsert_table(text, f'[plugins."{legacy}"]', {"enabled": "false"})
    if identity["source"]:
        text = upsert_table(text, f"[marketplaces.{MARKETPLACE}]", {
            "source_type": quote("git"),
            "source": quote(str(identity["source"])),
            "ref": quote("main"),
        })
    return text


def write_config(root: Path, identity: dict[str, Any]) -> Path | None:
    """Edit config.toml atomically. Returns the backup of the old text, or None when there was nothing to back up."""
    path, before, after = config_change(root, identity)
    if before == after:
        return None
    backup: Path | None = None
    if path.is_file():
        backup = free_path(path.with_name(f"{path.name}.bak-{stamp()}"), "-")
        shutil.copy2(path, backup)
    state_io.atomic_write(path, after)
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
    skills: list[str] = orchestrator_skill_list(plugin_root, home)
    before: dict[str, Any] | None = gap_for(agent, home, identity, skills)
    root: Path = agent_root(home, agent)
    if before is None and cache_dir(root, identity["name"], identity["version"]).is_dir():
        return {"agent": agent, "updated": False, "reason": "already current"}
    plan: dict[str, Any] = plan_for(agent, home, plugin_root)
    archived: list[dict[str, str] | None] = []
    if plan["plugin"]["action"] in ("add", "replace"):
        archived.append(install(plugin_root, Path(plan["plugin"]["path"]), root, f"{identity['name']}-{identity['version']}",
                                overlay_text(plugin_root)))
    for name in [*plan["add_skills"], *(row["name"] for row in plan["replace_skills"])]:
        archived.append(install(home / ".claude" / "skills" / name, root / "skills" / name, root, name))
    backup: Path | None = write_config(root, identity)
    left_out: set[str] = {row["name"] for row in plan["skipped"]}
    skills = [name for name in skills if name not in left_out]
    write_manifest(home, agent, identity, skills)
    return {"agent": agent, "updated": True, "plugin": identity["plugin"], "version": identity["version"], "skills": skills,
            "archived": [row for row in archived if row], "skipped": plan["skipped"],
            "config_backup": str(backup) if backup else None}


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
        row: dict[str, Any] | None = gap_for(agent, home, identity, skills)
        if row is not None:
            behind.append({**row, "plan": plan_for(agent, home, plugin_root)})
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
