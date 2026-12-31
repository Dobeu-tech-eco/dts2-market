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
import contracts  # noqa: E402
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


class FalsifierCase(unittest.TestCase):
    """PR 4: `falsifier` is a required-but-nullable ballot field, kept through the structured ballot and the contract."""

    def structured(self, body: dict[str, object]) -> str:
        return json.dumps({"structured_output": json.dumps(body)})

    def test_schema_requires_a_nullable_falsifier(self) -> None:
        self.assertIn("falsifier", ballot_dispatch.BALLOT_SCHEMA["required"])
        self.assertEqual(ballot_dispatch.BALLOT_SCHEMA["properties"]["falsifier"], {"type": ["string", "null"]})

    def test_ballot_from_structured_renders_the_falsifier_section(self) -> None:
        text = ballot_dispatch.ballot_from_structured(
            self.structured({"verdict": "REJECT", "reasons": "the retry loop cannot end",
                             "falsifier": "a green run with max_model_calls 1"}))
        self.assertIn("## Falsifier\n\na green run with max_model_calls 1", text)
        self.assertTrue(text.startswith("VOTE: REJECT\n"))
        self.assertIn("the retry loop cannot end", text)

    def test_a_null_falsifier_renders_no_section(self) -> None:
        text = ballot_dispatch.ballot_from_structured(
            self.structured({"verdict": "APPROVE", "reasons": "all checks green", "falsifier": None}))
        self.assertNotIn("## Falsifier", text)
        self.assertEqual(text, "VOTE: APPROVE\n\nall checks green\n")

    def test_parse_ballot_keeps_the_falsifier_and_excludes_it_from_reasons(self) -> None:
        ballot = contracts.parse_ballot(
            "VOTE: REJECT\n\nthe retry loop cannot end\n\n## Falsifier\n\na green run with the cap at 1\n", "seat-a")
        self.assertEqual((ballot.vote, ballot.reasons, ballot.falsifier),
                         ("REJECT", "the retry loop cannot end", "a green run with the cap at 1"))

    def test_parse_ballot_tolerates_an_older_ballot_without_a_falsifier(self) -> None:
        ballot = contracts.parse_ballot("VOTE: APPROVE\n\nall checks green\n", "seat-a")
        self.assertEqual((ballot.vote, ballot.falsifier), ("APPROVE", None))

    def test_the_falsifier_sits_before_the_dissent_brief(self) -> None:
        text = ballot_dispatch.ballot_from_structured(
            self.structured({"verdict": "REJECT", "reasons": "reasons", "falsifier": "one test",
                             "dissent_brief": "the brief"}))
        self.assertLess(text.index("## Falsifier"), text.index("## Dissent brief"))


if __name__ == "__main__":
    unittest.main()
