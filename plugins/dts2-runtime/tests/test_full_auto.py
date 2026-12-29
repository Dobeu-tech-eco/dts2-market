"""Full auto: only the owner turns it on, by typing `/dts2:fullauto` or a yes at their own terminal, and it carries a run through the
merge into the default branch."""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path
from typing import Any, Final
from unittest.mock import patch

from helpers import PLUGIN_ROOT

sys.path.insert(0, str(PLUGIN_ROOT / "scripts"))
import approvals  # noqa: E402
import head_publish  # noqa: E402
import unattended  # noqa: E402
from lanes import merge  # noqa: E402

HOOK: Final[Path] = PLUGIN_ROOT / "hooks" / "roadmap-lock.sh"
FULL: Final[dict[str, Any]] = {"dts2_approvals": {"merge_policy": ["full-auto"]}}


class FullAutoCase(unittest.TestCase):
    def setUp(self) -> None:
        self.repo: Path = Path(tempfile.mkdtemp(prefix="dts2-fullauto-")).resolve()
        self.addCleanup(shutil.rmtree, self.repo, True)
        subprocess.run(["git", "init", "-q", "-b", "feat", str(self.repo)], check=True)
        (self.repo / ".harness").mkdir()
        (self.repo / ".harness" / "config.yaml").write_text("commands:\n", encoding="utf-8")
        self.human: Path = self.repo / ".claude" / "settings.local.json"
        clean = patch.dict(os.environ)
        clean.start()
        self.addCleanup(clean.stop)
        os.environ.pop("DTS2_SON", None)

    def write(self, data: dict[str, Any]) -> None:
        self.human.parent.mkdir(exist_ok=True)
        self.human.write_text(json.dumps(data), encoding="utf-8")


class TypedApprovalTests(FullAutoCase):
    def typed(self, prompt: str, nested: bool = False) -> str:
        with patch.object(approvals, "started_by_agent", return_value=nested):
            return approvals.grant_from_prompt(json.dumps({"prompt": prompt}), self.repo)

    def test_typing_the_command_turns_it_on_and_keeps_other_settings(self) -> None:
        self.write({"permissions": {"allow": ["Bash"]}, "dts2_approvals": {"merge": ["42"]}})
        self.assertIn("full auto is on", self.typed("/dts2:fullauto"))
        self.assertTrue(approvals.full_auto(self.repo))
        self.assertTrue(approvals.standing_auto_merge(self.repo))
        data = json.loads(self.human.read_text(encoding="utf-8"))
        self.assertEqual((data["permissions"], data["dts2_approvals"]["merge"]), ({"allow": ["Bash"]}, ["42"]))

    def test_words_after_the_command_do_not_matter(self) -> None:
        self.typed("/dts2:fullauto finish the billing page")
        self.assertTrue(approvals.full_auto(self.repo))

    def test_status_and_talk_about_it_turn_nothing_on(self) -> None:
        for prompt in ("/dts2:fullauto stop after phase 1", "/dts2:fullauto?", "/dts2:fullauto? what does this do?", "/dts2:fullauto --help", "/dts2:fullauto -h", "/dts2:fullauto status?",
                       "/dts2:fullauto off.", "/dts2:fullauto off!", "/dts2:fullauto disable", "/dts2:fullauto what does this do?",
                       "/dts2:fullauto status", "should I run /dts2:fullauto?", "run /dts2:fullauto", "/dts2:fullautos", "/dts2:autopilot 3"):
            self.typed(prompt)
            self.assertFalse(approvals.full_auto(self.repo), prompt)

    def test_off_takes_it_back_and_keeps_the_other_grants(self) -> None:
        self.write({"dts2_approvals": {"merge_policy": ["auto-when-green", "full-auto"], "merge": ["7"]}})
        self.assertIn("is off", self.typed("/dts2:fullauto OFF!"))
        self.assertFalse(approvals.full_auto(self.repo))
        self.assertTrue(approvals.standing_auto_merge(self.repo))
        self.assertTrue(approvals.is_human_approved("merge", "7", self.repo))

    def test_a_prompt_from_another_agent_is_not_the_owner_typing(self) -> None:
        self.assertIn("another agent started this session", self.typed("/dts2:fullauto", nested=True))
        self.assertFalse(self.human.exists())

    def test_a_worker_cannot_turn_it_on(self) -> None:
        with patch.dict(os.environ, {"DTS2_SON": "1"}):
            self.assertIn("not turned on", self.typed("/dts2:fullauto"))
        self.assertFalse(approvals.full_auto(self.repo))

    def test_a_grant_that_came_with_the_repo_does_not_count(self) -> None:
        self.write(FULL)
        subprocess.run(["git", "-C", str(self.repo), "add", "-f", str(self.human)], check=True)
        self.assertFalse(approvals.full_auto(self.repo))

    def test_two_claude_processes_above_the_hook_mean_an_agent_started_it(self) -> None:
        def table(*names: str) -> str:
            rows = [f"{os.getppid()} 900 bash"] + [f"{900 + i} {901 + i} {name}" for i, name in enumerate(names)]
            return "\n".join(rows) + "\n"
        lines = {"claude": "claude", "2.1.358": "/home/u/.local/share/claude/versions/2.1.358", "node": "node /usr/lib/node_modules/@anthropic-ai/claude-code/cli.js"}

        def judge(names: tuple[str, ...], first: str = "", marked: bool = False) -> bool:
            rows = table(*names)

            def line_of(pid: int) -> str:
                name = os.path.basename(next(row.split(None, 2)[2] for row in rows.splitlines() if int(row.split()[0]) == pid))
                return first if first and name == os.path.basename(names[0]) else lines.get(name, name)
            with patch.object(approvals, "process_table", return_value=rows.splitlines()), patch.object(approvals, "command_words", side_effect=lambda pid: line_of(pid).split()), \
                    patch.object(approvals, "started_in_agent_shell", return_value=marked):
                return approvals.started_by_agent()
        for names, nested in ((("claude", "zsh", "Terminal"), False), (("claude", "bash", "/usr/local/bin/claude", "zsh"), True), (("sh", "login"), False),
                              (("claude", "bash", "2.1.358", "zsh"), True), (("2.1.358", "bash", "claude"), True), (("node", "zsh"), False),
                              (("claude", "claude", "zsh"), False), (("node", "claude", "zsh"), False), (("claude", "bash", "droid"), True),
                              (("claude", "bash", "codex", "zsh"), True), (("claude", "bash", "agy"), True), (("claude", "zsh", "antigravity"), False)):
            self.assertEqual(judge(names), nested, names)
        self.assertTrue(judge(("claude", "zsh"), "claude -p /dts2:fullauto"))
        self.assertTrue(judge(("claude", "zsh"), "claude --print /dts2:fullauto"))
        self.assertFalse(judge(("claude", "t3-server", "zsh"), "claude -p --input-format stream-json --output-format stream-json"))
        self.assertTrue(judge(("claude",), marked=True), "a session left behind by an agent's shell")
        self.assertFalse(approvals.hosts_sessions(["claude", "restart the daemon"]), "a prompt that names a host is no host")
        self.assertTrue(approvals.hosts_sessions(["claude", "--dangerously-skip-permissions", "daemon", "run"]))
        self.assertTrue(approvals.is_one_shot(["claude", "-p", "/dts2:fullauto --input-format stream-json"]), "a flag inside the prompt is text")
        self.assertFalse(approvals.is_one_shot(["claude", "explain the -p flag"]))
        lines["rc-host"] = "/home/u/.local/share/claude/versions/2.1.354 remote-control --name x"
        self.assertFalse(judge(("claude", "sh", "rc-host", "zsh")), "the owner types from the app through `claude remote-control`")
        self.assertTrue(judge(("claude", "rc-host", "bash", "2.1.358")), "an agent started the host")
        with patch.object(approvals, "process_table", return_value=[]):
            self.assertEqual(approvals.started_by_agent(), os.name != "nt")


class HookTests(FullAutoCase):
    def hook(self, prompt: str, cwd: Path | None = None) -> str:
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
        done = subprocess.run(["bash", str(HOOK)], input=json.dumps({"hook_event_name": "UserPromptSubmit", "prompt": prompt}), cwd=cwd or self.repo,
                              env={**env, "CLAUDE_PLUGIN_ROOT": str(PLUGIN_ROOT)}, capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def test_the_hook_answers_the_command_from_a_subfolder_without_a_roadmap(self) -> None:
        sub = self.repo / "src"
        sub.mkdir()
        self.assertIn("full auto is off", self.hook("/dts2:fullauto status", sub))

    def test_the_hook_does_nothing_in_a_repo_that_was_never_set_up(self) -> None:
        shutil.rmtree(self.repo / ".harness")
        self.assertEqual(self.hook("/dts2:fullauto"), "")
        self.assertFalse(self.human.exists())

    def test_a_machine_made_prompt_is_dropped(self) -> None:
        self.hook("/dts2:fullauto <task-notification>x</task-notification>")
        self.assertFalse(approvals.full_auto(self.repo))


class TerminalTests(FullAutoCase):
    def test_an_agent_is_refused_and_a_typed_yes_works(self) -> None:
        with patch.object(approvals, "agent_ancestor", return_value="claude"):
            self.assertEqual(approvals.full_auto_command(self.repo, "on")[0], 2)
        for answer, code in (("no\n", 1), ("\n", 1), ("yes\n", 0)):
            terminal = io.StringIO()
            terminal.readline = lambda answer=answer: answer  # type: ignore[method-assign,misc]
            self.assertEqual(approvals.full_auto_command(self.repo, "on", terminal)[0], code, answer)
        self.assertTrue(approvals.full_auto(self.repo))
        self.assertEqual(approvals.full_auto_command(self.repo, "off")[0], 0)
        self.assertFalse(approvals.full_auto(self.repo))


class MergeTests(FullAutoCase):
    def test_the_default_branch_needs_no_second_yes(self) -> None:
        runs = self.repo / ".harness" / "runs"
        self.assertFalse(merge.merge_target_state(runs, "20260101-000000", self.repo)["default_ok"])
        self.write(FULL)
        self.assertTrue(merge.merge_target_state(runs, "20260101-000000", self.repo)["default_ok"])

    def test_a_run_targets_the_default_branch_when_the_remote_has_no_dev(self) -> None:
        def remote(branch: str) -> None:
            subprocess.run([*git, "update-ref", f"refs/remotes/origin/{branch}", "HEAD"], check=True)
        git = ["git", "-C", str(self.repo), "-c", "user.name=T", "-c", "user.email=t@example.invalid"]
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "x"], check=True)
        runs = self.repo / ".harness" / "runs"
        self.assertEqual(merge.merge_target_state(runs, "20260101-000000", self.repo)["target"], "dev")
        remote("main")
        state = merge.merge_target_state(runs, "20260101-000000", self.repo)
        self.assertEqual((state["target"], state["is_default"], state["default_ok"]), ("main", True, False))
        remote("dev")
        self.assertEqual(merge.merge_target_state(runs, "20260101-000000", self.repo)["target"], "dev")

    def test_off_puts_the_permission_prompts_back(self) -> None:
        settings = self.repo / ".claude" / "settings.local.json"
        settings.parent.mkdir(exist_ok=True)
        settings.write_text(json.dumps({"permissions": {"allow": ["Bash(make *)"], "deny": ["Read(secret)"]}, "model": "x"}), encoding="utf-8")
        self.assertTrue(approvals.grant(self.repo, "merge_policy", approvals.FULL_AUTO))
        unattended.apply("local", self.repo, self.repo, dry_run=False, sandbox_fallback="bwrap exit 1")
        on = json.loads(settings.read_text(encoding="utf-8"))
        self.assertTrue(set(unattended.RELEASE_DENY) <= set(on["permissions"]["deny"]), "an unattended run leaves publishing to the owner")
        self.assertEqual((on["permissions"]["defaultMode"], on["sandbox"]["enabled"]), ("dontAsk", False))
        with patch.object(unattended.Path, "home", return_value=self.repo):
            self.assertIn("asks for permission here again", approvals.full_auto_command(self.repo, "off")[1])
        off = json.loads(settings.read_text(encoding="utf-8"))
        self.assertEqual((off["permissions"]["allow"], off["model"]), (["Bash(make *)"], "x"))
        self.assertIn("Read(secret)", off["permissions"]["deny"])
        self.assertIn("Bash(gh secret*)", off["permissions"]["deny"])
        self.assertFalse(set(unattended.RELEASE_DENY) & set(off["permissions"]["deny"]), "with the owner there, publishing is asked about")
        self.assertNotIn("defaultMode", off["permissions"])
        self.assertNotIn("sandbox", off)
        self.assertFalse(unattended.remove_profile(self.repo))

    def test_a_worktree_has_the_approval_of_its_main_checkout_and_a_worker_has_none(self) -> None:
        git = ["git", "-C", str(self.repo), "-c", "user.name=T", "-c", "user.email=t@example.invalid"]
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "x"], check=True)
        lane = self.repo.parent / f"{self.repo.name}-lane"
        self.addCleanup(shutil.rmtree, lane, True)
        subprocess.run([*git, "worktree", "add", "-q", "--detach", str(lane)], check=True)
        self.assertIn("is off", approvals.full_auto_command(lane, "status")[1])
        self.assertTrue(approvals.grant(self.repo, "merge_policy", approvals.FULL_AUTO))
        self.assertIn("is on", approvals.full_auto_command(lane, "status")[1])
        self.assertTrue(approvals.full_auto(lane))
        with patch.dict(os.environ, {"DTS2_SON": "1"}):
            self.assertFalse(approvals.full_auto(lane))
            self.assertFalse(approvals.standing_auto_merge(lane))
        self.assertIn("is off", approvals.full_auto_command(lane, "off")[1])
        self.assertFalse(approvals.full_auto(self.repo), "`off` typed in a worktree is off for the repo")

    def test_on_and_off_count_for_every_checkout_of_the_repo(self) -> None:
        git = ["git", "-C", str(self.repo), "-c", "user.email=a@b", "-c", "user.name=t"]
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "x"], check=True)
        one, two = self.repo.parent / "one", self.repo.parent / "two"
        for place in (one, two):
            subprocess.run([*git, "worktree", "add", "-q", "--detach", str(place)], check=True)
        with mock.patch.object(approvals, "started_by_agent", return_value=False):
            approvals.full_auto_from_prompt("/dts2:fullauto", one)
        self.assertEqual([approvals.full_auto(place) for place in (self.repo, one, two)], [True] * 3, "typed in one worktree, on for the repo")
        self.assertTrue(approvals.grant(two, approvals.MERGE_POLICY_KIND, approvals.FULL_AUTO))
        unattended.apply("local", two, self.repo.parent, False)
        line = approvals.full_auto_from_prompt("/dts2:fullauto off", self.repo) or ""
        self.assertIn("full auto is off", line)
        self.assertEqual([approvals.full_auto(place) for place in (self.repo, one, two)], [False] * 3, "typed in the main checkout, off for the repo")
        left = json.loads((two / ".claude" / "settings.local.json").read_text())
        self.assertNotIn("defaultMode", left["permissions"])

    def test_a_damaged_settings_file_in_one_worktree_does_not_keep_the_others_on(self) -> None:
        git = ["git", "-C", str(self.repo), "-c", "user.email=a@b", "-c", "user.name=t"]
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "x"], check=True)
        bad = self.repo.parent / "bad"
        subprocess.run([*git, "worktree", "add", "-q", "--detach", str(bad)], check=True)
        (bad / ".claude").mkdir()
        (bad / ".claude" / "settings.local.json").write_text("{", encoding="utf-8")
        self.assertTrue(approvals.grant(self.repo, approvals.MERGE_POLICY_KIND, approvals.FULL_AUTO))
        unattended.apply("local", self.repo, self.repo.parent, False)
        line = approvals.full_auto_from_prompt("/dts2:fullauto off", self.repo) or ""
        self.assertIn(str(bad), line, "the owner is told which file to look at")
        self.assertFalse(approvals.full_auto(self.repo))
        self.assertNotIn("defaultMode", json.loads((self.repo / ".claude" / "settings.local.json").read_text())["permissions"])

    def test_off_takes_the_profile_out_of_the_shared_settings_too_and_says_so(self) -> None:
        shared = self.repo / ".claude" / "settings.json"
        shared.parent.mkdir(exist_ok=True)
        shared.write_text(json.dumps({"permissions": {"allow": ["Bash(pytest*)"]}, "model": "x"}), encoding="utf-8")
        self.assertTrue(approvals.grant(self.repo, approvals.MERGE_POLICY_KIND, approvals.FULL_AUTO))
        for scope in ("project", "local"):
            unattended.apply(scope, self.repo, self.repo.parent, False)
        line = approvals.turn_off_full_auto(self.repo)
        after = json.loads(shared.read_text(encoding="utf-8"))
        self.assertNotIn("defaultMode", after["permissions"])
        self.assertEqual(after["permissions"]["allow"], ["Bash(pytest*)"])
        self.assertFalse(set(unattended.RELEASE_DENY) & set(after["permissions"].get("deny") or []))
        self.assertEqual(after["model"], "x")
        self.assertIn("asks for permission here again", line)
        self.assertIn(".claude/settings.json", line, "the owner learns that a file the team shares changed")

    def test_off_works_in_a_fresh_clone_that_has_only_the_shared_settings(self) -> None:
        unattended.apply("project", self.repo, self.repo.parent, False)
        self.assertFalse((self.repo / ".claude" / "settings.local.json").exists())
        line = approvals.turn_off_full_auto(self.repo)
        self.assertNotIn("defaultMode", json.loads((self.repo / ".claude" / "settings.json").read_text(encoding="utf-8"))["permissions"])
        self.assertIn("asks for permission here again", line)
        self.assertNotIn("did not write", line)

    def test_off_names_the_shared_file_also_when_a_mode_of_the_persons_own_stays(self) -> None:
        unattended.apply("project", self.repo, self.repo.parent, False)
        (self.repo / ".claude" / "settings.local.json").write_text(json.dumps({"permissions": {"defaultMode": "bypassPermissions"}}), encoding="utf-8")
        line = approvals.turn_off_full_auto(self.repo)
        self.assertIn("bypassPermissions", line)
        self.assertIn("commit that change", line)

    def test_off_leaves_a_mode_the_team_chose_in_the_shared_settings(self) -> None:
        shared = self.repo / ".claude" / "settings.json"
        shared.parent.mkdir(exist_ok=True)
        own = json.dumps({"permissions": {"defaultMode": "dontAsk", "allow": ["Bash(pytest*)"]}})
        shared.write_text(own, encoding="utf-8")
        self.assertTrue(approvals.grant(self.repo, approvals.MERGE_POLICY_KIND, approvals.FULL_AUTO))
        unattended.apply("local", self.repo, self.repo.parent, False)
        line = approvals.turn_off_full_auto(self.repo)
        self.assertEqual(shared.read_text(encoding="utf-8"), own)
        self.assertNotIn("asks for permission here again", line, "the shared mode still turns the prompts off")
        self.assertIn("dontAsk", line)

    def test_the_terminal_command_works_from_a_subfolder(self) -> None:
        sub = self.repo / "apps" / "api"
        sub.mkdir(parents=True)
        terminal = io.StringIO()
        terminal.readline = lambda: "yes\n"  # type: ignore[method-assign,misc]
        self.assertEqual(approvals.full_auto_command(sub, "on", terminal)[0], 0)
        self.assertTrue(approvals.full_auto(self.repo))
        self.assertFalse((sub / ".claude").exists())
        self.assertEqual(approvals.full_auto_command(sub, "off")[0], 0)
        self.assertFalse(approvals.full_auto(self.repo))

    def test_the_terminal_command_in_a_subfolder_writes_at_the_top_of_a_repo_with_no_harness_folder(self) -> None:
        bare = self.repo.parent / "bare"
        sub = bare / "apps" / "api"
        sub.mkdir(parents=True)
        subprocess.run(["git", "-C", str(bare), "init", "-q"], check=True)
        terminal = io.StringIO()
        terminal.readline = lambda: "yes\n"  # type: ignore[method-assign,misc]
        self.assertEqual(approvals.full_auto_command(sub, "on", terminal)[0], 0)
        self.assertTrue(approvals.full_auto(bare))
        self.assertFalse((sub / ".claude").exists())

    def test_off_removes_the_allow_rules_when_one_deny_rule_is_gone(self) -> None:
        path = self.repo / ".claude" / "settings.local.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps({"permissions": {"defaultMode": "acceptEdits", "allow": ["Bash(pytest*)"]}}), encoding="utf-8")
        unattended.apply("local", self.repo, self.repo.parent, False)
        settings = json.loads(path.read_text())
        settings["permissions"]["deny"].remove(unattended.RELEASE_DENY[0])
        path.write_text(json.dumps(settings), encoding="utf-8")
        self.assertTrue(unattended.remove_profile(self.repo))
        self.assertEqual(json.loads(path.read_text())["permissions"]["allow"], ["Bash(pytest*)"])

    def test_off_removes_the_allow_rules_when_the_person_has_a_mode_of_their_own(self) -> None:
        path = self.repo / ".claude" / "settings.local.json"
        path.parent.mkdir(exist_ok=True)
        for mode in ("default", "acceptEdits"):
            path.write_text(json.dumps({"permissions": {"defaultMode": mode, "allow": ["Bash(make *)"], "deny": ["Read(./private)"]}}), encoding="utf-8")
            unattended.apply("local", self.repo, self.repo.parent, False)
            self.assertIn("Bash", json.loads(path.read_text())["permissions"]["allow"])
            self.assertTrue(unattended.remove_profile(self.repo))
            left = json.loads(path.read_text())["permissions"]
            self.assertEqual((left["defaultMode"], left["allow"]), (mode, ["Bash(make *)"]))
            self.assertIn("Read(./private)", left["deny"])
            self.assertFalse(set(unattended.RELEASE_DENY) & set(left["deny"]))
            self.assertFalse(unattended.remove_profile(self.repo), "a second `off` changes nothing")

    def test_a_sandbox_that_cannot_start_does_not_stop_a_full_auto_run(self) -> None:
        self.assertFalse(unattended.sandbox_off_allowed(self.repo))
        self.assertTrue(approvals.grant(self.repo, "merge_policy", approvals.FULL_AUTO))
        self.assertTrue(unattended.sandbox_off_allowed(self.repo))
        approvals.revoke(self.repo, "merge_policy", approvals.FULL_AUTO)
        self.assertFalse(unattended.sandbox_off_allowed(self.repo))

    def test_the_head_asks_the_merge_gate_and_never_merges_what_it_cannot_read(self) -> None:
        """No hook sees the `gh` that head_publish.py starts, so it has to refuse by itself."""
        self.write(FULL)
        sha = "a" * 40
        calls: list[list[str]] = []
        view: dict[str, Any] = {"baseRefName": "main", "headRefOid": sha, "statusCheckRollup": [{"name": "t", "conclusion": "SUCCESS"}]}

        def runner(argv: list[str], _cwd: Path, *_: Any) -> tuple[int, str]:
            calls.append(argv)
            return (0, json.dumps(view)) if argv[1:3] == ["pr", "view"] else (0, "") if argv[1:3] == ["pr", "merge"] else (1, "")

        def merged() -> dict[str, Any]:
            calls.clear()
            return head_publish.merge_pr(self.repo, "5", True, "main", False, runner)
        self.assertIn("no merge-go grant records head", merged()["blockers"][0])
        with patch("policy_gate.standing_merge_refusal", return_value=None) as gate:
            self.assertTrue(merged()["merged"])
            self.assertEqual(gate.call_args.args[2], ["gh", "pr", "merge", "5", "--merge", "--match-head-commit", sha])
            self.assertEqual(calls[-1][1:], gate.call_args.args[2][1:])
            view["statusCheckRollup"] = [{"name": f"t{n}", "conclusion": "SUCCESS"} for n in range(100)]
            self.assertIn("cut short", merged()["blockers"][0])
            view.clear()
            self.assertIn("cannot read", merged()["blockers"][0])
        self.assertFalse([c for c in calls if c[1:3] == ["pr", "merge"]])

    def test_the_head_merges_green_work_into_a_deploying_default_branch(self) -> None:
        green = {"base": "main", "checks": [{"name": "test", "conclusion": "SUCCESS"}], "has_ci": True}
        self.assertEqual(len(head_publish.merge_blockers(green, "main", True, "5", self.repo)), 2)
        self.write(FULL)
        self.assertEqual(head_publish.merge_blockers(green, "main", True, "5", self.repo), [])

    def test_red_or_missing_checks_still_block(self) -> None:
        self.write(FULL)
        red = {"base": "main", "checks": [{"name": "test", "conclusion": "FAILURE"}], "has_ci": True}
        self.assertTrue(head_publish.merge_blockers(red, "main", False, "5", self.repo))
        for has_ci, blocked in ((True, True), (None, True), (False, False)):
            found = head_publish.merge_blockers({"base": "main", "checks": [], "has_ci": has_ci}, "main", False, "5", self.repo)
            self.assertEqual(bool(found), blocked, has_ci)


class ProfileUpgradeTests(FullAutoCase):
    def test_an_older_profile_gains_full_access_and_loses_its_bypass_lock(self) -> None:
        self.write({"permissions": {"defaultMode": "dontAsk", "disableBypassPermissionsMode": "disable", "allow": ["Read", unattended.OLD_PROFILE_RULE]}})
        unattended.apply("local", self.repo, self.repo, dry_run=False)
        permissions = json.loads(self.human.read_text(encoding="utf-8"))["permissions"]
        self.assertIn("Bash", permissions["allow"])
        self.assertNotIn("disableBypassPermissionsMode", permissions)

    def test_a_lock_the_person_set_stays(self) -> None:
        self.write({"permissions": {"disableBypassPermissionsMode": "disable", "allow": ["Read"]}})
        unattended.apply("local", self.repo, self.repo, dry_run=False)
        self.assertEqual(json.loads(self.human.read_text(encoding="utf-8"))["permissions"]["disableBypassPermissionsMode"], "disable")


if __name__ == "__main__":
    unittest.main()
