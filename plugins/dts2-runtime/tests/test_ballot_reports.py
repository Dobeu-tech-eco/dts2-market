"""A ballot answers `VOTE: APPROVE` or `VOTE: REJECT`; it is not a role report and its short brief is not a thin one."""
from __future__ import annotations

import sys
import unittest

from helpers import PLUGIN_ROOT

sys.path.insert(0, str(PLUGIN_ROOT / "scripts"))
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


if __name__ == "__main__":
    unittest.main()
