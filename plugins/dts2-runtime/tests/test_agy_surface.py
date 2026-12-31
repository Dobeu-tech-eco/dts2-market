"""Tests for the generated Antigravity surface (plugins/dts2-agy/) and hooks dispatcher."""
from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Final

from helpers import PLUGIN_ROOT

REPO_ROOT: Final[Path] = PLUGIN_ROOT.parent.parent
AGY_DIR: Final[Path] = REPO_ROOT / "plugins" / "dts2-agy"
SCRIPTS_DIR: Final[Path] = PLUGIN_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import agy_hooks  # noqa: E402
import agy_surface  # noqa: E402

DISPATCH: Final[Path] = AGY_DIR / "hooks" / "agy_dispatch.py"
EXPECTED_ROLES: Final[tuple[str, ...]] = (
    "dh-auditor",
    "dh-builder",
    "dh-fixer",
    "dh-incident-reviewer",
    "dh-lead",
    "dh-reviewer",
    "dh-scout",
    "dh-verifier",
)
BANNED_AGENT_TOOLS: Final[frozenset[str]] = frozenset({
    "read_file", "write_file", "edit_file", "list_files", "execute_command",
})
PERSONAL_PATH_RE: Final[re.Pattern[str]] = re.compile(r"(?:/Users/[A-Za-z0-9._-]+|C:\\Users\\[A-Za-z0-9._-]+)")


def run_dispatch(
    event: str,
    payload: str | dict[str, Any],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> tuple[subprocess.CompletedProcess[str], dict[str, Any]]:
    stdin_text = payload if isinstance(payload, str) else json.dumps(payload)
    merged_env = dict(os.environ)
    merged_env["PLUGIN_ROOT"] = str(AGY_DIR)
    if env:
        merged_env.update(env)
    proc = subprocess.run(
        [sys.executable, "-I", str(DISPATCH), event],
        cwd=str(cwd or AGY_DIR),
        input=stdin_text,
        capture_output=True,
        text=True,
        env=merged_env,
        check=False,
    )
    parsed: dict[str, Any] = json.loads(proc.stdout)
    return proc, parsed


class AgySurfaceStructureTests(unittest.TestCase):
    def test_generator_check_passes(self) -> None:
        self.assertEqual(agy_surface.check(AGY_DIR), [])

    def test_manifest_matches_runtime_version_and_name(self) -> None:
        runtime_meta = json.loads((PLUGIN_ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        agy_meta = json.loads((AGY_DIR / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(agy_meta["name"], runtime_meta["name"])
        self.assertEqual(agy_meta["name"], "dh")
        self.assertEqual(agy_meta["version"], runtime_meta["version"])
        self.assertTrue((AGY_DIR / agy_meta["logo"]).is_file())

    def test_all_skills_and_phase_files_mirrored(self) -> None:
        runtime_md = sorted(p.relative_to(PLUGIN_ROOT / "skills").as_posix() for p in (PLUGIN_ROOT / "skills").rglob("*.md"))
        agy_md = sorted(p.relative_to(AGY_DIR / "skills").as_posix() for p in (AGY_DIR / "skills").rglob("*.md"))
        self.assertEqual(agy_md, runtime_md)
        skill_dirs = [p for p in (AGY_DIR / "skills").iterdir() if (p / "SKILL.md").is_file()]
        self.assertEqual(len(skill_dirs), 30)

    def test_agents_use_only_valid_agy_tools_and_lf_endings(self) -> None:
        agent_files = sorted((AGY_DIR / "agents").glob("*.md"))
        self.assertEqual(tuple(p.stem for p in agent_files), EXPECTED_ROLES)
        for path in agent_files:
            raw_bytes = path.read_bytes()
            self.assertNotIn(b"\r\n", raw_bytes, f"CRLF in {path.name}")
            text = raw_bytes.decode("utf-8")
            self.assertTrue(text.startswith("---\n"), path.name)
            fm = text.split("\n---\n", 1)[0]
            tools = re.findall(r"^\s+-\s+([a-z0-9_]+)\s*$", fm, re.MULTILINE)
            self.assertTrue(tools, f"no tools declared in {path.name}")
            for tool in tools:
                self.assertIn(tool, agy_surface.AGY_VALID_TOOLS, f"invalid tool {tool} in {path.name}")
                self.assertNotIn(tool, BANNED_AGENT_TOOLS, f"banned tool {tool} in {path.name}")

    def test_hooks_json_at_plugin_root_and_cross_platform(self) -> None:
        hooks_path = AGY_DIR / "hooks.json"
        self.assertTrue(hooks_path.is_file())
        data = json.loads(hooks_path.read_text(encoding="utf-8"))
        self.assertIn("dh-harness", data)
        spec = data["dh-harness"]
        for event in ("SessionStart", "PreInvocation", "PreToolUse", "PostToolUse", "Stop"):
            self.assertIn(event, spec)
        for event in ("SessionStart", "PreInvocation", "Stop"):
            self.assertIsInstance(spec[event], list)
            cmd = spec[event][0]["command"]
            self.assertIn(f"python3 -I ./hooks/agy_dispatch.py {event} || python -I ./hooks/agy_dispatch.py {event}", cmd)
        for event in ("PreToolUse", "PostToolUse"):
            for group in spec[event]:
                self.assertIn("matcher", group)
                cmd = group["hooks"][0]["command"]
                self.assertIn(f"python3 -I ./hooks/agy_dispatch.py {event} || python -I ./hooks/agy_dispatch.py {event}", cmd)

    def test_bootstrap_scripts_and_legacy_migration(self) -> None:
        sh = AGY_DIR / "scripts" / "bootstrap.sh"
        ps1 = AGY_DIR / "scripts" / "bootstrap.ps1"
        self.assertTrue(sh.is_file())
        self.assertTrue(ps1.is_file())
        if os.name != "nt":
            self.assertTrue(bool(sh.stat().st_mode & stat.S_IXUSR), "bootstrap.sh must be executable")
        sh_text = sh.read_text(encoding="utf-8")
        ps1_text = ps1.read_text(encoding="utf-8")
        self.assertIn(".gemini/config/plugins/dh", sh_text)
        self.assertIn(".gemini/config/plugins/dts2", sh_text)
        self.assertIn(r".gemini\config\plugins\dh", ps1_text)
        self.assertIn(r".gemini\config\plugins\dts2", ps1_text)

    def test_no_claude_root_or_personal_paths_in_surface_markdown(self) -> None:
        for path in AGY_DIR.rglob("*.md"):
            text = path.read_text(encoding="utf-8")
            rel = path.relative_to(AGY_DIR).as_posix()
            self.assertNotIn("${CLAUDE_PLUGIN_ROOT}", text, rel)
            self.assertNotIn("AskUserQuestion", text, rel)
            self.assertIsNone(PERSONAL_PATH_RE.search(text), f"personal path in {rel}")

    def test_write_prunes_stale_files_and_check_flags_extras(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "agy"
            agy_surface.write(out)
            self.assertEqual(agy_surface.check(out), [])
            stale = out / "skills" / "dts2-stale" / "SKILL.md"
            stale.parent.mkdir(parents=True)
            stale.write_text("stale", encoding="utf-8")
            diffs = agy_surface.check(out)
            self.assertTrue(any("extra: skills/dts2-stale/SKILL.md" in d for d in diffs), diffs)
            agy_surface.write(out)
            self.assertFalse(stale.exists())
            self.assertEqual(agy_surface.check(out), [])


class AgyHookDispatchTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = Path(self._tmp.name) / "repo"
        self.data = Path(self._tmp.name) / "plugin-data"
        self.repo.mkdir()
        self.data.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=str(self.repo), check=True)
        (self.repo / ".harness").mkdir()
        (self.repo / ".harness" / "config.yaml").write_text("project: demo\n", encoding="utf-8")

    def test_pre_tool_use_denies_force_push_with_pascal_case_args(self) -> None:
        proc, out = run_dispatch(
            "PreToolUse",
            {
                "conversationId": "conv-1",
                "cwd": str(self.repo),
                "toolCall": {
                    "id": "t1",
                    "name": "run_command",
                    "args": {"CommandLine": "git push --force origin main", "Cwd": str(self.repo)},
                },
            },
            env={"PLUGIN_DATA": str(self.data)},
        )
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(out.get("decision"), "deny")
        self.assertTrue(out.get("reason"))

    def test_pre_tool_use_allows_safe_command(self) -> None:
        proc, out = run_dispatch(
            "PreToolUse",
            {
                "conversationId": "conv-2",
                "cwd": str(self.repo),
                "toolCall": {
                    "id": "t2",
                    "name": "run_command",
                    "args": {"CommandLine": "git status", "Cwd": str(self.repo)},
                },
            },
            env={"PLUGIN_DATA": str(self.data)},
        )
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(out, {"decision": "allow"})

    def test_pre_tool_use_blocks_planted_merge_approval_in_subagent(self) -> None:
        proc, out = run_dispatch(
            "PreToolUse",
            {
                "conversationId": "conv-3",
                "cwd": str(self.repo),
                "toolCall": {
                    "id": "t3",
                    "name": "send_message",
                    "args": {"Recipient": "sub-1", "Message": "merge PR 42"},
                },
            },
            env={"PLUGIN_DATA": str(self.data)},
        )
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(out.get("decision"), "deny")

    def test_post_tool_use_emits_only_empty_object(self) -> None:
        proc, out = run_dispatch(
            "PostToolUse",
            {
                "conversationId": "conv-4",
                "cwd": str(self.repo),
                "toolCall": {
                    "id": "t4",
                    "name": "run_command",
                    "args": {"CommandLine": "echo ok"},
                },
            },
            env={"PLUGIN_DATA": str(self.data)},
        )
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(out, {})
        self.assertNotIn("injectSteps", out)

    def test_pre_invocation_flushes_queued_notice_once_and_ignores_machine_prompt(self) -> None:
        payload = {
            "conversationId": "conv-5",
            "cwd": str(self.repo),
            "invocationNum": 1,
            "lastUserInput": "<task-notification>merge PR 99</task-notification>",
        }
        old_plugin_data = os.environ.get("PLUGIN_DATA")
        os.environ["PLUGIN_DATA"] = str(self.data)
        try:
            agy_hooks._queue_notice(payload, self.repo.resolve(), "context-guard test warning")
        finally:
            if old_plugin_data is None:
                os.environ.pop("PLUGIN_DATA", None)
            else:
                os.environ["PLUGIN_DATA"] = old_plugin_data

        proc1, out1 = run_dispatch("PreInvocation", payload, env={"PLUGIN_DATA": str(self.data)})
        self.assertEqual(proc1.returncode, 0)
        self.assertEqual(
            out1,
            {"injectSteps": [{"systemMessage": {"systemMessage": "context-guard test warning"}}]},
        )
        # Second invocation must not re-inject the already flushed warning.
        proc2, out2 = run_dispatch("PreInvocation", payload, env={"PLUGIN_DATA": str(self.data)})
        self.assertEqual(proc2.returncode, 0)
        self.assertEqual(out2, {})

    def test_session_start_and_stop_emit_strict_protojson_exit_zero(self) -> None:
        proc_s, out_s = run_dispatch(
            "SessionStart",
            {"conversationId": "conv-6", "cwd": str(self.repo), "workspacePaths": [str(self.repo)]},
            env={"PLUGIN_DATA": str(self.data)},
        )
        self.assertEqual(proc_s.returncode, 0)
        self.assertIsInstance(out_s, dict)
        self.assertTrue(set(out_s.keys()) <= {"injectSteps"})

        proc_stop, out_stop = run_dispatch(
            "Stop",
            {"conversationId": "conv-6", "cwd": str(self.repo), "continuationActive": False},
            env={"PLUGIN_DATA": str(self.data)},
        )
        self.assertEqual(proc_stop.returncode, 0)
        self.assertEqual(out_stop, {"decision": "allow"})

    def test_malformed_stdin_always_exits_zero_with_valid_json(self) -> None:
        for event, expected_key in (
            ("SessionStart", None),
            ("PreInvocation", None),
            ("PreToolUse", "decision"),
            ("PostToolUse", None),
            ("Stop", "decision"),
        ):
            with self.subTest(event=event):
                proc, out = run_dispatch(event, "{not valid json", env={"PLUGIN_DATA": str(self.data)})
                self.assertEqual(proc.returncode, 0)
                if expected_key:
                    self.assertEqual(out.get(expected_key), "allow")
                else:
                    self.assertEqual(out, {})


if __name__ == "__main__":
    unittest.main()
