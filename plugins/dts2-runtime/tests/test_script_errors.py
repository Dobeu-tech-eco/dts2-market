"""A bad path or input gets a short message and a non-zero exit, never a traceback or a success-looking report."""
from __future__ import annotations

import os
import subprocess
import unittest
from pathlib import Path

from helpers import PLUGIN_ROOT, make_tmp_home


def run(name: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["python3", "-I", str(PLUGIN_ROOT / "scripts" / name), *args],
                          capture_output=True, text=True, cwd=str(make_tmp_home()))


class Base(unittest.TestCase):
    def assert_clean_failure(self, result: subprocess.CompletedProcess[str], needle: str, code: int = 2) -> None:
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        self.assertIn(needle, result.stderr)
        self.assertNotIn("Traceback", result.stderr)


class TracebackTests(Base):
    def test_ensure_ignored_missing_folder(self) -> None:
        missing = str(make_tmp_home() / "nope")
        self.assert_clean_failure(run("ensure-ignored.py", missing), "is not a folder")

    def test_clarity_score_missing_file(self) -> None:
        missing = str(make_tmp_home() / "nope.json")
        self.assert_clean_failure(run("clarity-score.py", missing), "cannot read")

    def test_clarity_score_bad_json(self) -> None:
        bad: Path = make_tmp_home() / "bad.json"
        bad.write_text("not json", encoding="utf-8")
        self.assert_clean_failure(run("clarity-score.py", str(bad)), "cannot read")


class MissingFolderTests(Base):
    """A folder that does not exist must not produce a report that looks like success."""

    def test_each_script_refuses_a_missing_folder(self) -> None:
        missing = str(make_tmp_home() / "nope")
        cases: dict[str, list[str]] = {
            "app-type-detect.py": [missing],
            "deploy-detect.py": [missing],
            "repo-size.py": [missing],
            "skills-check.py": [missing, "--no-upstream", "--home", str(make_tmp_home())],
            "next_step.py": ["--repo", missing, "next"],
            "improve-scan.py": ["--cwd", missing, "--home", str(make_tmp_home())],
        }
        for name, args in cases.items():
            with self.subTest(script=name):
                self.assert_clean_failure(run(name, *args), "is not a folder")


class MessageTests(Base):
    """Errors say what went wrong and which command to run."""

    def test_pr_loop_check_outside_a_repo(self) -> None:
        result = run("pr_loop.py", "--repo", str(make_tmp_home()), "check", "--base", "origin/main")
        self.assert_clean_failure(result, "origin/main is not a commit in")
        self.assertNotIn("usage: git", result.stderr)

    def test_pr_loop_check_unknown_base(self) -> None:
        repo: Path = make_tmp_home()
        git = ["git", "-C", str(repo), "-c", "user.email=a@example.com", "-c", "user.name=a"]
        subprocess.run([*git, "init", "-q"], check=True)
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "x"], check=True)
        result = run("pr_loop.py", "--repo", str(repo), "check", "--base", "origin/nope")
        self.assert_clean_failure(result, "origin/nope is not a commit in")

    def test_lessons_refusal_exits_one(self) -> None:
        repo: Path = make_tmp_home()
        for command in ("promote", "regress"):
            with self.subTest(command=command):
                result = run("lessons.py", str(repo), command, "L-999")
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn('"ok": false', result.stdout)

    def test_knowledge_missing_store_names_the_command(self) -> None:
        store = str(make_tmp_home() / "nope")
        result = subprocess.run(["python3", "-I", str(PLUGIN_ROOT / "scripts" / "knowledge.py"), "get", "x"],
                                capture_output=True, text=True, env={**os.environ, "DTS2_KNOWLEDGE": store})
        self.assertIn("/dts2:knowledge setup", result.stderr)
        self.assertIn("join", result.stderr)

    def test_check_in_without_a_status_file_names_setup(self) -> None:
        self.assert_clean_failure(run("check-in.py", "--from", ".harness/end-state.md"), "/dts2:setup")
