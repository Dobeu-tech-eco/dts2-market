"""resolve_base: a bare local branch name prefers its origin/<name> twin, so a stale local branch cannot widen the scope check."""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Final

from helpers import PLUGIN_ROOT

sys.path.insert(0, str(PLUGIN_ROOT / "scripts"))
import checks  # noqa: E402

STAMP: Final[str] = "20261104-1"


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, capture_output=True, text=True, check=True)
    return done.stdout.strip()


class ResolveBaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="dts2-base-"))
        self.repo = self.root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "a.txt").write_text("a", encoding="utf-8")
        git(self.repo, "add", "a.txt")
        git(self.repo, "commit", "-q", "-m", "one")
        self.sha = git(self.repo, "rev-parse", "HEAD")

    def record(self, text: str) -> None:
        path = checks.run_dir(self.repo, STAMP) / checks.BASE_NAME
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text + "\n", encoding="utf-8")

    def add_origin_main(self) -> None:
        git(self.repo, "update-ref", "refs/remotes/origin/main", self.sha)

    def test_recorded_main_becomes_origin_main(self) -> None:
        self.add_origin_main()
        self.record("main")
        self.assertEqual(checks.resolve_base(self.repo, STAMP, None), "origin/main")

    def test_explicit_main_becomes_origin_main(self) -> None:
        self.add_origin_main()
        self.assertEqual(checks.resolve_base(self.repo, STAMP, "main"), "origin/main")

    def test_main_stays_main_without_origin_main(self) -> None:
        self.record("main")
        self.assertEqual(checks.resolve_base(self.repo, STAMP, None), "main")

    def test_a_sha_stays_a_sha(self) -> None:
        self.add_origin_main()
        self.record(self.sha)
        self.assertEqual(checks.resolve_base(self.repo, STAMP, None), self.sha)

    def test_a_remote_ref_stays_as_given(self) -> None:
        self.add_origin_main()
        self.assertEqual(checks.resolve_base(self.repo, STAMP, "origin/main"), "origin/main")
        self.assertEqual(checks.resolve_base(self.repo, STAMP, "release/1"), "release/1")

    def test_nothing_resolves_fails_closed(self) -> None:
        self.assertIsNone(checks.resolve_base(self.repo, STAMP, None))


def check_records(status: str = "pass", head: str | None = "abc", **extra: object) -> list[dict]:
    rows: list[dict] = []
    for name in checks.EXPECTED_CHECKS:
        row: dict = {"kind": "check", "name": name, "status": status, "duration_ms": 1, "log_path": "x", **extra}
        if head is not None:
            row["head"] = head
        rows.append(row)
    return rows


class GateAllowlistTests(unittest.TestCase):
    def test_success_on_the_exact_head_is_green(self) -> None:
        self.assertTrue(checks.gate(check_records(), "abc")["ok"])

    def test_success_on_another_head_does_not_count(self) -> None:
        self.assertFalse(checks.gate(check_records(), "xyz")["ok"])

    def test_unknown_head_does_not_accept_a_head_carrying_record(self) -> None:
        self.assertFalse(checks.gate(check_records(), None)["ok"])
        self.assertFalse(checks.gate(check_records())["ok"])

    def test_unknown_status_blocks(self) -> None:
        for status in ("neutral", "mystery", "cancelled"):
            rows = check_records()
            rows[0]["status"] = status
            self.assertFalse(checks.gate(rows, "abc")["ok"], status)

    def test_skip_without_a_prior_applicability_decision_blocks(self) -> None:
        rows = check_records()
        rows[0]["status"] = "skip"
        self.assertFalse(checks.gate(rows, "abc")["ok"])

    def test_skip_with_a_prior_applicability_decision_counts(self) -> None:
        rows = check_records()
        rows[0]["status"] = "skip"
        decision = {"kind": "check-applicability", "name": rows[0]["name"], "applicable": False, "head": "abc"}
        self.assertTrue(checks.gate([decision, *rows], "abc")["ok"])

    def test_applicability_decision_after_the_skip_does_not_count(self) -> None:
        rows = check_records()
        rows[0]["status"] = "skip"
        decision = {"kind": "check-applicability", "name": rows[0]["name"], "applicable": False, "head": "abc"}
        self.assertFalse(checks.gate([*rows, decision], "abc")["ok"])

    def test_skip_from_a_missing_tool_blocks_even_with_a_decision(self) -> None:
        rows = check_records()
        rows[3]["status"] = "skip"
        rows[3]["reason"] = "neither gitleaks nor trufflehog is installed; secret scan skipped"
        decision = {"kind": "check-applicability", "name": rows[3]["name"], "applicable": False, "head": "abc"}
        self.assertFalse(checks.gate([decision, *rows], "abc")["ok"])

    def test_skip_from_an_unreadable_diff_blocks_even_with_a_decision(self) -> None:
        rows = check_records()
        rows[4]["status"] = "skip"
        rows[4]["reason"] = "could not list changed files; scope check skipped"
        decision = {"kind": "check-applicability", "name": rows[4]["name"], "applicable": False, "head": "abc"}
        self.assertFalse(checks.gate([decision, *rows], "abc")["ok"])


if __name__ == "__main__":
    unittest.main()
