"""approvals.py: whose file the approvals file is, and what happens to the version it replaces."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Final
from unittest import mock

from helpers import PLUGIN_ROOT, make_tmp_home

sys.path.insert(0, str(PLUGIN_ROOT / "scripts"))
import approvals  # noqa: E402

TABLE: Final[str] = json.dumps({"dts2_approvals": {"merge": ["42"]}})
NAME: Final[str] = "settings.local.json"


def git(folder: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@example.com", *args], check=True, capture_output=True)


class WhoseFileTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repo: Path = make_tmp_home().resolve()
        git(self.repo, "init", "-q", "-b", "main")

    def write(self, name: str, text: str = TABLE) -> None:
        path: Path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def approved(self) -> bool:
        return approvals.is_human_approved("merge", "42", self.repo)

    def assert_not_the_persons(self) -> None:
        self.assertFalse(self.approved())
        self.assertFalse(approvals.grant(self.repo, "merge", "43"))

    def test_the_persons_own_file_counts(self) -> None:
        self.write(approvals.MARKER_REL)
        self.assertTrue(self.approved())
        self.assertTrue(approvals.grant(self.repo, "merge", "43"))

    @unittest.skipIf(os.path.exists(__file__.upper()), "needs a file system that keeps letter case apart")
    def test_a_file_tracked_in_another_letter_case_does_not_count(self) -> None:
        self.write(".Claude/Settings.local.json")
        git(self.repo, "add", "-f", ".Claude")
        self.write(approvals.MARKER_REL)
        self.assert_not_the_persons()

    def test_a_file_from_a_submodule_does_not_count(self) -> None:
        inner: Path = make_tmp_home()
        git(inner, "init", "-q")
        (inner / NAME).write_text(TABLE, encoding="utf-8")
        git(inner, "add", ".")
        git(inner, "commit", "-qm", "i")
        git(self.repo, "-c", "protocol.file.allow=always", "submodule", "--quiet", "add", str(inner), ".claude")
        self.assert_not_the_persons()

    @unittest.skipIf(os.name == "nt", "symlinks need extra rights on Windows")
    def test_a_linked_folder_does_not_count_and_takes_no_new_file(self) -> None:
        (self.repo / "shared").mkdir()
        (self.repo / ".claude").symlink_to("shared")
        self.assertFalse(approvals.grant(self.repo, "merge", "43"))
        self.assertEqual(list((self.repo / "shared").iterdir()), [])
        self.write(f"shared/{NAME}")
        self.assert_not_the_persons()

    @unittest.skipIf(os.name == "nt", "symlinks need extra rights on Windows")
    def test_a_link_to_a_tracked_file_does_not_count(self) -> None:
        self.write("shared/x.json")
        git(self.repo, "add", "shared")
        (self.repo / ".claude").mkdir()
        (self.repo / approvals.MARKER_REL).symlink_to("../shared/x.json")
        self.assert_not_the_persons()

    @unittest.skipIf(os.name == "nt", "symlinks need extra rights on Windows")
    def test_a_folder_outside_git_linked_to_a_tracked_one_does_not_count(self) -> None:
        self.write(f"shared/{NAME}")
        git(self.repo, "add", "shared")
        outside: Path = make_tmp_home().resolve()
        (outside / ".claude").symlink_to(self.repo / "shared")
        self.repo = outside
        self.assert_not_the_persons()

    def test_nothing_counts_in_a_repo_where_git_cannot_answer(self) -> None:
        self.write(approvals.MARKER_REL)
        with mock.patch.dict(os.environ, {"PATH": str(make_tmp_home())}):
            self.assert_not_the_persons()
        self.write(".git/index", "not an index")
        self.assert_not_the_persons()

    def test_outside_git_the_file_counts_even_without_git(self) -> None:
        self.repo = make_tmp_home().resolve()
        self.write(approvals.MARKER_REL)
        with mock.patch.dict(os.environ, {"PATH": str(make_tmp_home())}):
            self.assertTrue(self.approved())


class BackupTests(unittest.TestCase):
    def test_an_older_backup_is_never_overwritten(self) -> None:
        repo: Path = make_tmp_home().resolve()
        folder: Path = repo / ".claude"
        folder.mkdir()
        (folder / NAME).write_text('{"mine": 1}', encoding="utf-8")
        (folder / f"{NAME}.bak").write_text("precious", encoding="utf-8")
        self.assertTrue(approvals.grant(repo, "merge", "1"))
        self.assertTrue(approvals.grant(repo, "merge", "2"))
        self.assertEqual((folder / f"{NAME}.bak").read_text(encoding="utf-8"), "precious")
        copies: list[Path] = sorted(folder.glob(f"{NAME}.bak-*"))
        self.assertEqual(len(copies), 2)
        self.assertIn('{"mine": 1}', [c.read_text(encoding="utf-8") for c in copies])
        self.assertEqual({c.stat().st_mode & 0o077 for c in copies}, {0})


if __name__ == "__main__":
    unittest.main()
