"""The plugin is `dts2@dts2-market`. Ids from before 5.0 are old versions; `dt@dts2` is the separate plugin of dts2-marketplace."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from typing import Final


from helpers import PLUGIN_ROOT
from test_skills_check import Fixture

OLD_IDS: Final[tuple[str, ...]] = ("dts2@dts2", "dts2-harness@dts2")


def load_script(name: str) -> ModuleType:
    import importlib.util
    import sys
    scripts = str(PLUGIN_ROOT / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    spec = importlib.util.spec_from_file_location(name.replace("-", "_") + "_b44", PLUGIN_ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class LegacyPluginIdTests(unittest.TestCase):
    def test_the_plugin_and_its_marketplace_have_their_own_names(self) -> None:
        import json
        plugin = json.loads((PLUGIN_ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        market = json.loads((PLUGIN_ROOT.parents[1] / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
        self.assertEqual(plugin["name"], "dts2")
        self.assertEqual(market["name"], "dts2-market")
        self.assertNotIn("renames", market)  # an installed `dt` is another plugin and must not be moved here
        self.assertEqual([p["name"] for p in market["plugins"]], ["dts2"])

    def test_keep_list_with_old_id_is_not_updated_as_an_extra_plugin(self) -> None:
        fx = Fixture("plugins:\n  - dts2@dts2\n  - dts2-harness@dts2\n  - impeccable@impeccable\n")
        out = fx.run("--fix", "--no-upstream")
        log = fx.log("claude")
        for old in OLD_IDS:
            self.assertNotIn(f"plugin update {old}", log)
        self.assertIn("plugin update impeccable@impeccable", log)
        self.assertEqual(out["harness"]["plugins_updated"], ["impeccable@impeccable"])

    def test_old_keep_entries_do_not_protect_the_old_install_from_machine_prep(self) -> None:
        mod = load_script("machine-prep")
        project = Path(tempfile.mkdtemp(prefix="dts2-legacy-keep-"))
        (project / ".harness").mkdir()
        (project / ".harness" / "keep.yaml").write_text(
            "plugins:\n  - dts2@dts2\n  - dts2@dts2-market\n  - dt@dts2\n  - dts2-harness@dts2\n", encoding="utf-8")
        merged = mod.with_keep_list({"requiredByHarness": []}, project)
        self.assertEqual(merged["requiredByHarness"], ["dts2@dts2-market", "dt@dts2"])

    def test_a_newer_version_is_looked_up_in_this_marketplace_only(self) -> None:
        import json
        mod = load_script("skills-check")
        home = Path(tempfile.mkdtemp(prefix="dts2-published-"))
        for market, version in (("dts2", "6.8.3"), ("dts2-market", "7.1.0")):
            manifest = home / ".claude" / "plugins" / "marketplaces" / market / "plugins" / "dts2-runtime" / ".claude-plugin" / "plugin.json"
            manifest.parent.mkdir(parents=True)
            manifest.write_text(json.dumps({"version": version}), encoding="utf-8")
        self.assertEqual(mod.published_version(home, home, False), "7.1.0")

    def test_composio_never_offers_to_disable_the_harness_under_any_of_its_names(self) -> None:
        mod = load_script("composio-setup")
        for item in ("dts2@dts2-market", "dt@dts2", "dts2@dts2", "dts2-harness@dts2"):
            self.assertEqual(mod.exclusion_reason(item, [], []), "dts2", item)
        self.assertIsNone(mod.exclusion_reason("other@dts2", [], []))


if __name__ == "__main__":
    unittest.main()


class ResumePointerMigrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.mod: ModuleType = load_script("agent-memory")
        self.tmp = tempfile.TemporaryDirectory()
        self.path: Path = Path(self.tmp.name) / "CLAUDE.md"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_an_older_resume_pointer_is_rewritten_and_user_text_kept(self) -> None:
        old_block: str = self.mod.managed_block("demo").replace("/dts2:run resume", "/dt:run resume")
        user_text: str = "# Mine\n\nRun /dt:run resume by hand if you like.\n\n"
        self.path.write_text(user_text + old_block, encoding="utf-8")
        self.assertEqual(self.mod.sync_file(self.path, "demo"), "migrated")
        text: str = self.path.read_text(encoding="utf-8")
        self.assertTrue(text.startswith(user_text))
        self.assertIn("(resume with /dts2:run resume)", text)
        self.assertEqual(text.count(self.mod.START_MARKER), 1)
        self.assertEqual(self.mod.sync_file(self.path, "demo"), "unchanged")

    def test_current_block_is_left_alone(self) -> None:
        self.path.write_text(self.mod.managed_block("demo"), encoding="utf-8")
        self.assertEqual(self.mod.sync_file(self.path, "demo"), "unchanged")
