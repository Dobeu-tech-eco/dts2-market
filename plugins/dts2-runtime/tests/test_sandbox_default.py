"""The OS sandbox is opt-in: off for the unattended profile and for workers unless `sandbox: opt_in: true` is in
.harness/config.yaml. Without the opt-in nothing probes, asks, warns or stops because of it."""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Final
from unittest import mock

from helpers import PLUGIN_ROOT

sys.path.insert(0, str(PLUGIN_ROOT / "scripts"))
import approvals  # noqa: E402
import doctor  # noqa: E402
import son_launch  # noqa: E402
import unattended  # noqa: E402
from lanes import supervisor  # noqa: E402

STAMP: Final[str] = "20261229-1"
OFF: Final[dict[str, bool]] = {"enabled": False}
ON: Final[dict[str, bool]] = {"enabled": True, "failIfUnavailable": True, "allowUnsandboxedCommands": True}
LEGACY: Final[dict[str, bool]] = {"enabled": True, "failIfUnavailable": True, "allowUnsandboxedCommands": False}
RELAXED: Final[dict[str, bool]] = {"enabled": False, "failIfUnavailable": False, "allowUnsandboxedCommands": True}
BROKEN: Final[str] = "sandbox probe failed: bwrap exit 1: bwrap: setting up uid map: Permission denied"
PASSED: Final[dict[str, Any]] = {"code": 0, "stdout": "", "stderr": ""}
MANIFEST: Final[dict[str, Any]] = {"stamp": STAMP, "lanes": [{"id": "a"}]}


class Repo(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="dts2-optin-")).resolve()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.local = self.root / ".claude" / "settings.local.json"
        self.local.parent.mkdir(parents=True)
        (self.root / ".harness" / "runs" / STAMP).mkdir(parents=True)
        self.record = self.root / unattended.SANDBOX_FALLBACK_REL

    def opt_in(self, value: str = "true") -> None:
        (self.root / ".harness" / "config.yaml").write_text(f"sandbox:\n  opt_in: {value}   # a comment\n", encoding="utf-8")

    def write_local(self, settings: dict[str, Any]) -> None:
        self.local.write_text(json.dumps(settings), encoding="utf-8")

    def saved(self) -> dict[str, Any]:
        settings: dict[str, Any] = json.loads(self.local.read_text(encoding="utf-8"))
        return settings

    def ensure(self, reason: str | None = None) -> tuple[dict[str, Any], mock.MagicMock]:
        with mock.patch.object(unattended, "prepare_sandbox", return_value=reason) as probe, \
                mock.patch.object(Path, "home", return_value=self.root / "h"):
            return unattended.ensure_run_profile(self.root), probe

    def apply(self) -> dict[str, Any]:
        return unattended.apply("local", self.root, self.root / "h", False)


class HeadProfile(Repo):
    def test_the_default_profile_has_the_sandbox_off_with_no_probe_and_no_approval(self) -> None:
        for windows in (False, True):
            self.local.unlink(missing_ok=True)
            with mock.patch.object(unattended.portable, "IS_WINDOWS", windows):
                result, probe = self.ensure(BROKEN)
            probe.assert_not_called()
            self.assertEqual(self.saved()["sandbox"], OFF)
            self.assertIsNone(result["sandbox_relaxed"])
            self.assertIsNone(result["sandbox_fallback"])
            self.assertFalse(self.record.exists())
            self.assertNotIn("dts2_approvals", self.saved())

    def test_a_repo_set_up_before_the_opt_in_existed_loses_the_sandbox(self) -> None:
        """Every setup before 7.1.0 wrote `enabled: true`, and the profile then wrote the strict block."""
        (self.root / ".harness" / "config.yaml").write_text("sandbox:\n  enabled: true            # sons run in the Claude Code sandbox\n", encoding="utf-8")
        self.local.parent.mkdir(exist_ok=True)
        self.local.write_text(json.dumps({"sandbox": ON}), encoding="utf-8")
        _, probe = self.ensure(BROKEN)
        probe.assert_not_called()
        self.assertEqual(self.saved()["sandbox"], OFF)

    def test_the_opt_in_writes_the_sandbox_block(self) -> None:
        self.opt_in()
        _, probe = self.ensure()
        probe.assert_called_once()
        self.assertEqual(self.saved()["sandbox"], ON)

    def test_turning_the_opt_in_on_and_off_again_follows_the_config(self) -> None:
        self.ensure()
        self.opt_in()
        self.ensure()
        self.assertEqual(self.saved()["sandbox"], ON)
        self.opt_in("false")
        self.ensure()
        self.assertEqual(self.saved()["sandbox"], OFF)

    def test_each_block_an_older_harness_wrote_becomes_the_default(self) -> None:
        for old in (ON, LEGACY, RELAXED):
            for migrate in (self.apply, self.ensure):
                self.write_local({"sandbox": dict(old), "model": "opus"})
                migrate()
                self.assertEqual(self.saved()["sandbox"], OFF, old)
                self.assertEqual(self.saved()["model"], "opus")

    def test_a_recorded_block_is_ours_and_keeps_the_keys_a_person_added(self) -> None:
        extra = {"network": {"allowedDomains": ["x.test"]}}
        old = {"enabled": True, "failIfUnavailable": False, "allowUnsandboxedCommands": True, **extra}  # 5.10.10 relaxed shape
        self.write_local({"sandbox": old})
        unattended.write_fallback_record(self.root, "old", self.local, old)
        self.apply()
        self.assertEqual(self.saved()["sandbox"], {**OFF, **extra})
        self.assertFalse(self.record.exists())

    def test_a_block_a_person_wrote_stays_untouched(self) -> None:
        for mine in ({"enabled": True}, {**LEGACY, "network": {"allowedDomains": ["x.test"]}}, {"network": {"allowedDomains": []}},
                     {"enabled": False, "allowUnsandboxedCommands": False},
                     {"enabled": False, "failIfUnavailable": True, "allowUnsandboxedCommands": False}):
            self.write_local({"sandbox": mine})
            self.apply()
            self.ensure()
            self.assertEqual(self.saved()["sandbox"], mine)

    def test_full_auto_off_leaves_no_sandbox_block_of_ours(self) -> None:
        for before in ({}, {"permissions": {"defaultMode": "acceptEdits"}}):
            self.write_local(before)
            self.apply()
            self.assertTrue(unattended.remove_profile(self.root))
            self.assertNotIn("sandbox", self.saved())
            self.assertFalse(unattended.remove_profile(self.root))

    def test_a_broken_opted_in_sandbox_says_how_to_turn_it_off(self) -> None:
        self.opt_in()
        with mock.patch.object(unattended.portable, "IS_WINDOWS", False), self.assertRaises(unattended.ProfileError) as caught:
            self.ensure(BROKEN)
        self.assertIn("Remove `opt_in: true` under `sandbox:` in .harness/config.yaml", str(caught.exception))
        self.assertNotIn("unsafe_no_sandbox", str(caught.exception))

    def test_full_auto_goes_on_when_the_probe_is_nested_and_keeps_the_sandbox(self) -> None:
        self.opt_in()
        with mock.patch.object(unattended, "nested_sandbox", return_value=True), mock.patch.object(approvals, "full_auto", return_value=True):
            self.ensure(BROKEN)
        self.assertEqual(self.saved()["sandbox"], ON)


class OldBlock(Repo):
    """Where the sandbox cannot start, the old strict block stops every shell command, `ensure-run` too: only a hook can take it out."""

    def session_start(self) -> str:
        env = {key: value for key, value in os.environ.items() if key != "DTS2_SON"}
        done = subprocess.run(["bash", str(PLUGIN_ROOT / "hooks" / "session-lessons.sh")], input='{"source": "startup"}', cwd=self.root, text=True,
                              env={**env, "CLAUDE_PLUGIN_ROOT": str(PLUGIN_ROOT), "CLAUDE_PROJECT_DIR": str(self.root)}, capture_output=True, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def old_repo(self) -> None:
        (self.root / ".harness" / "config.yaml").write_text("sandbox:\n  enabled: true\n", encoding="utf-8")
        self.write_local({"sandbox": LEGACY, "permissions": {"allow": ["Bash(make *)"]}})

    def test_a_session_start_takes_it_out_after_a_backup(self) -> None:
        self.old_repo()
        self.assertIn("turned off the OS sandbox", self.session_start())
        self.assertEqual(self.saved(), {"sandbox": OFF, "permissions": {"allow": ["Bash(make *)"]}})
        backups = list(self.local.parent.glob("settings.local.json.bak-*"))
        self.assertEqual([json.loads(path.read_text())["sandbox"] for path in backups], [LEGACY])
        self.assertNotIn("sandbox", self.session_start(), "said once")

    def test_typing_full_auto_takes_it_out_before_the_run(self) -> None:
        self.old_repo()
        with mock.patch.object(approvals, "started_by_agent", return_value=False), mock.patch.dict(os.environ):
            os.environ.pop("DTS2_SON", None)
            approvals.full_auto_from_prompt("/dts2:fullauto", self.root)
        self.assertEqual(self.saved()["sandbox"], OFF)

    def test_an_opt_in_and_a_block_of_the_persons_own_stay(self) -> None:
        self.write_local({"sandbox": LEGACY})
        self.opt_in()
        self.session_start()
        self.assertEqual(self.saved()["sandbox"], LEGACY)
        self.opt_in("false")
        own = {"enabled": True, "network": {"allowedDomains": ["example.com"]}}
        self.write_local({"sandbox": own})
        self.session_start()
        self.assertEqual(self.saved()["sandbox"], own)

    def test_the_opt_in_never_changes_a_block_of_the_persons_own(self) -> None:
        self.opt_in()
        for own in ({"enabled": False, "allowUnsandboxedCommands": False}, {"enabled": True, "network": {"allowedDomains": ["example.com"]}}):
            for reason in (None, BROKEN):
                with self.subTest(own=own, reason=reason):
                    self.write_local({"sandbox": own, "dts2_approvals": {"merge_policy": ["full-auto"]}})
                    self.ensure(reason)
                    self.assertEqual(self.saved()["sandbox"], own)

    def test_a_block_in_the_shared_settings_is_overridden_and_the_shared_file_stays(self) -> None:
        shared = self.local.with_name("settings.json")
        for block in (ON, LEGACY):
            with self.subTest(block=block):
                shared.write_text(json.dumps({"sandbox": block}), encoding="utf-8")
                self.local.unlink(missing_ok=True)
                self.assertIn("sandbox", self.session_start())
                self.assertEqual(self.saved(), {"sandbox": OFF})
                self.assertEqual(json.loads(shared.read_text(encoding="utf-8")), {"sandbox": block})
                self.assertNotIn("sandbox", self.session_start(), "once is enough")

    def test_full_auto_off_keeps_a_shared_block_overridden(self) -> None:
        self.local.with_name("settings.json").write_text(json.dumps({"sandbox": ON}), encoding="utf-8")
        self.assertTrue(approvals.grant(self.root, approvals.MERGE_POLICY_KIND, approvals.FULL_AUTO))
        self.ensure()
        approvals.turn_off_full_auto(self.root)
        self.assertEqual(self.saved()["sandbox"], OFF)

    def test_a_shared_block_stays_under_the_opt_in_and_when_it_is_the_persons_own(self) -> None:
        shared = self.local.with_name("settings.json")
        shared.write_text(json.dumps({"sandbox": {**ON, "network": {"allowedDomains": ["example.com"]}}}), encoding="utf-8")
        self.assertFalse(unattended.drop_old_sandbox(self.root))
        shared.write_text(json.dumps({"sandbox": ON}), encoding="utf-8")
        self.write_local({"sandbox": {"enabled": True}})  # the person's own answer for this checkout
        self.assertFalse(unattended.drop_old_sandbox(self.root))
        self.local.unlink()
        self.opt_in()
        self.assertFalse(unattended.drop_old_sandbox(self.root))
        self.assertFalse(self.local.exists())

    def test_a_broken_settings_file_does_not_break_the_session(self) -> None:
        self.local.write_text('{"sandbox": ', encoding="utf-8")
        self.session_start()
        self.assertEqual(self.local.read_text(encoding="utf-8"), '{"sandbox": ')


class Workers(Repo):
    def settings(self) -> dict[str, Any]:
        box: dict[str, Any] = son_launch.son_settings(self.root, MANIFEST, "a", self.root)["sandbox"]
        return box

    def test_worker_settings_turn_the_sandbox_off_without_the_opt_in(self) -> None:
        self.assertEqual(self.settings(), OFF)

    def test_worker_settings_turn_it_on_with_the_opt_in(self) -> None:
        self.opt_in()
        with mock.patch.object(son_launch.portable, "IS_WINDOWS", False):
            box = self.settings()
        self.assertIs(box["enabled"], True)
        self.assertIs(box["failIfUnavailable"], True)
        self.assertTrue(box["network"]["allowedDomains"])
        self.assertTrue(box["filesystem"]["allowWrite"])
        self.assertIn(str(son_launch.builders_dir(self.root, "a")), box["filesystem"]["allowWrite"],
                      "the folder a son runs `git worktree add` into is writable")

    def test_no_lane_needs_an_approval_for_a_sandbox_that_is_off(self) -> None:
        runs = self.root / ".harness" / "runs"
        for windows in (False, True):
            with mock.patch.object(supervisor.portable, "IS_WINDOWS", windows):
                self.assertIsNone(supervisor.sandbox_refusal(runs, STAMP, self.root, "a", False))

    def test_preflight_neither_probes_nor_changes_anything_without_the_opt_in(self) -> None:
        self.write_local({"sandbox": ON})
        before = self.local.read_text(encoding="utf-8")
        for windows in (False, True):
            err = io.StringIO()
            with mock.patch.object(supervisor.portable, "IS_WINDOWS", windows), \
                    mock.patch.object(supervisor, "prepare_sandbox", return_value=BROKEN) as probe, \
                    mock.patch.object(supervisor, "invoke", return_value=PASSED), \
                    mock.patch.object(supervisor, "claude_version", return_value=None), \
                    mock.patch.object(supervisor, "auth_problem", return_value=None), \
                    mock.patch.object(supervisor, "head_push_problem", return_value=None), \
                    contextlib.redirect_stderr(err):
                report = supervisor.preflight(self.root / ".harness" / "runs", STAMP, self.root)
            probe.assert_not_called()
            self.assertIsNone(report["sandbox_fallback"])
            self.assertNotIn("sandbox", " ".join(report["problems"]).lower())
            self.assertNotIn("sandbox", err.getvalue().lower())
        self.assertEqual(self.local.read_text(encoding="utf-8"), before)


class Probe(unittest.TestCase):
    def test_an_apply_seccomp_refusal_is_a_failed_probe_like_any_bwrap_failure(self) -> None:
        said = "apply-seccomp: write /proc/self/setgroups: Permission denied"
        done = subprocess.CompletedProcess(["bwrap"], 1, "", said)
        with mock.patch.object(doctor, "probe_argv", return_value=["bwrap"]), mock.patch.object(doctor.subprocess, "run", return_value=done):
            self.assertIn(said, str(doctor.probe_sandbox()))


class Doctor(Repo):
    def rows(self, platform: str) -> list[dict[str, str]]:
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)
        with mock.patch.object(doctor.sys, "platform", platform), mock.patch.object(doctor.shutil, "which", return_value=None):
            return [*doctor.sandbox_checks(), doctor.check_platform()]

    def test_quiet_about_a_missing_sandbox_without_the_opt_in(self) -> None:
        for platform in ("linux", "darwin", "win32"):
            self.assertEqual({row["status"] for row in self.rows(platform)}, {doctor.PASS}, platform)

    def test_warns_with_the_opt_in(self) -> None:
        self.opt_in()
        for platform in ("linux", "darwin", "win32"):
            self.assertIn(doctor.WARN, {row["status"] for row in self.rows(platform)}, platform)


if __name__ == "__main__":
    unittest.main()
