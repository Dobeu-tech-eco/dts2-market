"""Independent items get their own lanes, and the fan-out rule lives in one place that runs point to."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Final

from helpers import PLUGIN_ROOT
from test_lanes import lane, manifest

LANES_CLI: Final[Path] = PLUGIN_ROOT / "scripts" / "lanes.py"
PAGES: Final[tuple[str, ...]] = ("about", "contact", "pricing")
DISCIPLINE: Final[str] = "templates/discipline.md"


def read(rel: str) -> str:
    return (PLUGIN_ROOT / rel).read_text(encoding="utf-8")


class SameFolderTests(unittest.TestCase):
    """Three items with their own files in one folder are three lanes, not one."""

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="dts2-parallel-"))
        self.repo = self.root / "repo"
        self.repo.mkdir()

    def run_lanes(self, *args: str) -> dict[str, Any]:
        done = subprocess.run([sys.executable, "-I", str(LANES_CLI), "--cwd", str(self.repo), "--no-prs", *args],
                              capture_output=True, text=True, check=False)
        return json.loads(done.stdout)

    def write(self, name: str, data: Any) -> str:
        path: Path = self.root / name
        path.write_text(json.dumps(data), encoding="utf-8")
        return str(path)

    def test_an_overlap_holds_one_lane_back_and_keeps_the_plan(self) -> None:
        folder, page = lane("a", ["src/pages/"]), lane("b", ["src/pages/about.tsx"])
        result = self.plan([folder, page, lane("c", ["src/api/users.py"])], "--full")
        self.assertEqual([one["id"] for one in result["manifest"]["lanes"]], ["a", "c"])
        self.assertTrue(result["ok"], result)

    def test_the_order_of_the_draft_does_not_decide_what_runs_together(self) -> None:
        provider = {**lane("api", ["src/api/users.py"]), "provides": ["Users"]}
        consumer = {**lane("page", ["src/pages/users.tsx"]), "consumes": ["Users"], "stubbed_on": ["Users"]}
        for draft in ([provider, consumer], [consumer, provider]):
            result = self.plan([dict(one) for one in draft], "--full")
            self.assertEqual(self.admitted(result), [one["id"] for one in draft], result)
            self.assertEqual(result["reported"], [])

    def plan(self, lanes: list[dict[str, Any]], *flags: str) -> dict[str, Any]:
        for one in lanes:
            one["item"] = one["id"]
        checkin: str = self.write("checkin.json", {"outstanding_items": [x["id"] for x in lanes]})
        return self.run_lanes("plan", "--from-checkin", checkin, "--draft", self.write("draft.json", manifest(lanes)), *flags)

    def pages(self) -> list[dict[str, Any]]:
        return [lane(name, [f"src/pages/{name}.tsx"]) for name in PAGES]

    def admitted(self, result: dict[str, Any]) -> list[str]:
        return [x["id"] for x in result["manifest"]["lanes"]]

    def test_plan_admits_every_independent_lane(self) -> None:
        for flags in ((), ("--full",), ("--full", "--autopilot")):
            result = self.plan(self.pages(), *flags)
            self.assertTrue(result["ok"], (flags, result))
            self.assertEqual(self.admitted(result), list(PAGES), flags)
            self.assertEqual(result["reported"], [], flags)

    def test_the_shared_folder_is_still_reported_for_the_merge(self) -> None:
        found = [c for c in self.plan(self.pages())["feasibility"]["conflicts"] if c["kind"] == "area"]
        self.assertEqual(len(found), 3)
        self.assertEqual({c["routed"] for c in found}, {"merge-order"})

    def test_every_independent_lane_leases(self) -> None:
        path: str = self.write("m.json", manifest(self.pages()))
        for name in PAGES:
            result = self.run_lanes("lease", path, "--lane", name)
            self.assertTrue(result["ok"], result)

    def test_a_shared_file_and_a_dependency_still_keep_lanes_apart(self) -> None:
        lanes = [lane("about", ["src/pages/about.tsx"]), lane("contact", ["src/pages/about.tsx"]),
                 lane("pricing", ["src/pages/pricing.tsx"], depends_on=["about"])]
        result = self.plan(lanes, "--full")
        self.assertEqual(self.admitted(result), ["about"])
        kinds = [r["reasons"][0].split(":")[0] for r in result["reported"]]
        self.assertEqual(kinds, ["files", "depends_on"])

    def test_the_lane_cap_still_holds(self) -> None:
        result = self.plan(self.pages(), "--full", "--max", "2")
        self.assertEqual(self.admitted(result), list(PAGES[:2]))
        self.assertIn("lane cap of 2", result["reported"][0]["reasons"][0])


class RuleTests(unittest.TestCase):
    def test_the_rule_is_written_once(self) -> None:
        rule: str = read(DISCIPLINE)
        for phrase in ("after every finished lane, step or review", "all in one message", "run beside building",
                       "never bundle independent items", "A shared folder is not a reason", "in the plan",
                       "Merging stays one at a time"):
            self.assertIn(phrase, rule)
        for path in (PLUGIN_ROOT / "skills").rglob("*.md"):
            self.assertNotIn("after every finished lane, step or review", path.read_text(encoding="utf-8"), path.name)

    def test_runs_point_to_the_rule(self) -> None:
        for rel in ("skills/autopilot/full-auto.md", "skills/autopilot/phase-0-preflight.md",
                    "skills/autopilot/phase-2-step.md", "skills/dpp/SKILL.md", "skills/run/SKILL.md",
                    "skills/run/phase-2-build.md"):
            self.assertIn("Rule 9.10", read(rel), rel)

    def test_the_scout_count_does_not_hold_back_ready_builders(self) -> None:
        self.assertNotIn("scout's builder count, `max_builders`", read("skills/run/phase-2-build.md"))


if __name__ == "__main__":
    unittest.main()
