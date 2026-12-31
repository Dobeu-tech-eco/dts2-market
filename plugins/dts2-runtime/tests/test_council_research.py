"""council.py: the ask-expert-only DECISION: RESEARCH."""
from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any, Final

from helpers import PLUGIN_ROOT, make_tmp_home

sys.path.insert(0, str(PLUGIN_ROOT / "scripts"))
import model_call  # noqa: E402

SCRIPT: Final[Path] = PLUGIN_ROOT / "scripts" / "council.py"
BRIEF: Final[str] = "## Head of council brief\nThe panel split on market size.\n\n## History considered\nEntries reviewed: 4\n"
RESEARCH_BRIEF: Final[str] = "\n## Research brief\n- How big is the template market?\n- Who are the direct competitors?\n"


def council(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["python3", "-I", str(SCRIPT), *args], capture_output=True, text=True, check=False, cwd=str(PLUGIN_ROOT))


class ResearchDecisionCase(unittest.TestCase):
    def setUp(self) -> None:
        self.dir: Path = make_tmp_home()
        self.tally: Path = self.dir / "tally.json"
        self.tally.write_text(json.dumps({"dissenters": []}), encoding="utf-8")

    def decision(self, text: str) -> Path:
        path: Path = self.dir / "decision.md"
        path.write_text(text, encoding="utf-8")
        return path

    def check(self, text: str, *flags: str) -> dict[str, Any]:
        done = council("check-decision", str(self.decision(text)), "--tally", str(self.tally), "--entries", "4", *flags)
        return json.loads(done.stdout)

    def test_rejected_without_flag(self) -> None:
        out = self.check("DECISION: RESEARCH\n\n" + BRIEF + RESEARCH_BRIEF)
        self.assertFalse(out["ok"])
        self.assertIsNone(out["decision"])
        self.assertIn("first line is not 'DECISION: APPROVE|FIX|STRIKE'", out["problems"])

    def test_accepted_with_flag_and_brief(self) -> None:
        out = self.check("DECISION: RESEARCH\n\n" + BRIEF + RESEARCH_BRIEF, "--allow-research")
        self.assertEqual((out["ok"], out["decision"], out["problems"]), (True, "RESEARCH", []))

    def test_rejected_with_empty_or_missing_brief(self) -> None:
        for extra in ("", "\n## Research brief\n\n", "\n## Research brief\n"):
            out = self.check("DECISION: RESEARCH\n\n" + BRIEF + extra, "--allow-research")
            self.assertFalse(out["ok"], repr(extra))
            self.assertTrue(any("Research brief" in p for p in out["problems"]))

    def test_flag_does_not_change_other_decisions(self) -> None:
        fix = "DECISION: FIX\n\n" + BRIEF + "\n## Fixes\n- do it\n"
        self.assertEqual(self.check(fix), self.check(fix, "--allow-research"))
        self.assertTrue(self.check(fix)["ok"])

    def test_route_rejects_research_without_flag(self) -> None:
        ledger: Path = self.dir / "ledger.jsonl"
        ledger.write_text("", encoding="utf-8")
        done = council("route", "--ledger", str(ledger), "--decision", "RESEARCH")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("invalid choice", done.stderr)

    def test_route_research_with_flag(self) -> None:
        ledger: Path = self.dir / "ledger.jsonl"
        ledger.write_text("", encoding="utf-8")
        out = json.loads(council("route", "--ledger", str(ledger), "--decision", "RESEARCH", "--allow-research").stdout)
        self.assertEqual(out["action"], "research", out)
        self.assertTrue(out["ok"])


class ResearchSlotCase(unittest.TestCase):
    """PR 4: background research gets at most one non-blocking slot, zero when the call cap is 1 or less."""


    def test_one_slot_at_most_and_none_when_the_cap_is_one(self) -> None:
        for cap in (0, 1):
            self.assertEqual(model_call.research_slot_limit(cap), 0, cap)
        for cap in (2, 4, 8):
            self.assertEqual(model_call.research_slot_limit(cap), 1, cap)

    def test_admission_needs_the_slot_and_no_queued_foreground_call(self) -> None:
        admitted = model_call.admit_research(4, False)
        self.assertEqual((admitted["admitted"], admitted["slots"]), (True, 1))
        self.assertIsNone(admitted["reason"])

    def test_not_admitted_is_a_refusal_not_a_wait(self) -> None:
        for cap, queued in ((1, False), (0, False), (4, True)):
            out = model_call.admit_research(cap, queued)
            self.assertFalse(out["admitted"], (cap, queued))
            self.assertIsNotNone(out["reason"])
            self.assertNotIn("wait for", out["reason"])

    def test_zero_wait_admission_does_not_wait_or_sleep(self) -> None:
        source: str = (PLUGIN_ROOT / "scripts" / "model_call.py").read_text(encoding="utf-8")
        self.assertNotIn("time.sleep", source.split("def admit_research")[1].split("def ")[0])

    def test_the_skills_document_the_slot_and_the_queue(self) -> None:
        loop_skill = (PLUGIN_ROOT / "skills" / "loop" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("one background research slot", loop_skill)
        self.assertIn("queues its proposal for the head", loop_skill)
        full_auto = (PLUGIN_ROOT / "skills" / "autopilot" / "full-auto.md").read_text(encoding="utf-8")
        self.assertIn("at most one slot", full_auto)
        self.assertIn("queues for the head", full_auto)


if __name__ == "__main__":
    unittest.main()
