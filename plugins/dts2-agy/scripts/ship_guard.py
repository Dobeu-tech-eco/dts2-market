#!/usr/bin/env python3
"""Turn off Claude Code's built-in `/ship` in a repository, so the harness's own ship command is the only way to ship.

  check --repo DIR   print {"guarded", "reason", "path"} as JSON; exit 0 when guarded, 1 when not
  apply --repo DIR   merge {"skillOverrides": {"ship-local": "off"}} into DIR/.claude/settings.json; print JSON

Why: the built-in `/ship` (skill `ship-local`) commits and pushes on its own. Auto mode's check and `PreToolUse`
hooks do not run for that commit and push, so it would step around the policy gate, the receipt, the review and the
stack review. A `Bash(git push *)` deny rule is not used instead, because it would also stop the harness's own push.

`apply` merges: every other key in the file is kept, an existing `skillOverrides` map keeps its other entries, and a
file that is not a JSON object, or a `skillOverrides` that is not one, is left alone (exit 1). `apply` exits 1 too when
`.claude/settings.local.json` turns the built-in back on, because the repository is then still not guarded. The file is the committed project settings, so the guard
reaches cloud sessions that open the repository too.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Final

BUILTIN_SHIP_SKILL: Final[str] = "ship-local"
OFF: Final[str] = "off"
SETTINGS_REL: Final[tuple[str, str]] = (".claude", "settings.json")
LOCAL_SETTINGS_REL: Final[tuple[str, str]] = (".claude", "settings.local.json")
EXIT_OK: Final[int] = 0
EXIT_NOT_GUARDED: Final[int] = 1


def settings_path(repo: Path) -> Path:
    return repo.joinpath(*SETTINGS_REL)


def read_object(path: Path) -> dict[str, Any] | None:
    """The file's JSON object, {} when the file is missing, None when it cannot be read as an object."""
    if not path.exists():
        return {}
    try:
        data: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def override_of(data: dict[str, Any]) -> Any:
    overrides: Any = data.get("skillOverrides")
    return overrides.get(BUILTIN_SHIP_SKILL) if isinstance(overrides, dict) else None


def check(repo: Path) -> dict[str, Any]:
    path: Path = settings_path(repo)
    data: dict[str, Any] | None = read_object(path)
    if data is None:
        return {"guarded": False, "reason": f"{path} is not a JSON object", "path": str(path)}
    local: dict[str, Any] | None = read_object(repo.joinpath(*LOCAL_SETTINGS_REL))
    local_value: Any = override_of(local) if local else None
    if local_value is not None and local_value != OFF:
        return {"guarded": False, "reason": f"settings.local.json sets {BUILTIN_SHIP_SKILL} to {local_value!r}",
                "path": str(path)}
    if override_of(data) == OFF:
        return {"guarded": True, "reason": f"{BUILTIN_SHIP_SKILL} is off", "path": str(path)}
    return {"guarded": False, "reason": f"{BUILTIN_SHIP_SKILL} is not off in .claude/settings.json", "path": str(path)}


def apply(repo: Path) -> dict[str, Any]:
    path: Path = settings_path(repo)
    data: dict[str, Any] | None = read_object(path)
    if data is None:
        return {"changed": False, "error": f"{path} is not a JSON object; left unchanged", "path": str(path)}
    overrides: Any = data.get("skillOverrides")
    if overrides is not None and not isinstance(overrides, dict):
        return {"changed": False, "error": f"skillOverrides in {path} is not an object; left unchanged",
                "path": str(path)}
    changed: bool = override_of(data) != OFF
    if changed:
        merged: dict[str, Any] = {**data, "skillOverrides": {**(overrides or {}), BUILTIN_SHIP_SKILL: OFF}}
        write_atomic(path, json.dumps(merged, indent=2, ensure_ascii=False) + "\n")
    state: dict[str, Any] = check(repo)
    return {"changed": changed, "guarded": state["guarded"], "reason": state["reason"], "path": str(path)}


def write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp: Path = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("check", "apply"):
        child = sub.add_parser(name)
        child.add_argument("--repo", default=".", help="repository root (default: .)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    repo: Path = Path(args.repo).resolve()
    if args.cmd == "check":
        result: dict[str, Any] = check(repo)
        print(json.dumps(result))
        return EXIT_OK if result["guarded"] else EXIT_NOT_GUARDED
    result = apply(repo)
    print(json.dumps(result))
    return EXIT_OK if result.get("guarded") else EXIT_NOT_GUARDED


if __name__ == "__main__":
    sys.exit(main())
