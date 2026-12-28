from __future__ import annotations

import importlib.util
import subprocess
import unittest

from helpers import PLUGIN_ROOT, make_tmp_home, run_script


def default_count() -> int:
    spec = importlib.util.spec_from_file_location("ensure_ignored_count", PLUGIN_ROOT / "scripts" / "ensure-ignored.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return len(module.IGNORED_PATHS)


class EnsureIgnoredTest(unittest.TestCase):
    def test_adds_all_defaults_once(self) -> None:
        repo = make_tmp_home()
        first = run_script("ensure-ignored.py", str(repo))
        self.assertEqual(len(first["added"]), default_count())
        second = run_script("ensure-ignored.py", str(repo))
        self.assertEqual(second["added"], [])
        self.assertEqual(len(second["present"]), default_count())

    def test_files_holding_prompts_or_commands_are_ignored(self) -> None:
        repo = make_tmp_home()
        run_script("ensure-ignored.py", str(repo))
        lines = (repo / ".gitignore").read_text().splitlines()
        for name in ("intake.jsonl", "intake.md", "policy-gate.log", "merge-guard.log", "agents.jsonl", "briefs/", "action-items.md"):
            self.assertIn(f".harness/{name}", lines)

    def test_git_ignores_the_personal_settings_and_every_backup_of_them(self) -> None:
        repo = make_tmp_home()
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        run_script("ensure-ignored.py", str(repo))
        personal = (".claude/settings.local.json", ".claude/settings.local.json.bak", ".claude/settings.local.json.bak-20261228010203",
                    ".claude/settings.local.json.bak-20261228010203-1", ".claude/dts2-harness.local.md",
                    ".claude/dts2-harness.local.md.bak-20261228010203", ".harness/approvals.log")
        shared = (".claude/settings.json", ".claude/agents/a.md", ".harness/config.yaml", ".harness/end-state.md")
        done = subprocess.run(["git", "-C", str(repo), "check-ignore", *personal, *shared], capture_output=True, text=True, check=False)
        self.assertEqual(done.stdout.splitlines(), list(personal))

    def test_preserves_missing_trailing_newline(self) -> None:
        repo = make_tmp_home()
        (repo / ".gitignore").write_text("node_modules")
        run_script("ensure-ignored.py", str(repo))
        lines = (repo / ".gitignore").read_text().splitlines()
        self.assertEqual(lines[:2], ["node_modules", ".harness/runs/"])

    def test_extra_paths_appended(self) -> None:
        repo = make_tmp_home()
        run_script("ensure-ignored.py", str(repo), "--extra", ".omc/screens/")
        self.assertIn(".omc/screens/", (repo / ".gitignore").read_text().splitlines())


if __name__ == "__main__":
    unittest.main()
