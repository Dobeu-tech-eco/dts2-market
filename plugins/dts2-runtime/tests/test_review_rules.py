"""review_rules.py: the reviewer's rules come from the base ref, never from the change under review."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Final

from helpers import PLUGIN_ROOT

SCRIPT: Final[str] = str(PLUGIN_ROOT / "scripts" / "review_rules.py")
CHECKLIST: Final[str] = ".harness/review-checklist.md"
LESSONS: Final[str] = ".harness/lessons.md"


class ReviewRules(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo: Path = Path(folder.name)
        self.git("init", "-q")
        self.write(CHECKLIST, "base rule\n")
        self.git("add", "-A")
        self.git("-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-qm", "base")

    def git(self, *args: str) -> None:
        subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True)

    def write(self, name: str, text: str) -> None:
        path: Path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def show(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, "-I", SCRIPT, "show", "--repo", str(self.repo), *args],
                              capture_output=True, text=True, check=False)

    def test_a_diff_cannot_edit_the_rules_it_is_judged_by(self) -> None:
        self.write(CHECKLIST, "weakened rule\n")
        self.write(LESSONS, "new lesson from the change\n")
        done = self.show("--base", "HEAD", "--json")
        self.assertEqual(done.returncode, 0, done.stderr)
        out = json.loads(done.stdout)
        self.assertEqual([(r["path"], r["on_base"], r["text"]) for r in out["rules"]],
                         [(CHECKLIST, True, "base rule\n"), (LESSONS, False, "")])
        self.assertEqual(out["changed"], [CHECKLIST, LESSONS])
        rendered: str = self.show("--base", "HEAD").stdout
        self.assertIn("base rule", rendered)
        self.assertNotIn("weakened rule", rendered)
        self.assertNotIn("new lesson from the change", rendered)

    def test_unresolved_base_exits_one_and_prints_no_rules(self) -> None:
        done = self.show("--base", "refs/heads/does-not-exist")
        self.assertEqual(done.returncode, 1)
        self.assertEqual(done.stdout, "")
        self.assertIn("does not resolve", done.stderr)


if __name__ == "__main__":
    unittest.main()
