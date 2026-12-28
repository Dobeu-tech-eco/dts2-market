"""Hooks end before starting python when the answer cannot matter, and only then."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import unittest
from pathlib import Path
from typing import Any, Final

from helpers import PLUGIN_ROOT, make_tmp_home

sys.path.insert(0, str(PLUGIN_ROOT / "scripts"))
import policy_gate  # noqa: E402

PLAIN: Final[tuple[str, ...]] = ("npm test -- --watch=false", "ls -la src", "python3 -m pytest -q tests/test_x.py", "make build")
JUDGED: Final[tuple[str, ...]] = ("git status", "/usr/bin/git push -f", "gh pr view 5", "env", "sudo env", "npx vercel deploy", "echo a; ls", "ls $HOME",
                                  "echo 'a b'", "x\\y", "pnpm dlx wrangler deploy", "printenv", "ls\nenv", "echo é")


class EarlyExitTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp: Path = make_tmp_home().resolve()
        self.repo: Path = self.tmp / "repo"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=self.repo, check=True)
        fake: Path = self.tmp / "bin" / "python3"
        fake.parent.mkdir()
        fake.write_text('#!/bin/sh\necho "$*" >> "$PY_LOG"\n', encoding="utf-8")
        fake.chmod(0o755)

    def python_runs(self, hook: str, payload: dict[str, Any] | str, cwd: Path | None = None, *args: str, **env: str) -> int:
        log: Path = self.tmp / "py.log"
        log.unlink(missing_ok=True)
        clean: dict[str, str] = {k: v for k, v in os.environ.items() if not k.startswith(("DTS2_", "CLAUDE"))}
        body: str = payload if isinstance(payload, str) else json.dumps(payload)
        subprocess.run(["bash", str(PLUGIN_ROOT / "hooks" / hook), *args], input=body, capture_output=True, text=True, check=False, cwd=cwd or self.repo,
                       env={**clean, "HOME": str(self.tmp), "PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}", "PY_LOG": str(log),
                            "CLAUDE_PLUGIN_ROOT": str(PLUGIN_ROOT), **env})
        return len(log.read_text(encoding="utf-8").splitlines()) if log.exists() else 0

    def test_the_policy_gate_skips_only_plain_commands_without_a_policy_tool(self) -> None:
        for command in PLAIN:
            self.assertEqual(self.python_runs("policy-gate.sh", {"tool_name": "Bash", "tool_input": {"command": command}}), 0, command)
            self.assertIsNone(policy_gate.decide({"tool_name": "Bash", "tool_input": {"command": command}}, self.repo), command)
        for command in JUDGED:
            self.assertEqual(self.python_runs("policy-gate.sh", {"tool_name": "Bash", "tool_input": {"command": command}}), 1, command)

    def test_the_policy_gate_always_judges_an_agent_and_an_odd_payload(self) -> None:
        body: dict[str, Any] = {"tool_name": "Bash", "tool_input": {"command": "ls"}}
        self.assertEqual(self.python_runs("policy-gate.sh", body, DTS2_AGENT="dts2:builder"), 1)
        self.assertEqual(self.python_runs("policy-gate.sh", '{"tool_name": "Bash", "tool_input": {"command": "ls", "command": "env"}}'), 1)
        self.assertEqual(self.python_runs("policy-gate.sh", {**body, "tool_input": {"command": "env", "description": '"command": "ls"'}}), 1)
        self.assertEqual(self.python_runs("policy-gate.sh", "not json"), 1)

    def test_every_policy_command_is_one_the_shell_filter_looks_for(self) -> None:
        text: str = (PLUGIN_ROOT / "hooks" / "policy-gate.sh").read_text(encoding="utf-8")
        found = re.search(r"^POLICY_WORDS='\((.*)\)'$", text, re.M)
        assert found is not None
        words: list[str] = found.group(1).split("|")
        policy: dict[str, Any] = policy_gate.load_policy()
        rules: list[dict[str, Any]] = [rule for table in ("deny", "require_approval", "scanner_required") for rule in policy[table]]
        names: set[str] = {name for rule in rules for name in (*rule.get("cmd", []), *rule.get("bare_cmd", []))}
        for name in names | set(policy_gate.POLICY_TOOLS) | set(policy_gate.ALIASES):
            self.assertTrue(any(word in name for word in words), name)

    def test_telemetry_and_the_context_guard_need_a_repo_that_was_set_up(self) -> None:
        body: dict[str, Any] = {"session_id": "s1", "cwd": str(self.repo), "tool_name": "Edit", "tool_input": {}}
        self.assertEqual(self.python_runs("agent-telemetry.sh", body, None, "post-tool-use"), 0)
        self.assertEqual(self.python_runs("context-guard.sh", body), 0)
        (self.repo / ".harness" / "runs").mkdir(parents=True)
        self.assertEqual(self.python_runs("agent-telemetry.sh", body, None, "post-tool-use"), 1)
        self.assertEqual(self.python_runs("context-guard.sh", body), 1)

    def test_the_context_guard_still_runs_for_a_son_a_worktree_and_a_workspace_member(self) -> None:
        body: dict[str, Any] = {"session_id": "s1", "cwd": str(self.repo), "tool_name": "Edit", "tool_input": {}}
        self.assertGreaterEqual(self.python_runs("context-guard.sh", body, DTS2_SON="1"), 1)
        self.assertGreaterEqual(self.python_runs("context-guard.sh", body, DTS2_SON_BRANCH_PREFIX="dts2/20260101-1/lane-a"), 1)
        tree: Path = self.tmp / "tree"
        tree.mkdir()
        (tree / ".git").write_text(f"gitdir: {self.repo}/.git/worktrees/tree\n", encoding="utf-8")
        self.assertEqual(self.python_runs("context-guard.sh", body, tree), 1)
        (self.tmp / ".harness-workspace.yaml").write_text("repos: []\n", encoding="utf-8")
        self.assertEqual(self.python_runs("context-guard.sh", body), 1)

    def test_the_fleet_hook_skips_a_fresh_heartbeat_but_never_a_new_broadcast(self) -> None:
        body: dict[str, Any] = {"session_id": "s1", "cwd": str(self.repo), "tool_name": "Read", "tool_input": {}}
        home: Path = self.tmp / "fleet"
        entry: Path = home / "sessions" / "s1.json"

        def runs(event: str = "PostToolUse") -> int:
            return self.python_runs("fleet-session.sh", body, None, event, DTS2_FLEET_HOME=str(home))

        self.assertEqual(runs(), 1, "no entry yet")
        entry.parent.mkdir(parents=True)
        entry.write_text(json.dumps({"session_id": "s1", "state": "working"}, indent=1), encoding="utf-8")
        self.assertEqual(runs(), 0, "fresh heartbeat")
        for event in ("SessionStart", "UserPromptSubmit", "Stop", "SessionEnd"):
            self.assertEqual(runs(event), 1, event)
        seen: Path = home / "delivered" / "s1.seen.json"
        seen.parent.mkdir()
        (home / "broadcasts.jsonl").write_text("{}\n", encoding="utf-8")
        self.assertEqual(runs(), 1, "a broadcast nobody has read")
        size: int = (home / "broadcasts.jsonl").stat().st_size
        seen.write_text(json.dumps({"mtime_ns": 1, "size": size, "ino": 1}, indent=1) + "\n", encoding="utf-8")
        now: float = time.time()
        os.utime(home / "broadcasts.jsonl", (now - 20, now - 20))
        self.assertEqual(runs(), 0, "every broadcast was read")
        for text in (json.dumps({"mtime_ns": 1, "size": size - 1, "ino": 1}, indent=1), "{}", ""):
            seen.write_text(text, encoding="utf-8")
            self.assertEqual(runs(), 1, "the file is not the version that was read")
        os.utime(home / "broadcasts.jsonl", (now + 5, now + 5))
        self.assertEqual(runs(), 1, "a newer broadcast")
        (home / "broadcasts.jsonl").unlink()
        os.utime(entry, (now - 130, now - 130))
        self.assertEqual(runs(), 1, "stale heartbeat")
        entry.write_text(json.dumps({"session_id": "s1", "state": "idle"}, indent=1), encoding="utf-8")
        self.assertEqual(runs(), 1, "an idle session starts working")

    def test_a_stop_with_nothing_to_check_starts_no_python(self) -> None:
        self.assertEqual(self.python_runs("stop-checks.sh", {}), 0, "clean tree")
        (self.repo / "a.txt").write_text("a", encoding="utf-8")
        self.assertEqual(self.python_runs("stop-checks.sh", {}), 0, "no check applies")

    def test_the_stop_deadline_is_read_once_for_all_checks(self) -> None:
        (self.repo / "a.txt").write_text("a", encoding="utf-8")
        (self.repo / "package.json").write_text("{}", encoding="utf-8")
        (self.repo / "tsconfig.json").write_text("{}", encoding="utf-8")
        (self.repo / ".harness").mkdir()
        (self.repo / ".harness" / "checks.sh").write_text("true\n", encoding="utf-8")
        (self.repo / ".claude").mkdir()
        (self.repo / ".claude" / "dts2-harness.local.md").write_text("---\nenabled: true\n---\n", encoding="utf-8")
        tsc: Path = self.repo / "node_modules" / ".bin" / "tsc"
        tsc.parent.mkdir(parents=True)
        tsc.write_text("#!/bin/sh\n", encoding="utf-8")
        tsc.chmod(0o755)
        self.assertEqual(self.python_runs("stop-checks.sh", {}), 2, "the handoff and one read of the timeout")

    def test_the_roadmap_lock_needs_a_roadmap(self) -> None:
        body: dict[str, Any] = {"prompt": "update package-lock.json"}
        self.assertEqual(self.python_runs("roadmap-lock.sh", body), 0, "never set up")
        (self.repo / ".harness" / "runs").mkdir(parents=True)
        self.assertEqual(self.python_runs("roadmap-lock.sh", body), 0, "no roadmap yet")
        (self.repo / ".harness" / "end-state.md").write_text("# End state\n", encoding="utf-8")
        self.assertEqual(self.python_runs("roadmap-lock.sh", body), 1, "the fake python prints no prompt, so the second one is not started")
        self.assertEqual(self.python_runs("roadmap-lock.sh", {"prompt": "add a page"}), 0)

    def test_a_session_start_says_nothing_in_a_folder_that_was_never_set_up(self) -> None:
        for source in ("startup", "compact"):
            self.assertEqual(self.python_runs("session-lessons.sh", {"source": source}), 0, source)
            self.assertEqual(self.session_start(self.repo, source), "", source)

    def test_a_session_start_names_the_workspace_without_python(self) -> None:
        (self.tmp / ".harness-workspace.yaml").write_text("repos: []\n", encoding="utf-8")
        deep: Path = self.tmp / "a b" / "c"
        deep.mkdir(parents=True)
        for folder in (self.repo, deep):
            self.assertEqual(self.python_runs("session-lessons.sh", {"source": "startup"}, folder), 0)
            self.assertEqual(self.session_start(folder), f"dts2-harness scope: you are inside {folder.name}, a member of workspace {self.tmp}. "
                             f"Run /dts2:run from {self.tmp} (run pivots there automatically).\n")
        self.assertEqual(self.session_start(self.tmp), "")

    def test_a_session_start_scope_line_needs_a_half_set_up_repo(self) -> None:
        (self.repo / ".harness" / "runs").mkdir(parents=True)
        self.assertEqual(self.python_runs("session-lessons.sh", {"source": "startup"}), 0)
        self.assertIn("/dts2:setup to start", self.session_start(self.repo))
        (self.repo / ".harness" / "config.yaml").write_text("project: x\n", encoding="utf-8")
        self.assertEqual(self.session_start(self.repo), "")

    def session_start(self, folder: Path, source: str = "startup") -> str:
        clean: dict[str, str] = {k: v for k, v in os.environ.items() if not k.startswith(("DTS2_", "CLAUDE"))}
        return subprocess.run(["bash", str(PLUGIN_ROOT / "hooks" / "session-lessons.sh")], input=json.dumps({"source": source}), capture_output=True,
                              text=True, check=False, cwd=folder, env={**clean, "HOME": str(self.tmp), "CLAUDE_PLUGIN_ROOT": str(PLUGIN_ROOT)}).stdout

    def test_a_switched_off_stop_check_starts_no_python(self) -> None:
        (self.repo / ".claude").mkdir()
        (self.repo / ".claude" / "dts2-harness.local.md").write_text("---\nenabled: false\n---\n", encoding="utf-8")
        self.assertEqual(self.python_runs("stop-checks.sh", {}), 0)


if __name__ == "__main__":
    unittest.main()
