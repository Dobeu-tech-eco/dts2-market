"""A ballot answers `VOTE: APPROVE` or `VOTE: REJECT`; it is not a role report and its short brief is not a thin one."""
from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from helpers import PLUGIN_ROOT

sys.path.insert(0, str(PLUGIN_ROOT / "scripts"))
import ballot_dispatch  # noqa: E402
import incidents_detect  # noqa: E402
import subagent_report  # noqa: E402


class BallotReports(unittest.TestCase):
    def test_a_vote_passes_the_report_check_and_a_bare_report_does_not(self) -> None:
        self.assertEqual(subagent_report.missing_fields("VOTE: REJECT\nHIGH a.py:3 - x - y\n", "reviewer"), [])
        self.assertEqual(subagent_report.missing_fields("**VOTE: APPROVE**\n", "reviewer"), [])
        self.assertEqual(subagent_report.missing_fields("I vote to approve.\n", "reviewer"), ["findings", "verdict"])

    def test_a_ballot_brief_is_not_thin(self) -> None:
        self.assertEqual(incidents_detect.brief_problems("Read votes/plan.md. First line `VOTE: APPROVE` or `VOTE: REJECT`.", 200), [])
        self.assertTrue(incidents_detect.brief_problems("Look at it.", 200))


class BallotDispatchBudgetTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="dts2-ballot-budget-"))
        self.cwd = self.root / "repo"
        (self.cwd / ".harness").mkdir(parents=True)
        self.runs_dir = self.cwd / ".harness" / "runs"
        self.stamp = "20261230-1"
        (self.runs_dir / self.stamp).mkdir(parents=True)
        self.out = self.root / "out"

    def budget(self, spent: float) -> None:
        (self.runs_dir / self.stamp / "budget.json").write_text(
            json.dumps({"started": int(time.time()), "spent_usd": spent, "unknown_calls": 0, "unreported_calls": 0, "lanes": {}}),
            encoding="utf-8")

    def test_budget_refusal_runs_before_invoke(self) -> None:
        (self.cwd / ".harness" / "config.yaml").write_text("budget:\n  max_usd: 1\n", encoding="utf-8")
        self.budget(5.0)
        with mock.patch.object(ballot_dispatch, "invoke") as invoke:
            invoke.return_value = {"code": 0, "stdout": "VOTE: APPROVE\nok\n", "stderr": ""}
            result = ballot_dispatch.dispatch_seat("seat1", ["codex", "exec", "--json"], "m", "prompt", self.out, False, self.cwd, runs_dir=self.runs_dir, stamp=self.stamp)
        self.assertFalse(result["ok"])
        invoke.assert_not_called()
        self.assertFalse((self.out / "seat1.md").exists())

    def test_no_max_usd_means_no_dollar_refusal(self) -> None:
        (self.cwd / ".harness" / "config.yaml").write_text("budget:\n  max_rounds: 4\n", encoding="utf-8")
        self.budget(999.0)
        with mock.patch.object(ballot_dispatch, "invoke") as invoke:
            invoke.return_value = {"code": 0, "stdout": "VOTE: APPROVE\nok\n", "stderr": ""}
            result = ballot_dispatch.dispatch_seat("seat1", ["codex", "exec"], "m", "prompt", self.out, False, self.cwd, runs_dir=self.runs_dir, stamp=self.stamp)
        self.assertTrue(result["ok"], result)
        self.assertEqual((self.out / "seat1.md").read_text(encoding="utf-8"), "VOTE: APPROVE\nok\n")

    def test_codex_json_transcript_saves_only_the_final_agent_message(self) -> None:
        transcript = "\n".join([json.dumps({"type": "thread.started", "thread_id": "t1"}), json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "VOTE: REJECT\nfirst draft"}}), json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "VOTE: APPROVE\nfinal reasons"}}), json.dumps({"type": "turn.completed", "usage": {}})]) + "\n"
        with mock.patch.object(ballot_dispatch, "invoke") as invoke:
            invoke.return_value = {"code": 0, "stdout": transcript, "stderr": ""}
            result = ballot_dispatch.dispatch_seat("seat1", ["codex", "exec", "--json"], "m", "prompt", self.out, False, self.cwd)
        self.assertTrue(result["ok"], result)
        self.assertEqual((self.out / "seat1.md").read_text(encoding="utf-8"), "VOTE: APPROVE\nfinal reasons")

    def test_codex_json_transcript_without_an_agent_message_is_refused(self) -> None:
        transcript = json.dumps({"type": "thread.started", "thread_id": "t1"}) + "\n" + json.dumps({"type": "turn.completed"}) + "\n"
        with mock.patch.object(ballot_dispatch, "invoke") as invoke:
            invoke.return_value = {"code": 0, "stdout": transcript, "stderr": ""}
            result = ballot_dispatch.dispatch_seat("seat1", ["codex", "exec", "--json"], "m", "prompt", self.out, False, self.cwd)
        self.assertFalse(result["ok"])
        self.assertFalse((self.out / "seat1.md").exists())


if __name__ == "__main__":
    unittest.main()
