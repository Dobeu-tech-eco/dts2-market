"""Regression tests for H-002 (stacked-PR merge-async fallback) and H-003 (fragile line-count criteria)."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
import gap_research  # noqa: E402
import head_publish  # noqa: E402


class StackedAsyncMergeTests(unittest.TestCase):
    """H-002: fall back to GitHub merge-async REST API only on stacked-PR error, never weakening gates."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self._tmp.name)
        self.calls: list[list[str]] = []

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _base_view(self, checks: list[dict[str, str]] | None = None) -> str:
        return json.dumps({
            "baseRefName": "dev",
            "headRefOid": "abc1234567890",
            "reviewDecision": None,
            "statusCheckRollup": [{"conclusion": "SUCCESS"}] if checks is None else checks,
        })

    def test_falls_back_to_merge_async_and_confirms_merged(self) -> None:
        view_calls = {"state": 0}

        def runner(argv: list[str], cwd: Path) -> tuple[int, str]:
            self.calls.append(argv)
            joined = " ".join(argv)
            if "pr view 17 --json baseRefName" in joined:
                return 0, self._base_view()
            if "pr view 17 --json state" in joined:
                view_calls["state"] += 1
                state = "OPEN" if view_calls["state"] == 1 else "MERGED"
                return 0, json.dumps({"state": state})
            if "pr list --head dev --state open" in joined:
                return 0, "[]"
            if "pr merge 17" in joined:
                return 1, "GraphQL: This pull request is part of a stack and must be merged using the asynchronous merge REST API"
            if "pulls/17/merge-async" in joined:
                return 0, json.dumps({"status": "pending", "details": {"merge_method": "merge"}})
            return 1, ""

        result: dict[str, Any] = head_publish.merge_pr(self.repo, "17", True, "main", False, runner)
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["merged"], result)
        self.assertTrue(result.get("merge_async"))
        async_calls = [c for c in self.calls if any("pulls/17/merge-async" in a for a in c)]
        self.assertEqual(len(async_calls), 1)
        cmd = async_calls[0]
        self.assertIn("sha=abc1234567890", cmd)
        self.assertIn("merge_method=merge", cmd)
        self.assertIn("merge_action=direct_merge", cmd)
        self.assertNotIn("squash", " ".join(cmd))

    def test_non_stacked_merge_failure_does_not_call_merge_async(self) -> None:
        def runner(argv: list[str], cwd: Path) -> tuple[int, str]:
            self.calls.append(argv)
            joined = " ".join(argv)
            if "pr view 17 --json baseRefName" in joined:
                return 0, self._base_view()
            if "pr merge 17" in joined:
                return 1, "GraphQL: Base branch was modified"
            return 1, ""

        result = head_publish.merge_pr(self.repo, "17", True, "main", False, runner)
        self.assertFalse(result["merged"])
        self.assertFalse(any("merge-async" in " ".join(c) for c in self.calls))

    def test_refuses_merge_async_when_open_downstack_pr_exists(self) -> None:
        def runner(argv: list[str], cwd: Path) -> tuple[int, str]:
            self.calls.append(argv)
            joined = " ".join(argv)
            if "pr view 17 --json baseRefName" in joined:
                return 0, json.dumps({
                    "baseRefName": "lane/base-pr",
                    "headRefOid": "abc1234567890",
                    "reviewDecision": None,
                    "statusCheckRollup": [{"conclusion": "SUCCESS"}],
                })
            if "pr merge 17" in joined:
                return 1, "GraphQL: This pull request is part of a stack and must be merged using the asynchronous merge REST API"
            if "pr list --head lane/base-pr --state open" in joined:
                return 0, json.dumps([{"number": 16, "state": "OPEN"}])
            return 1, ""

        result = head_publish.merge_pr(self.repo, "17", True, "main", False, runner)
        self.assertFalse(result["ok"])
        self.assertFalse(result["merged"])
        self.assertIn("open downstack PR(s) [16]", result["blockers"][0])
        self.assertFalse(any("merge-async" in " ".join(c) for c in self.calls))

    def test_refuses_merge_async_when_downstack_check_unreadable(self) -> None:
        def runner(argv: list[str], cwd: Path) -> tuple[int, str]:
            self.calls.append(argv)
            joined = " ".join(argv)
            if "pr view 17 --json baseRefName" in joined:
                return 0, self._base_view()
            if "pr merge 17" in joined:
                return 1, "GraphQL: This pull request is part of a stack and must be merged using the asynchronous merge REST API"
            if "pr list --head dev --state open" in joined:
                return 1, "network error"
            return 1, ""

        result = head_publish.merge_pr(self.repo, "17", True, "main", False, runner)
        self.assertFalse(result["ok"])
        self.assertFalse(result["merged"])
        self.assertIn("cannot verify open downstack PRs", result["blockers"][0])
        self.assertFalse(any("merge-async" in " ".join(c) for c in self.calls))

    def test_merge_async_fails_closed_when_pr_never_reaches_merged(self) -> None:
        def runner(argv: list[str], cwd: Path) -> tuple[int, str]:
            self.calls.append(argv)
            joined = " ".join(argv)
            if "pr view 17 --json baseRefName" in joined:
                return 0, self._base_view()
            if "pr view 17 --json state" in joined:
                return 0, json.dumps({"state": "OPEN"})
            if "pr list --head dev --state open" in joined:
                return 0, "[]"
            if "pr merge 17" in joined:
                return 1, "GraphQL: This pull request is part of a stack and must be merged using the asynchronous merge REST API"
            if "pulls/17/merge-async" in joined:
                return 0, json.dumps({"status": "pending"})
            return 1, ""

        orig_sleep = head_publish.ASYNC_POLL_SLEEP_S
        head_publish.ASYNC_POLL_SLEEP_S = 0.0
        try:
            result = head_publish.merge_pr(self.repo, "17", True, "main", False, runner)
        finally:
            head_publish.ASYNC_POLL_SLEEP_S = orig_sleep
        self.assertFalse(result["ok"])
        self.assertFalse(result["merged"])
        self.assertTrue(result["blockers"])

    def test_blockers_prevent_merge_async_too(self) -> None:
        def runner(argv: list[str], cwd: Path) -> tuple[int, str]:
            self.calls.append(argv)
            if "pr view 17 --json baseRefName" in " ".join(argv):
                return 0, self._base_view(checks=[{"conclusion": "FAILURE"}])
            return 1, ""

        result = head_publish.merge_pr(self.repo, "17", True, "main", False, runner)
        self.assertFalse(result["merged"])
        self.assertFalse(any("merge-async" in " ".join(c) for c in self.calls))


class FragileLineCountCriteriaTests(unittest.TestCase):
    """H-003: flag fragile line-count acceptance criteria in end-state.md."""

    def test_detects_numeric_and_word_line_counts_in_acceptance_section(self) -> None:
        end_state = """# End state

## Acceptance criteria

### lane-a
- [ ] skills/fullauto/SKILL.md stays at five lines
- [ ] foo.py is at most 12 lines
- [ ] skills/fullauto/SKILL.md is unchanged by this diff
"""
        hits = gap_research.fragile_line_count_criteria(end_state)
        self.assertEqual(len(hits), 2)
        self.assertIn("five lines", hits[0])
        self.assertIn("12 lines", hits[1])

    def test_ignores_non_acceptance_sections(self) -> None:
        end_state = """# End state

## Notes
- [ ] stays at five lines outside acceptance

## Acceptance criteria

### lane-a
- [ ] route returns fix on a 2-1 REJECT
"""
        self.assertEqual(gap_research.fragile_line_count_criteria(end_state), [])

    def test_gap_pass_records_and_blocks_on_fragile_line_count_criterion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            es = repo / ".harness" / "end-state.md"
            es.parent.mkdir(parents=True)
            es.write_text(
                "# End state\n\n"
                "## Sections\n"
                "| # | section | serves component | owner | depends on | complexity | status |\n"
                "|---|---|---|---|---|---|---|\n"
                "| 1 | skill guard | skills | lead | - | normal | todo |\n\n"
                "## Acceptance criteria\n\n"
                "### skills\n"
                "- [ ] foo.py stays at five lines\n",
                encoding="utf-8",
            )
            result = gap_research.gap_pass(repo)
            self.assertEqual(result["found"], 1)
            self.assertEqual(len(result["open"]), 1)
            self.assertEqual(result["counts"]["assumption"], 1)
            rows = gap_research.read_rows(repo)
            self.assertIn("fragile line count", rows[0]["text"])
            self.assertIsNotNone(gap_research.lock_block(repo, result["key"]))
            gap_research.resolve(repo, result["open"][0], "reworded to invariant")
            self.assertIsNone(gap_research.lock_block(repo, result["key"]))


if __name__ == "__main__":
    unittest.main()
