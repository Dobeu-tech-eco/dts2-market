"""ship_guard.py: turns off Claude Code's built-in /ship (skill `ship-local`) in a repository's committed settings."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Final

from helpers import PLUGIN_ROOT
from skill_text import read_rel

sys.path.insert(0, str(PLUGIN_ROOT / "scripts"))
import ship_guard  # noqa: E402

SCRIPT: Final[Path] = PLUGIN_ROOT / "scripts" / "ship_guard.py"


def write_settings(repo: Path, data: Any, name: str = "settings.json") -> Path:
    path: Path = repo / ".claude" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return path


class ShipGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_missing_file_is_not_guarded_then_apply_creates_it(self) -> None:
        self.assertFalse(ship_guard.check(self.repo)["guarded"])
        self.assertTrue(ship_guard.apply(self.repo)["changed"])
        data = json.loads((self.repo / ".claude" / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(data, {"skillOverrides": {"ship-local": "off"}})
        self.assertTrue(ship_guard.check(self.repo)["guarded"])

    def test_apply_keeps_other_keys_and_overrides(self) -> None:
        write_settings(self.repo, {"permissions": {"deny": ["Bash(gh pr merge *)"]},
                                   "skillOverrides": {"deploy": "off", "ship-local": "on"}})
        self.assertTrue(ship_guard.apply(self.repo)["changed"])
        data = json.loads((self.repo / ".claude" / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(data["permissions"], {"deny": ["Bash(gh pr merge *)"]})
        self.assertEqual(data["skillOverrides"], {"deploy": "off", "ship-local": "off"})

    def test_apply_is_idempotent(self) -> None:
        ship_guard.apply(self.repo)
        self.assertFalse(ship_guard.apply(self.repo)["changed"])

    def test_apply_reports_local_settings_that_undo_it(self) -> None:
        write_settings(self.repo, {"skillOverrides": {"ship-local": "on"}}, "settings.local.json")
        result = ship_guard.apply(self.repo)
        self.assertTrue(result["changed"])
        self.assertFalse(result["guarded"])
        self.assertIn("settings.local.json", result["reason"])
        self.assertEqual(ship_guard.main(["apply", "--repo", str(self.repo)]), 1)

    def test_apply_keeps_non_ascii_text(self) -> None:
        path = write_settings(self.repo, {"note": "café"})
        ship_guard.apply(self.repo)
        self.assertIn("café", path.read_text(encoding="utf-8"))

    def test_non_object_skill_overrides_is_left_alone(self) -> None:
        path = write_settings(self.repo, {"skillOverrides": ["ship-local"]})
        before = path.read_text(encoding="utf-8")
        result = ship_guard.apply(self.repo)
        self.assertIn("error", result)
        self.assertEqual(path.read_text(encoding="utf-8"), before)

    def test_invalid_file_is_left_alone(self) -> None:
        path = write_settings(self.repo, "[1, 2")
        result = ship_guard.apply(self.repo)
        self.assertIn("error", result)
        self.assertEqual(path.read_text(encoding="utf-8"), "[1, 2")
        self.assertFalse(ship_guard.check(self.repo)["guarded"])

    def test_local_settings_turning_it_back_on_is_reported(self) -> None:
        ship_guard.apply(self.repo)
        write_settings(self.repo, {"skillOverrides": {"ship-local": "on"}}, "settings.local.json")
        result = ship_guard.check(self.repo)
        self.assertFalse(result["guarded"])
        self.assertIn("settings.local.json", result["reason"])

    def test_cli_exit_codes(self) -> None:
        def run(cmd: str) -> int:
            return subprocess.run([sys.executable, "-I", str(SCRIPT), cmd, "--repo", str(self.repo)],
                                  capture_output=True, text=True).returncode
        self.assertEqual(run("check"), 1)
        self.assertEqual(run("apply"), 0)
        self.assertEqual(run("check"), 0)


class ShipGuardWiringTests(unittest.TestCase):
    def test_setup_offers_the_guard(self) -> None:
        text = read_rel("skills/setup/phase-2-scaffold.md")
        self.assertIn("ship_guard.py", text)
        self.assertIn("ship-local", text)

    def test_ship_pre_check_runs_the_guard(self) -> None:
        self.assertIn("ship_guard.py", read_rel("skills/deliver/SKILL.md"))

    def test_old_ship_name_is_a_user_only_alias_for_deliver(self) -> None:
        text = read_rel("skills/ship/SKILL.md")
        self.assertIn("disable-model-invocation: true", text)
        self.assertIn("run the `/dts2:deliver` skill", text)
        self.assertIn("name: deliver\n", read_rel("skills/deliver/SKILL.md"))

    def test_marketplace_repo_is_guarded(self) -> None:
        self.assertTrue(ship_guard.check(PLUGIN_ROOT.parent.parent)["guarded"])


if __name__ == "__main__":
    unittest.main()
