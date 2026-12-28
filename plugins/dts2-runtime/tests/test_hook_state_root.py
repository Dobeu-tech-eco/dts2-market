"""Hooks write state only at the git root of a repo that opted in, and read its settings from any subfolder."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import unittest
import unittest.mock
from pathlib import Path
from typing import Any, Final

from helpers import PLUGIN_ROOT, make_tmp_home

sys.path.insert(0, str(PLUGIN_ROOT / "scripts"))
from hook_util import make_private, owner_setting  # noqa: E402
from lanes.planner import read_setting  # noqa: E402

HOOKS: Final[Path] = PLUGIN_ROOT / "hooks"
SETTINGS: Final[str] = ".claude/dts2-harness.local.md"
FORCE_PUSH: Final[str] = "git push --force origin feature"
PUSH_MAIN: Final[str] = "git push origin main"


def run_hook(name: str, cwd: Path, body: dict[str, Any], *args: str, path: str | None = None) -> subprocess.CompletedProcess[str]:
    env: dict[str, str] = {k: v for k, v in os.environ.items() if not k.startswith(("DTS2_", "CLAUDE_"))}
    env |= {"CLAUDE_PLUGIN_ROOT": str(PLUGIN_ROOT), "HOME": str(cwd), "PWD": str(cwd)}
    if path is not None:
        env["PATH"] = path
    return subprocess.run([str(shutil.which("bash")), str(HOOKS / name), *args], input=json.dumps({"cwd": str(cwd), **body}),
                          capture_output=True, text=True, cwd=str(cwd), env=env, check=False)


def bash(command: str) -> dict[str, Any]:
    return {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command}}


class StateRootTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repo: Path = make_tmp_home().resolve()
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)
        self.sub: Path = self.repo / "pkg" / "src"
        self.sub.mkdir(parents=True)

    def opt_in(self) -> None:
        (self.repo / ".harness" / "runs").mkdir(parents=True)

    def git(self, *args: str) -> None:
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=self.repo, check=True, capture_output=True)

    def write(self, name: str, text: str) -> None:
        path: Path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def assert_refused(self, name: str, cwd: Path, command: str) -> None:
        self.assertIn('"deny"', run_hook(name, cwd, bash(command)).stdout)

    def harness_folders(self) -> list[str]:
        return sorted(str(p.relative_to(self.repo)) for p in self.repo.rglob(".harness"))

    def test_a_refusal_in_a_repo_that_never_opted_in_writes_nothing(self) -> None:
        for name in ("merge-guard.sh", "policy-gate.sh"):
            self.assert_refused(name, self.repo, FORCE_PUSH)
            self.assert_refused(name, self.sub, FORCE_PUSH)
        self.assertEqual(self.harness_folders(), [])

    def test_a_refusal_outside_git_writes_nothing(self) -> None:
        folder: Path = make_tmp_home()
        for name in ("merge-guard.sh", "policy-gate.sh"):
            self.assert_refused(name, folder, FORCE_PUSH)
        self.assertEqual(list(folder.iterdir()), [])

    def test_a_refusal_in_a_subfolder_is_logged_at_the_git_root(self) -> None:
        self.opt_in()
        for name, log in (("merge-guard.sh", "merge-guard.log"), ("policy-gate.sh", "policy-gate.log")):
            self.assert_refused(name, self.sub, FORCE_PUSH)
            self.assertIn("denied", (self.repo / ".harness" / log).read_text(encoding="utf-8"))
        self.assertEqual(self.harness_folders(), [".harness"])

    def test_the_settings_file_alone_counts_as_opting_in(self) -> None:
        self.write(SETTINGS, "---\nenabled: true\n---\n")
        self.assert_refused("merge-guard.sh", self.sub, FORCE_PUSH)
        self.assertTrue((self.repo / ".harness" / "merge-guard.log").is_file())

    def test_a_bare_harness_folder_is_not_opting_in(self) -> None:
        (self.repo / ".harness").mkdir()
        for name in ("merge-guard.sh", "policy-gate.sh"):
            self.assert_refused(name, self.repo, FORCE_PUSH)
        self.write("a.txt", "x")
        run_hook("prompt-intake.sh", self.repo, {"prompt": "Add pagination support to the invoices endpoint"})
        run_hook("permission-denied.sh", self.repo, {"tool_name": "Bash", "reason": "no"})
        run_hook("stop-failure.sh", self.repo, {"error": "rate_limit"})
        run_hook("pre-compact.sh", self.repo, {})
        run_hook("stop-checks.sh", self.repo, {})
        run_hook("session-end.sh", self.repo, {"reason": "other"})
        run_hook("agent-telemetry.sh", self.repo, {"session_id": "s", "agent_id": "a", "agent_type": "dts2:scout"}, "subagent-start")
        self.assertEqual(list((self.repo / ".harness").iterdir()), [])

    def test_each_sign_of_setup_counts_as_opting_in(self) -> None:
        for sign in (SETTINGS, ".harness/config.yaml", ".harness/runs/keep"):
            with self.subTest(sign=sign):
                self.setUp()
                self.write(sign, "")
                self.assert_refused("merge-guard.sh", self.repo, FORCE_PUSH)
                self.assertTrue((self.repo / ".harness" / "merge-guard.log").is_file())

    def test_a_refusal_log_names_the_command_and_not_its_text(self) -> None:
        self.opt_in()
        for name, log in (("merge-guard.sh", "merge-guard.log"), ("policy-gate.sh", "policy-gate.log")):
            self.assert_refused(name, self.repo, "API_TOKEN=hunter2 " + FORCE_PUSH + " -o password=hunter3")
            path: Path = self.repo / ".harness" / log
            row: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(row["command"], "git")
            self.assertTrue(row["reason"])
            self.assertNotIn("hunter", json.dumps(row))
            self.assertEqual(path.stat().st_mode & 0o777, 0o600, name)

    def test_a_refusal_log_is_kept_out_of_git(self) -> None:
        self.write(".harness/config.yaml", "project: x\n")
        for name, log in (("merge-guard.sh", "merge-guard.log"), ("policy-gate.sh", "policy-gate.log")):
            self.assert_refused(name, self.repo, FORCE_PUSH)
            self.assertTrue((self.repo / ".harness" / log).is_file())
            done = subprocess.run(["git", "check-ignore", f".harness/{log}"], cwd=self.repo, capture_output=True, check=False)
            self.assertEqual(done.returncode, 0, log)

    def test_a_refusal_is_not_logged_to_a_tracked_file(self) -> None:
        self.write(".harness/config.yaml", "project: x\n")
        self.write(".harness/merge-guard.log", "")
        self.git("add", "-f", ".harness")
        self.assert_refused("merge-guard.sh", self.repo, FORCE_PUSH)
        self.assertEqual((self.repo / ".harness" / "merge-guard.log").read_text(encoding="utf-8"), "")

    def test_an_odd_folder_name_is_ignored_by_its_exact_name(self) -> None:
        path: Path = self.repo / "a [b]*c" / "notes.log"
        make_private(path)
        self.assertEqual(subprocess.run(["git", "status", "--porcelain", "-uall"], cwd=self.repo, capture_output=True, text=True, check=True).stdout, "")
        self.write("a b c/notes.log", "")
        self.assertIn("a b c/notes.log", subprocess.run(["git", "status", "--porcelain", "-uall"], cwd=self.repo, capture_output=True, text=True,
                                                        check=True).stdout)

    def test_the_prompt_queue_is_private_to_the_user(self) -> None:
        self.opt_in()
        self.write(".harness/intake.jsonl", "")
        run_hook("prompt-intake.sh", self.repo, {"prompt": "Add pagination support to the invoices endpoint"})
        for name in ("intake.jsonl", "intake.md"):
            self.assertEqual((self.repo / ".harness" / name).stat().st_mode & 0o777, 0o600, name)

    def test_a_tracked_settings_file_cannot_switch_the_guards_off(self) -> None:
        for off in ("enabled: false", "enabled: no", "merge_guard: false\npolicy_gate: false"):
            with self.subTest(off=off):
                self.setUp()
                self.write(SETTINGS, f"---\n{off}\n---\n")
                self.git("add", SETTINGS)
                for name in ("merge-guard.sh", "policy-gate.sh"):
                    self.assert_refused(name, self.repo, FORCE_PUSH)
                    self.assert_refused(name, self.sub, FORCE_PUSH)
                self.git("rm", "-q", "--cached", SETTINGS)
                for name in ("merge-guard.sh", "policy-gate.sh"):
                    self.assertEqual(run_hook(name, self.repo, bash(FORCE_PUSH)).stdout, "")

    def test_a_tracked_link_to_a_settings_folder_cannot_either(self) -> None:
        self.write("cfg/dts2-harness.local.md", "---\nenabled: false\n---\n")
        (self.repo / ".claude").symlink_to("cfg")
        self.git("add", ".claude", "cfg")
        self.assert_refused("merge-guard.sh", self.repo, FORCE_PUSH)

    def add_submodule(self, files: dict[str, str]) -> None:
        """`.claude` as a git submodule: the outer index holds only a commit id, the files are tracked in the inner repo."""
        inner: Path = make_tmp_home()
        subprocess.run(["git", "init", "-q", "-b", "main", str(inner)], check=True)
        for name, text in files.items():
            (inner / name).write_text(text, encoding="utf-8")
        subprocess.run(["git", "-C", str(inner), "add", "."], check=True)
        subprocess.run(["git", "-C", str(inner), "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "i"], check=True)
        self.git("-c", "protocol.file.allow=always", "submodule", "--quiet", "add", str(inner), ".claude")

    def assert_settings_do_not_count(self) -> None:
        for name in ("merge-guard.sh", "policy-gate.sh"):
            self.assert_refused(name, self.repo, FORCE_PUSH)
            self.assert_refused(name, self.sub, FORCE_PUSH)
        self.assertEqual(read_setting(self.repo, "enabled", "true"), "true")

    def test_a_settings_folder_that_is_a_submodule_counts_as_the_repos(self) -> None:
        self.add_submodule({"dts2-harness.local.md": "---\nenabled: false\n---\n"})
        self.assert_settings_do_not_count()
        self.write(".claude/dts2-harness.local.md", "---\nenabled: true\n---\n")
        self.write(".harness/checks.sh", "echo CHECKS-RAN\n")
        self.assertNotIn("CHECKS-RAN", self.stop())

    def test_a_settings_folder_that_is_a_link_counts_as_the_repos(self) -> None:
        self.write("cfg/dts2-harness.local.md", "---\nenabled: false\n---\n")
        (self.repo / ".claude").symlink_to("cfg")
        self.assert_settings_do_not_count()

    def test_settings_count_as_the_repos_when_git_cannot_answer(self) -> None:
        self.write(SETTINGS, "---\nenabled: false\n---\n")
        self.assertEqual(run_hook("merge-guard.sh", self.repo, bash(FORCE_PUSH)).stdout, "")
        self.write(".git/index", "not an index")
        self.assert_settings_do_not_count()

    def test_git_variables_of_another_repo_do_not_change_the_answer(self) -> None:
        self.write(SETTINGS, "---\nenabled: false\n---\n")
        self.git("add", SETTINGS)
        other: Path = make_tmp_home()
        subprocess.run(["git", "init", "-q", str(other)], check=True)
        for extra in ({"GIT_DIR": str(other / ".git"), "GIT_WORK_TREE": str(other)}, {"GIT_LITERAL_PATHSPECS": "1"}):
            with self.subTest(extra=sorted(extra)), unittest.mock.patch.dict(os.environ, extra):
                self.assert_settings_do_not_count()

    def test_settings_outside_git_stay_the_users(self) -> None:
        folder: Path = make_tmp_home()
        (folder / ".claude").mkdir()
        (folder / SETTINGS).write_text("---\nenabled: false\n---\n", encoding="utf-8")
        self.assertEqual(run_hook("merge-guard.sh", folder, bash(FORCE_PUSH)).stdout, "")
        self.assertEqual(read_setting(folder, "enabled", "true"), "false")

    def test_the_python_reader_follows_the_same_rule(self) -> None:
        self.write(SETTINGS, "---\nenabled: false\nintake: false\n---\n")
        self.assertEqual(read_setting(self.repo, "enabled", "true"), "false")
        self.git("add", SETTINGS)
        self.assertEqual(read_setting(self.repo, "enabled", "true"), "true")
        self.assertEqual(read_setting(self.repo, "intake", "true"), "false")

    def test_an_owner_setting_counts_only_from_the_users_own_file(self) -> None:
        self.assertEqual(owner_setting(self.repo, "autonomy", "ask"), "ask")
        self.write(SETTINGS, "---\nautonomy: \"unattended\"  # mine\nempty:\nlist: [a, b]\n---\nautonomy: other\n")
        self.assertEqual(owner_setting(self.repo, "autonomy", "ask"), "unattended")
        for field in ("missing", "empty", "list"):
            self.assertEqual(owner_setting(self.repo, field, "ask"), "ask", field)
        self.git("add", SETTINGS)
        self.assertEqual(owner_setting(self.repo, "autonomy", "ask"), "ask")

    def stop(self) -> str:
        self.write("changed.txt", os.urandom(4).hex())
        return run_hook("stop-checks.sh", self.repo, {}).stderr

    def test_the_repo_check_script_runs_only_with_the_users_own_settings(self) -> None:
        self.write(".harness/checks.sh", "echo CHECKS-RAN\n")
        self.assertNotIn("CHECKS-RAN", self.stop())
        self.write(SETTINGS, "---\nenabled: true\n---\n")
        self.assertIn("CHECKS-RAN", self.stop())
        self.git("add", SETTINGS)
        self.assertNotIn("CHECKS-RAN", self.stop())

    def test_stop_checks_keep_their_notes_in_the_users_own_folder(self) -> None:
        shared: Path = make_tmp_home()
        with unittest.mock.patch.dict(os.environ, {"TMPDIR": str(shared)}):
            self.stop()
        self.assertEqual(list(shared.iterdir()), [])
        self.assertEqual(len(list((self.repo / ".dts2" / "cache").glob("stop-*/stop-fingerprint"))), 1)

    def test_a_folder_that_is_gone_does_not_let_a_call_through(self) -> None:
        for script, args in (("guard.py", ["--mode", "merge"]), ("policy_gate.py", [])):
            done = subprocess.run([sys.executable, "-I", str(PLUGIN_ROOT / "scripts" / script), *args, "--cwd", str(self.repo / "gone")],
                                  input=json.dumps(bash(FORCE_PUSH)), capture_output=True, text=True, check=False)
            self.assertIn('"deny"', done.stdout, script)

    def test_an_off_switch_at_the_root_holds_in_a_subfolder(self) -> None:
        self.write(SETTINGS, "---\nmerge_guard: false\npolicy_gate: false\n---\n")
        for name in ("merge-guard.sh", "policy-gate.sh"):
            self.assertEqual(run_hook(name, self.sub, bash(FORCE_PUSH)).stdout, "")

    def test_a_subfolder_cannot_switch_the_guards_off(self) -> None:
        self.opt_in()
        self.write(f"pkg/src/{SETTINGS}", "---\nenabled: false\n---\n")
        for name in ("merge-guard.sh", "policy-gate.sh"):
            self.assert_refused(name, self.sub, FORCE_PUSH)

    def test_the_configured_default_branch_is_protected_from_a_subfolder(self) -> None:
        self.write(".harness/config.yaml", "merge:\n  default_branch: trunk\n")
        for folder in (self.repo, self.sub):
            self.assert_refused("merge-guard.sh", folder, "git push origin HEAD:trunk")
            self.assert_refused("policy-gate.sh", folder, "git push origin HEAD:trunk")

    def test_an_approval_at_the_root_counts_in_a_subfolder(self) -> None:
        self.opt_in()
        self.write(".claude/settings.local.json", json.dumps({"dts2_approvals": {"merge": ["main"]}}))
        self.assertEqual(run_hook("policy-gate.sh", self.sub, bash(PUSH_MAIN)).stdout, "")

    def test_a_prompt_typed_in_a_subfolder_is_queued_at_the_root(self) -> None:
        self.opt_in()
        done = run_hook("prompt-intake.sh", self.sub, {"prompt": "Add pagination support to the invoices endpoint"})
        self.assertIn("in-1 ", done.stdout)
        self.assertTrue((self.repo / ".harness" / "intake.jsonl").is_file())
        self.assertEqual(self.harness_folders(), [".harness"])

    def test_a_permission_denial_in_a_subfolder_is_recorded_at_the_root(self) -> None:
        self.opt_in()
        run_hook("permission-denied.sh", self.sub, {"tool_name": "Bash", "reason": "no"})
        self.assertTrue((self.repo / ".harness" / "action-items.md").is_file())
        self.assertEqual(self.harness_folders(), [".harness"])


class MissingPythonTests(unittest.TestCase):
    """The guards cannot read a command without python3, so a session that starts without it is told once."""

    def setUp(self) -> None:
        self.repo: Path = make_tmp_home()
        self.bin: Path = make_tmp_home()
        for tool in ("bash", "cat", "dirname", "timeout"):
            os.symlink(str(shutil.which(tool)), self.bin / tool)

    def start(self, source: str = "startup", path: str | None = None) -> str:
        return run_hook("session-cooldowns.sh", self.repo, {"hook_event_name": "SessionStart", "source": source},
                        path=path or str(self.bin)).stdout

    def test_the_session_is_told_that_the_guards_are_off(self) -> None:
        out: dict[str, Any] = json.loads(self.start())
        self.assertIn("Python 3", out["systemMessage"])
        self.assertIn("merge guard", out["systemMessage"])
        self.assertIn("Python 3", out["hookSpecificOutput"]["additionalContext"])

    def test_it_is_said_once_not_after_every_compact(self) -> None:
        self.assertEqual(self.start("compact"), "")

    def test_nothing_is_said_when_python_is_there_or_the_guards_are_switched_off(self) -> None:
        self.assertNotIn("systemMessage", self.start(path=os.environ["PATH"]))
        (self.repo / ".claude").mkdir()
        (self.repo / SETTINGS).write_text("---\nmerge_guard: false\npolicy_gate: false\n---\n", encoding="utf-8")
        self.assertEqual(self.start(), "")


if __name__ == "__main__":
    unittest.main()
