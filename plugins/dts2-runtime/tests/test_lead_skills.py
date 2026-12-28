"""A new lead gets the orchestrator's current dts2 plugin, not an older dts2-harness cache."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path
from typing import Any, Final

from helpers import PLUGIN_ROOT

try:
    import tomllib
except ImportError:  # Python 3.10
    tomllib = None  # type: ignore[assignment]

SCRIPT: Final[Path] = PLUGIN_ROOT / "scripts" / "lead_skills.py"


def load() -> Any:
    spec = importlib.util.spec_from_file_location("lead_skills_under_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["lead_skills_under_test"] = module
    spec.loader.exec_module(module)
    return module


def write_plugin(root: Path, name: str, version: str, skills: list[str], repo: str) -> None:
    meta: Path = root / ".claude-plugin"
    meta.mkdir(parents=True)
    (meta / "plugin.json").write_text(json.dumps({
        "name": name, "version": version, "repository": repo,
    }), encoding="utf-8")
    for skill in skills:
        folder: Path = root / "skills" / skill
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(f"---\nname: {skill}\n---\n", encoding="utf-8")


class LeadSkillCase(unittest.TestCase):
    def setUp(self) -> None:
        self.mod = load()
        self.tmp: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.home: Path = Path(self.tmp.name)
        self.plugin: Path = self.home / "src"
        self.repo: str = "https://github.com/Dobeu-tech-eco/dts2-market"
        write_plugin(self.plugin, "dts2", "9.9.9", ["model", "setup"], self.repo)
        user_skill: Path = self.home / ".claude" / "skills" / "grill-me"
        user_skill.mkdir(parents=True)
        (user_skill / "SKILL.md").write_text("---\nname: grill-me\n---\n", encoding="utf-8")
        old: Path = self.home / ".codex" / "plugins" / "cache" / "dts2" / "dts2-harness" / "4.0.0"
        write_plugin(old, "dts2-harness", "4.0.0", ["run"], self.repo)
        (self.home / ".codex" / "config.toml").write_text(
            'model = "gpt-6.1-sol"\n\n[plugins."dts2-harness@dts2"]\nenabled = true\n\n[other]\nkeep = true\n',
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()


class LeadSkillSyncTests(LeadSkillCase):
    def test_gap_names_the_legacy_plugin(self) -> None:
        identity: dict[str, Any] = self.mod.plugin_identity(self.plugin)
        skills: list[str] = self.mod.orchestrator_skill_list(self.plugin, self.home)
        gap: dict[str, Any] | None = self.mod.gap_for("codex", self.home, identity, skills)
        assert gap is not None
        self.assertIn("dts2-harness 4.0.0", gap["reason"])
        self.assertIn("dts2@dts2-market 9.9.9", gap["reason"])
        self.assertIn("grill-me", gap["missing_skills"])
        self.assertIsNone(self.mod.gap_for("claude", self.home, identity, skills))

    def test_sync_installs_dts2_and_disables_the_legacy_id(self) -> None:
        result: dict[str, Any] = self.mod.sync_agent("codex", self.home, self.plugin)
        self.assertTrue(result["updated"])
        installed: Path = self.home / ".codex" / "plugins" / "cache" / "dts2-market" / "dts2" / "9.9.9"
        meta: dict[str, Any] = json.loads((installed / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["name"], "dts2")
        self.assertTrue((installed / "skills" / "model" / "SKILL.md").is_file())
        self.assertTrue((installed / "skills" / "setup" / "SKILL.md").is_file())
        self.assertFalse((installed / "tests").exists())
        overlay: dict[str, Any] = json.loads((installed / ".codex-plugin" / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(overlay["name"], "dts2")
        self.assertTrue((self.home / ".codex" / "skills" / "grill-me" / "SKILL.md").is_file())
        config: str = (self.home / ".codex" / "config.toml").read_text(encoding="utf-8")
        self.assertIn('[plugins."dts2@dts2-market"]\nenabled = true', config)
        self.assertIn('[plugins."dts2-harness@dts2"]\nenabled = false', config)
        self.assertIn('[plugins."dts2@dts2"]\nenabled = false', config)
        self.assertIn('source = "Dobeu-tech-eco/dts2-market"', config)
        self.assertIn("[other]\nkeep = true", config)
        manifest: dict[str, Any] = json.loads((self.home / ".dts2" / "lead-skills" / "codex.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["skills"], ["model", "setup", "grill-me"])
        again: dict[str, Any] = self.mod.sync_agent("codex", self.home, self.plugin)
        self.assertFalse(again["updated"])
        self.assertIsNone(self.mod.gap_for("codex", self.home, self.mod.plugin_identity(self.plugin), manifest["skills"]))

    def test_the_dt_plugin_of_dts2_marketplace_is_left_alone(self) -> None:
        config: Path = self.home / ".codex" / "config.toml"
        config.write_text(config.read_text(encoding="utf-8") + '\n[plugins."dt@dts2"]\nenabled = true\n', encoding="utf-8")
        other: Path = self.home / ".codex" / "plugins" / "cache" / "dts2" / "dt" / "6.8.3"
        write_plugin(other, "dt", "6.8.3", ["run"], self.repo)
        gap: dict[str, Any] | None = self.mod.gap_for("codex", self.home, self.mod.plugin_identity(self.plugin), [])
        assert gap is not None
        self.assertNotIn("dt 6.8.3", gap["reason"])
        self.mod.sync_agent("codex", self.home, self.plugin)
        self.assertIn('[plugins."dt@dts2"]\nenabled = true', config.read_text(encoding="utf-8"))
        self.assertTrue((other / "skills" / "run" / "SKILL.md").is_file())

    def test_other_agents_land_in_the_harness_backend(self) -> None:
        self.mod.sync_agent("gemini", self.home, self.plugin)
        self.assertTrue((self.home / ".dts2" / "agent-plugins" / "gemini" / "plugins" / "cache" / "dts2-market" / "dts2" / "9.9.9").is_dir())
        self.assertFalse((self.home / ".codex" / "plugins" / "cache" / "dts2-market" / "dts2").exists())


class SyncKeepsUserFilesTests(LeadSkillCase):
    """A sync adds and replaces, but the files it replaces are always still on disk afterwards."""

    def setUp(self) -> None:
        super().setUp()
        self.codex: Path = self.home / ".codex"
        self.source: Path = self.home / ".claude" / "skills"

    def put(self, folder: Path, text: str) -> Path:
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(text, encoding="utf-8")
        return folder

    def run_cli(self, *args: str) -> tuple[int, dict[str, Any]]:
        out: io.StringIO = io.StringIO()
        with contextlib.redirect_stdout(out), unittest.mock.patch.dict(os.environ, {"DTS2_CODEX_HOME": ""}):
            code: int = self.mod.main([*args, "--agents", "codex", "--home", str(self.home), "--plugin-root", str(self.plugin)])
        return code, json.loads(out.getvalue())

    def tree(self) -> dict[str, str]:
        return {str(p.relative_to(self.home)): p.read_text(encoding="utf-8") for p in sorted(self.home.rglob("*")) if p.is_file()}

    def test_gaps_lists_what_a_sync_adds_and_replaces(self) -> None:
        self.put(self.source / "notes", "from claude\n")
        self.put(self.codex / "skills" / "notes", "my own\n")
        code, out = self.run_cli("gaps")
        self.assertEqual(code, 0)
        plan: dict[str, Any] = out["behind"][0]["plan"]
        self.assertEqual(plan["plugin"]["action"], "add")
        self.assertEqual(plan["add_skills"], ["grill-me"])
        self.assertEqual([row["name"] for row in plan["replace_skills"]], ["notes"])
        self.assertEqual(plan["replace_skills"][0]["path"], str(self.codex / "skills" / "notes"))
        self.assertEqual(plan["archive"], str(self.codex / "skills-archive"))
        self.assertTrue(plan["config"]["changes"])

    def test_sync_without_apply_prints_the_plan_and_writes_nothing(self) -> None:
        self.put(self.codex / "skills" / "grill-me", "my own\n")
        before: dict[str, str] = self.tree()
        code, out = self.run_cli("sync")
        self.assertNotEqual(code, 0)
        self.assertEqual([row["name"] for row in out["plan"][0]["replace_skills"]], ["grill-me"])
        self.assertIn("--apply", out["next"])
        self.assertEqual(self.tree(), before)

    def test_a_differing_skill_is_archived_before_it_is_replaced(self) -> None:
        mine: Path = self.put(self.codex / "skills" / "grill-me", "my own\n")
        (mine / "extra.txt").write_text("keep me\n", encoding="utf-8")
        code, out = self.run_cli("sync", "--apply")
        self.assertEqual(code, 0)
        moved: Path = Path(out["updated"][0]["archived"][0]["archived_to"])
        self.assertEqual(moved, self.codex / "skills-archive" / "grill-me")
        self.assertEqual((moved / "SKILL.md").read_text(encoding="utf-8"), "my own\n")
        self.assertEqual((moved / "extra.txt").read_text(encoding="utf-8"), "keep me\n")
        self.assertIn("name: grill-me", (mine / "SKILL.md").read_text(encoding="utf-8"))
        self.assertFalse((mine / "extra.txt").exists())

    def test_an_earlier_archive_is_never_replaced(self) -> None:
        self.put(self.codex / "skills-archive" / "grill-me", "older\n")
        self.put(self.codex / "skills" / "grill-me", "my own\n")
        _, out = self.run_cli("sync", "--apply")
        moved: Path = Path(out["updated"][0]["archived"][0]["archived_to"])
        self.assertTrue(moved.name.startswith("grill-me-"))
        self.assertEqual((moved / "SKILL.md").read_text(encoding="utf-8"), "my own\n")
        self.assertEqual((self.codex / "skills-archive" / "grill-me" / "SKILL.md").read_text(encoding="utf-8"), "older\n")

    def test_identical_skills_are_not_written(self) -> None:
        same: Path = self.put(self.codex / "skills" / "grill-me", "---\nname: grill-me\n---\n")
        (same / "tests").mkdir()
        (same / "tests" / "mine.txt").write_text("local\n", encoding="utf-8")
        inode: int = same.stat().st_ino
        _, out = self.run_cli("sync", "--apply")
        self.assertEqual(out["updated"][0]["archived"], [])
        self.assertEqual(same.stat().st_ino, inode)
        self.assertTrue((same / "tests" / "mine.txt").is_file())
        self.assertFalse((self.codex / "skills-archive").exists())

    def test_a_changed_plugin_copy_is_archived(self) -> None:
        self.mod.sync_agent("codex", self.home, self.plugin)
        cached: Path = self.codex / "plugins" / "cache" / "dts2-market" / "dts2" / "9.9.9"
        (cached / "skills" / "model" / "SKILL.md").write_text("edited\n", encoding="utf-8")
        self.put(self.source / "later", "new\n")
        _, out = self.run_cli("sync", "--apply")
        moved: Path = Path(out["updated"][0]["archived"][0]["archived_to"])
        self.assertEqual((moved / "skills" / "model" / "SKILL.md").read_text(encoding="utf-8"), "edited\n")
        self.assertFalse(moved.is_relative_to(self.codex / "plugins" / "cache"))
        self.assertIn("name: model", (cached / "skills" / "model" / "SKILL.md").read_text(encoding="utf-8"))

    @unittest.skipIf(os.name == "nt", "symlinks need rights on Windows")
    def test_a_linked_skills_folder_is_left_alone(self) -> None:
        (self.codex / "skills").symlink_to(self.source)
        code, out = self.run_cli("sync", "--apply")
        self.assertEqual(code, 0)
        self.assertIn("name: grill-me", (self.source / "grill-me" / "SKILL.md").read_text(encoding="utf-8"))
        self.assertTrue((self.codex / "skills").is_symlink())
        self.assertIn("link", out["updated"][0]["skipped"][0]["reason"])

    @unittest.skipIf(os.name == "nt", "symlinks need rights on Windows")
    def test_a_linked_destination_skill_is_left_alone(self) -> None:
        outside: Path = self.put(self.home / "elsewhere", "outside\n")
        (self.codex / "skills").mkdir()
        (self.codex / "skills" / "grill-me").symlink_to(outside)
        _, out = self.run_cli("sync", "--apply")
        self.assertEqual((outside / "SKILL.md").read_text(encoding="utf-8"), "outside\n")
        self.assertTrue((self.codex / "skills" / "grill-me").is_symlink())
        self.assertEqual([row["name"] for row in out["updated"][0]["skipped"]], ["grill-me"])

    @unittest.skipIf(os.name == "nt", "symlinks need rights on Windows")
    def test_a_source_that_links_out_of_the_skills_folder_is_not_copied(self) -> None:
        (self.source / "linked").symlink_to(self.put(self.home / "elsewhere", "outside\n"))
        private: Path = self.home / "private.txt"
        private.write_text("private\n", encoding="utf-8")
        (self.put(self.source / "leaky", "x\n") / "data.txt").symlink_to(private)
        _, out = self.run_cli("sync", "--apply")
        self.assertEqual(sorted(row["name"] for row in out["updated"][0]["skipped"]), ["leaky", "linked"])
        self.assertEqual([p.name for p in (self.codex / "skills").iterdir()], ["grill-me"])
        self.assertEqual(self.run_cli("gaps")[1]["behind"], [], "a skill that can never be copied is not a gap")

    def test_config_keeps_the_other_keys_of_a_table(self) -> None:
        config: Path = self.codex / "config.toml"
        config.write_text('[plugins."dts2-harness@dts2"]\n# why it is on\nenabled = true\ncolor = "red"\n\n[other]\nkeep = true\n',
                          encoding="utf-8")
        self.run_cli("sync", "--apply")
        self.assertIn('[plugins."dts2-harness@dts2"]\n# why it is on\nenabled = false\ncolor = "red"\n\n[other]\nkeep = true\n',
                      config.read_text(encoding="utf-8"))

    def test_config_keeps_a_backup_and_is_written_only_when_it_changes(self) -> None:
        config: Path = self.codex / "config.toml"
        config.chmod(0o600)
        before: str = config.read_text(encoding="utf-8")
        with unittest.mock.patch.object(self.mod.state_io, "atomic_write", wraps=self.mod.state_io.atomic_write) as writer:
            _, out = self.run_cli("sync", "--apply")
        self.assertIn(config.resolve(), [call.args[0] for call in writer.call_args_list])
        backup: Path = Path(out["updated"][0]["config_backup"])
        self.assertEqual(backup.read_text(encoding="utf-8"), before)
        if os.name != "nt":
            self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
        self.put(self.source / "later", "new\n")
        _, out = self.run_cli("sync", "--apply")
        self.assertIsNone(out["updated"][0]["config_backup"])
        self.assertEqual(len(list(self.codex.glob("config.toml.bak-*"))), 1)


class ConfigEditTests(LeadSkillCase):
    """config.toml is edited key by key, never into an invalid file, and the plan says what changes."""

    def setUp(self) -> None:
        super().setUp()
        self.codex: Path = self.home / ".codex"
        self.config: Path = self.codex / "config.toml"

    def cli(self, *args: str) -> tuple[int, dict[str, Any]]:
        return SyncKeepsUserFilesTests.run_cli(self, *args)  # type: ignore[arg-type]

    def apply(self, text: str) -> tuple[str, dict[str, Any]]:
        self.config.write_text(text, encoding="utf-8")
        _, out = self.cli("sync", "--apply")
        return self.config.read_text(encoding="utf-8"), out["updated"][0]

    def test_every_legal_header_spelling_is_the_same_table(self) -> None:
        for header in ('[plugins."dts2@dts2-market"] # mine', '[ plugins . "dts2@dts2-market" ]', "[plugins.'dts2@dts2-market']",
                       '  ["plugins"."dts2@dts2-market"]  '):
            with self.subTest(header):
                after, _ = self.apply(f'{header}\ncolor = "red"\n')
                self.assertIn(f'{header}\nenabled = true\ncolor = "red"\n', after)
                self.assertEqual(after.count("dts2@dts2-market"), 1)
                if tomllib:
                    self.assertTrue(tomllib.loads(after)["plugins"]["dts2@dts2-market"]["enabled"])

    def test_a_form_that_cannot_be_edited_changes_nothing(self) -> None:
        for text in ('plugins."dts2@dts2-market".color = "red"\n', 'plugins = { "dts2@dts2-market" = { color = "red" } }\n',
                     '[plugins]\n"dts2@dts2-market" = { color = "red" }\n', "model = \n"):
            with self.subTest(text):
                after, result = self.apply(text)
                self.assertEqual(after, text)
                self.assertFalse(result["updated"])
                self.assertTrue(result["partial"])
                self.assertIn("config.toml", result["reason"])
                self.assertFalse((self.home / ".dts2" / "lead-skills" / "codex.json").exists())

    def test_the_plan_lists_each_changed_key(self) -> None:
        self.config.write_text('[plugins."dts2-harness@dts2"]\nenabled = true # why\n', encoding="utf-8")
        _, out = self.cli("sync")
        rows: dict[str, tuple[str | None, str]] = {
            row["key"]: (row["old"], row["new"]) for row in out["plan"][0]["config"]["changed"]}
        self.assertEqual(rows['plugins."dts2@dts2-market".enabled'], (None, "true"))
        self.assertEqual(rows['plugins."dts2-harness@dts2".enabled'], ("true", "false"))
        self.assertEqual(rows["marketplaces.dts2-market.source"], (None, '"Dobeu-tech-eco/dts2-market"'))
        self.cli("sync", "--apply")
        self.assertIn("enabled = false # why\n", self.config.read_text(encoding="utf-8"))

    def test_an_existing_marketplace_source_is_left_alone(self) -> None:
        table: str = '[marketplaces.dts2-market]\nsource_type = "local"\nsource = "/srv/mine"\n'
        after, _ = self.apply(table)
        self.assertIn(table, after)
        self.assertNotIn("Dobeu-tech-eco", after)
        self.assertNotIn("ref =", after)

    def test_a_plugin_the_user_switched_off_stays_off(self) -> None:
        off: str = '[plugins."dts2@dts2-market"]\nenabled = false  # I switched it off\n'
        self.config.write_text(off + '\n[plugins."dts2-harness@dts2"]\nenabled = true\n', encoding="utf-8")
        _, out = self.cli("sync")
        self.assertTrue(any("switched off" in note for note in out["plan"][0]["config"]["kept"]))
        self.assertNotIn('plugins."dts2-harness@dts2".enabled', [r["key"] for r in out["plan"][0]["config"]["changed"]])
        self.cli("sync", "--apply")
        after: str = self.config.read_text(encoding="utf-8")
        self.assertIn(off, after)
        self.assertIn('[plugins."dts2-harness@dts2"]\nenabled = true\n', after)


class SkippedInstallTests(LeadSkillCase):
    @unittest.skipIf(os.name == "nt", "symlinks need rights on Windows")
    def test_a_skipped_plugin_install_changes_no_config_or_manifest(self) -> None:
        codex: Path = self.home / ".codex"
        cache: Path = codex / "plugins" / "cache" / "dts2-market"
        (self.home / "elsewhere").mkdir()
        cache.mkdir(parents=True, exist_ok=True)
        (cache / "dts2").symlink_to(self.home / "elsewhere")
        before: str = (codex / "config.toml").read_text(encoding="utf-8")
        code, out = SyncKeepsUserFilesTests.run_cli(self, "sync")  # type: ignore[arg-type]
        self.assertFalse(out["plan"][0]["config"]["changes"])
        code, out = SyncKeepsUserFilesTests.run_cli(self, "sync", "--apply")  # type: ignore[arg-type]
        result: dict[str, Any] = out["updated"][0]
        self.assertEqual(code, 0)
        self.assertFalse(result["updated"])
        self.assertTrue(result["partial"])
        self.assertEqual((codex / "config.toml").read_text(encoding="utf-8"), before)
        self.assertFalse((self.home / ".dts2" / "lead-skills" / "codex.json").exists())
        self.assertEqual(list((self.home / "elsewhere").iterdir()), [])


class OnePlanTests(LeadSkillCase):
    def cli(self, *args: str) -> tuple[int, dict[str, Any]]:
        return SyncKeepsUserFilesTests.run_cli(self, *args)  # type: ignore[arg-type]

    def test_a_changed_personal_skill_is_planned_and_copied(self) -> None:
        self.cli("sync", "--apply")
        source: Path = self.home / ".claude" / "skills" / "grill-me" / "SKILL.md"
        source.write_text("v2\n", encoding="utf-8")
        _, out = self.cli("gaps")
        self.assertEqual([r["name"] for r in out["behind"][0]["plan"]["replace_skills"]], ["grill-me"])
        self.assertIn("grill-me", out["behind"][0]["reason"])
        _, out = self.cli("sync")
        self.assertEqual([r["name"] for r in out["plan"][0]["replace_skills"]], ["grill-me"])
        _, out = self.cli("sync", "--apply")
        self.assertTrue(out["updated"][0]["updated"])
        self.assertEqual((self.home / ".codex" / "skills" / "grill-me" / "SKILL.md").read_text(encoding="utf-8"), "v2\n")

    def test_an_empty_plan_writes_nothing(self) -> None:
        self.cli("sync", "--apply")
        cache: Path = self.home / ".codex" / "plugins" / "cache" / "dts2-market" / "dts2"
        (cache / "9.9.9").rename(cache / "renamed")

        def tree() -> list[str]:
            return sorted(str(p) for p in self.home.rglob("*"))

        _, out = self.cli("sync")
        planned: bool = bool(out["plan"])
        before: list[str] = tree()
        _, out = self.cli("sync", "--apply")
        self.assertEqual(planned, out["updated"][0]["updated"])
        self.assertEqual(planned, tree() != before)


class SkillInstructionTests(unittest.TestCase):
    def test_model_setup_and_onboard_call_the_sync(self) -> None:
        model: str = (PLUGIN_ROOT / "skills" / "model" / "SKILL.md").read_text(encoding="utf-8")
        setup: str = (PLUGIN_ROOT / "skills" / "setup" / "phase-1-interview-a.md").read_text(encoding="utf-8")
        onboard: str = (PLUGIN_ROOT / "skills" / "onboard" / "SKILL.md").read_text(encoding="utf-8")
        for text in (model, setup, onboard):
            self.assertIn("lead_skills.py", text)
        self.assertIn("sync --agents", model)

    def test_onboard_and_setup_ask_before_the_sync_writes(self) -> None:
        for rel in (("setup", "phase-1-interview-a.md"), ("onboard", "SKILL.md")):
            text: str = PLUGIN_ROOT.joinpath("skills", *rel).read_text(encoding="utf-8")
            self.assertIn('lead_skills.py" gaps --agents', text, rel)
            self.assertIn('--home "$HOME" --apply`', text, rel)
            self.assertIn("Update them? yes / no (default no)", text, rel)
            self.assertIn("skills-archive", text, rel)
            for silent in ("sync is silent", "without asking"):
                self.assertNotIn(silent, text, rel)


if __name__ == "__main__":
    unittest.main()
