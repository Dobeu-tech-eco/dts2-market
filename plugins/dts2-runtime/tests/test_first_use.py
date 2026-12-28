"""First use from a clean machine: the installer, env-detect, doctor, machine-prep defaults and the entry skills."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Final

from helpers import PLUGIN_ROOT

REPO_ROOT: Final[Path] = PLUGIN_ROOT.parent.parent
SCRIPTS: Final[Path] = PLUGIN_ROOT / "scripts"
INSTALL_SH: Final[Path] = REPO_ROOT / "install.sh"


def read(rel: str) -> str:
    return (PLUGIN_ROOT / rel).read_text(encoding="utf-8")


def run(args: list[str], env: dict[str, str], cwd: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, capture_output=True, text=True, env=env, cwd=cwd, check=False)


@unittest.skipUnless(os.name == "posix" and INSTALL_SH.is_file(), "needs bash and the marketplace checkout")
class InstallShTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="dts2-install-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.src = self.tmp / "checkout"
        for rel in ("plugins/dts2-runtime/hooks/a.sh", "plugins/dts2-runtime/scripts/env-detect.py",
                    "plugins/dts2-runtime/sdk/a.py"):
            (self.src / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.src / rel).write_text("", encoding="utf-8")
        shutil.copy2(INSTALL_SH, self.src / "install.sh")
        self.dest = self.tmp / "home" / "market"

    def install(self, script_dir: Path, dest: Path | None = None) -> subprocess.CompletedProcess[str]:
        return self.install_with(script_dir, DTS2_INSTALL_DIR=str(dest or self.dest))

    def install_with(self, script_dir: Path, **variables: str) -> subprocess.CompletedProcess[str]:
        env = {k: v for k, v in os.environ.items() if k not in ("DTS2_HOME", "DTS2_INSTALL_DIR")}
        env.update({"HOME": str(self.tmp / "home"), **variables})
        return run(["bash", str(script_dir / "install.sh")], env)

    def test_the_state_folder_variable_is_not_the_install_folder(self) -> None:
        state = self.tmp / "state"
        state.mkdir()
        (state / "composio.json").write_text("{}", encoding="utf-8")
        done = self.install_with(self.src, DTS2_HOME=str(state))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual([p.name for p in state.iterdir()], ["composio.json"])
        self.assertTrue((self.tmp / "home" / ".dts2" / "marketplace" / "install.sh").is_file())

    def test_an_existing_copy_under_dts2_home_is_still_updated(self) -> None:
        (self.dest / ".claude-plugin").mkdir(parents=True)
        (self.dest / ".claude-plugin" / "marketplace.json").write_text("{}", encoding="utf-8")
        done = self.install_with(self.src, DTS2_HOME=str(self.dest))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue((self.dest / "install.sh").is_file())
        self.assertIn("DTS2_INSTALL_DIR", done.stdout)
        self.assertFalse((self.tmp / "home" / ".dts2" / "marketplace").exists())

    def test_running_the_installed_copy_keeps_it(self) -> None:
        self.assertEqual(self.install(self.src).returncode, 0)
        again = self.install(self.dest)
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertTrue((self.dest / "install.sh").is_file())
        self.assertEqual([p.name for p in self.dest.parent.iterdir()], ["market"])
        self.assertIn("already the installed copy", again.stdout)

    def test_a_rerun_says_where_the_old_copy_went(self) -> None:
        self.install(self.src)
        again = self.install(self.src)
        backups = [p for p in self.dest.parent.iterdir() if p.name.startswith("market.bak-")]
        self.assertEqual(len(backups), 1)
        self.assertIn(str(backups[0]), again.stdout)

    def test_refuses_a_destination_inside_the_checkout(self) -> None:
        done = self.install(self.src, self.src / "copy")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("inside", done.stderr)
        self.assertFalse((self.src / "copy").exists())


class ConfigDirTests(unittest.TestCase):
    """A user with CLAUDE_CONFIG_DIR keeps settings there, not in ~/.claude."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="dts2-config-dir-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.config = self.tmp / "cfg"
        self.config.mkdir()
        self.env = {**os.environ, "HOME": str(self.tmp), "CLAUDE_CONFIG_DIR": str(self.config)}

    def test_env_detect_reports_the_config_dir(self) -> None:
        done = run([sys.executable, "-I", str(SCRIPTS / "env-detect.py")], self.env)
        self.assertEqual(json.loads(done.stdout)["liveClaudeHome"], str(self.config))

    def test_machine_prep_audits_the_config_dir(self) -> None:
        done = run([sys.executable, "-I", str(SCRIPTS / "machine-prep.py"), "audit"], self.env, str(self.tmp))
        self.assertEqual(json.loads(done.stdout)["claudeHome"], str(self.config))

    def test_an_explicit_home_still_wins(self) -> None:
        done = run([sys.executable, "-I", str(SCRIPTS / "machine-prep.py"), "audit", "--home", str(self.tmp)],
                   self.env, str(self.tmp))
        self.assertEqual(json.loads(done.stdout)["claudeHome"], str(self.tmp / ".claude"))


class BlueprintDefaultTests(unittest.TestCase):
    def profile(self) -> dict:
        return json.loads(read("profiles/blueprint.json"))

    def test_budget_allows_the_plugins_own_agents(self) -> None:
        roles = len(list((PLUGIN_ROOT / "agents").glob("*.md")))
        self.assertGreaterEqual(self.profile()["budget"]["claudePluginAgents"], roles)
        self.assertIn(f"Budget is {roles}", read("skills/machine-prep/SKILL.md"))

    def test_plan_never_enables_a_plugin_that_is_not_installed(self) -> None:
        sys.path.insert(0, str(SCRIPTS))
        import _load
        tiers = _load.load("prep-tiers")
        profile = {"claude": {"enabledPlugins": ["dt@dts2", "absent@mkt", "off@mkt"]}}
        settings = {"enabledPlugins": {"dt@dts2": True}}
        for tier in ("standard", "strict"):
            plan = tiers.tier_plan(settings, profile, [], {}, tier, installed={"dt@dts2", "off@mkt"})
            flags = plan["settings"]["enabledPlugins"]
            self.assertNotIn("absent@mkt", flags, tier)
            self.assertTrue(flags["off@mkt"], tier)


class EntrySkillTests(unittest.TestCase):
    def test_onboard_lists_every_role_and_skill(self) -> None:
        text = read("skills/onboard/SKILL.md")
        for role in sorted(p.stem for p in (PLUGIN_ROOT / "agents").glob("*.md")):
            self.assertIn(f"- `{role}` ", text, role)
        for skill in sorted(p.parent.name for p in (PLUGIN_ROOT / "skills").glob("*/SKILL.md")):
            if skill not in ("onboard", "ship"):
                self.assertIn(f"| `{skill}` |", text, skill)
        self.assertNotIn("dts2 harness —", text)

    def test_machine_prep_points_at_nothing_a_user_does_not_have(self) -> None:
        text = read("skills/machine-prep/SKILL.md")
        for gone in ("blueprint repo", "apply.ps1", "dts2-harness's own team"):
            self.assertNotIn(gone, text)

    def test_setup_ends_with_a_next_step(self) -> None:
        text = read("skills/setup/phase-2-scaffold.md")
        self.assertIn("## What next", text)
        self.assertIn("/dt:run <task>", text)
        self.assertIn("first push", text)


class BlueprintProfileTests(unittest.TestCase):
    def test_profile_points_at_no_outside_repository(self) -> None:
        raw = (PLUGIN_ROOT / "profiles" / "blueprint.json").read_text(encoding="utf-8")
        self.assertNotIn("source", json.loads(raw))
        self.assertNotIn("origin.cursor.com", raw)


if __name__ == "__main__":
    unittest.main()
