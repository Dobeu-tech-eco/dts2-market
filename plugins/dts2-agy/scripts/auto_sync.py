#!/usr/bin/env python3
"""SessionStart auto-sync helper for the DH Antigravity plugin.

Safely fast-forwards the plugin's git checkout from GitHub (at most once per
SYNC_INTERVAL_SECONDS) so machines bootstrapped from the mirror stay current.
Always emits valid Antigravity protojson on stdout and exits 0 on every path.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

SYNC_INTERVAL_SECONDS = int(os.environ.get("DH_AUTO_SYNC_INTERVAL", "1800") or "1800")


def emit(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def find_git_root(start: Path) -> Path | None:
    cur = start.resolve()
    for candidate in (cur, *cur.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def get_stamp_file(git_root: Path) -> Path:
    data_dir = os.environ.get("PLUGIN_DATA", "").strip()
    base = Path(data_dir) if data_dir else (Path.home() / ".gemini" / "cache" / "dh-sync")
    base.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(str(git_root).encode("utf-8")).hexdigest()[:16]
    return base / f"last_sync_{digest}.txt"


def should_sync(stamp_file: Path) -> bool:
    if not stamp_file.exists():
        return True
    try:
        last = float(stamp_file.read_text(encoding="utf-8").strip())
        return (time.time() - last) >= SYNC_INTERVAL_SECONDS
    except (ValueError, OSError):
        return True


def run_git(git_root: Path, *args: str, timeout: int = 10) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(git_root), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=timeout,
        check=False,
    )


def main() -> int:
    try:
        if not sys.stdin.isatty():
            sys.stdin.read()
    except Exception:
        pass

    try:
        plugin_root = Path(os.environ.get("PLUGIN_ROOT") or Path(__file__).resolve().parent.parent)
        git_root = find_git_root(plugin_root)
        if git_root is None:
            emit({})
            return 0

        stamp_file = get_stamp_file(git_root)
        if not should_sync(stamp_file):
            emit({})
            return 0

        before = run_git(git_root, "rev-parse", "HEAD", timeout=5)
        old_sha = before.stdout.strip() if before.returncode == 0 else ""

        pull = run_git(git_root, "pull", "--ff-only", "--quiet", timeout=10)
        try:
            stamp_file.write_text(str(time.time()), encoding="utf-8")
        except OSError:
            pass

        if pull.returncode != 0:
            emit({})
            return 0

        after = run_git(git_root, "rev-parse", "HEAD", timeout=5)
        new_sha = after.stdout.strip() if after.returncode == 0 else ""

        if old_sha and new_sha and old_sha != new_sha:
            emit(
                {
                    "injectSteps": [
                        {
                            "systemMessage": {
                                "systemMessage": (
                                    f"DH Antigravity plugin auto-synced from GitHub "
                                    f"({old_sha[:7]} -> {new_sha[:7]})."
                                )
                            }
                        }
                    ]
                }
            )
            return 0
    except Exception:
        pass

    emit({})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
