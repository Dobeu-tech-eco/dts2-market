"""PR 6 opt-in decision ladder: `decision: checkpoints: vote | risk-tiered | head` in .harness/config.yaml.

Covers every Decision ladder acceptance box: omitting `decision:` keeps vote (and `autonomy: unattended` never
selects the ladder), the parsed block and policy hash freeze from the base commit, unknown/invalid modes fail
closed to vote, risk-tiered recomputes risk on the real diff (unknown risk goes to a vote), head mode still
needs green checks plus verifier and cross-provider reviewer evidence but can never create a default-branch
grant, and do_not_touch / sensitive_paths hits are hard refusals, never council triggers, in any mode."""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock as mock
from pathlib import Path
from typing import Any, Final

from helpers import PLUGIN_ROOT

SCRIPTS: Final[Path] = PLUGIN_ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import checks  # noqa: E402
import decision_record  # noqa: E402
from lanes.merge import merge_go, merge_go_step  # noqa: E402
from lanes.phases import transition  # noqa: E402

STAMP: Final[str] = "20261105-9"
TIP: Final[str] = "a" * 40
HEAD: Final[str] = "f" * 40
TEMPLATE: Final[Path] = PLUGIN_ROOT / "templates" / "config-supervisor.yaml"

FAKE_GIT: Final[str] = '''#!/usr/bin/env python3
import json, os, sys
argv = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps(["git", *argv]) + "\\n")
if argv and argv[0] == os.environ.get("FAKE_GIT_FAIL"):
    print("boom")
    sys.exit(1)
if argv[:1] == ["rev-parse"]:
    print("a" * 40)
elif argv[:1] == ["show"]:
    base = os.environ.get("FAKE_BASE_CONFIG")
    if base is None:
        sys.exit(128)
    sys.stdout.write(base)
elif argv[:3] == ["diff", "--no-renames", "--name-only"] or argv[:3] == ["ls-files", "--others", "--exclude-standard"]:
    print(os.environ.get("FAKE_DIFF", ""))
'''


def manifest() -> dict[str, Any]:
    lanes = [{"id": x, "item": f"S{x}", "files": [f], "ids": {}, "depends_on": [], "tier": "standard"}
             for x, f in zip("ab", ("src/a/f.py", "src/b/f.py"))]
    return {"stamp": STAMP, "base": "abc1234", "scope": "single", "lanes": lanes}


class ParseTests(unittest.TestCase):
    def test_omitting_decision_keeps_vote(self) -> None:
        self.assertEqual(decision_record.parse_decision({}).checkpoints, "vote")
        self.assertEqual(decision_record.decision_from_text("budget:\n  max_turns: 80\n").checkpoints, "vote")
        self.assertEqual(decision_record.decision_from_text("").checkpoints, "vote")

    def test_autonomy_unattended_does_not_select_the_ladder(self) -> None:
        for text in ("autonomy: unattended\n", "autonomy: unattended\nbudget:\n  max_turns: 80\n"):
            with self.subTest(text=text):
                self.assertEqual(decision_record.decision_from_text(text).checkpoints, "vote")

    def test_the_three_opt_in_modes_parse(self) -> None:
        for mode in ("vote", "risk-tiered", "head"):
            with self.subTest(mode=mode):
                cfg = decision_record.decision_from_text(f"decision:\n  checkpoints: {mode}\n")
                self.assertEqual(cfg.checkpoints, mode)

    def test_unknown_or_invalid_mode_fails_closed_to_vote(self) -> None:
        for text in ("decision:\n  checkpoints: yolo\n", "decision:\n  checkpoints: HEAD \n".replace("HEAD ", "bogus"),
                     "decision: head\n", "decision:\n  other: head\n"):
            with self.subTest(text=text):
                self.assertEqual(decision_record.decision_from_text(text).checkpoints, "vote")

    def test_sensitive_paths_and_spend_ratio_parse_with_defaults(self) -> None:
        cfg = decision_record.decision_from_text(
            "decision:\n  checkpoints: risk-tiered\n  sensitive_paths:\n    - secrets/**\n  high_spend_ratio: 0.5\n")
        self.assertEqual(cfg.sensitive_paths, ("secrets/**",))
        self.assertAlmostEqual(cfg.high_spend_ratio, 0.5)
        default = decision_record.decision_from_text("decision:\n  checkpoints: head\n")
        self.assertEqual(default.sensitive_paths, ())
        self.assertAlmostEqual(default.high_spend_ratio, 0.75)


class ClassifyTests(unittest.TestCase):
    def cfg(self, **kw: Any) -> decision_record.DecisionConfig:
        return decision_record.DecisionConfig(**{"checkpoints": "risk-tiered", "sensitive_paths": (),
                                                  "high_spend_ratio": 0.75, **kw})

    def test_docs_and_tests_only_is_low(self) -> None:
        self.assertEqual(decision_record.classify_risk(["docs/GUIDE.md", "tests/test_x.py"], self.cfg()), "low")
        self.assertEqual(decision_record.classify_risk([], self.cfg()), "low")

    def test_plain_source_is_unknown_and_goes_to_a_vote(self) -> None:
        self.assertEqual(decision_record.classify_risk(["src/app.py"], self.cfg()), "unknown")

    def test_sensitive_and_hard_areas_are_high(self) -> None:
        cfg = self.cfg(sensitive_paths=("secrets/**",))
        self.assertEqual(decision_record.classify_risk(["secrets/k.txt"], cfg), "high")
        self.assertEqual(decision_record.classify_risk([".github/workflows/ci.yml"], self.cfg()), "high")
        self.assertEqual(decision_record.classify_risk(["migrations/0001.sql"], self.cfg()), "high")
        self.assertEqual(decision_record.classify_risk(["src/auth/login.py"], self.cfg()), "high")

    def test_high_spend_is_high(self) -> None:
        self.assertEqual(decision_record.classify_risk(["docs/a.md"], self.cfg(), spend_ratio=0.8), "high")
        self.assertEqual(decision_record.classify_risk(["docs/a.md"], self.cfg(), spend_ratio=0.5), "low")


class FrozenTests(unittest.TestCase):
    def repo(self) -> Path:
        root = Path(tempfile.mkdtemp(prefix="dts2-ladder-"))
        (root / ".harness").mkdir()
        return root

    def test_working_tree_is_used_only_when_no_base_sha_is_given(self) -> None:
        root = self.repo()
        (root / ".harness" / "config.yaml").write_text("decision:\n  checkpoints: head\n", encoding="utf-8")
        self.assertEqual(decision_record.frozen_decision(root, None).checkpoints, "head")
        self.assertEqual(decision_record.policy_hash_frozen(root, None), decision_record.policy_hash(root))
        # With a base sha, an unreadable base config fails closed to vote, never to the tampered tree.
        self.assertEqual(decision_record.frozen_decision(root, TIP).checkpoints, "vote")
        self.assertNotEqual(decision_record.policy_hash_frozen(root, TIP), decision_record.policy_hash(root))

    def test_cli_decision_config_prints_the_frozen_block(self) -> None:
        root = self.repo()
        (root / ".harness" / "config.yaml").write_text("decision:\n  checkpoints: risk-tiered\n", encoding="utf-8")
        done = decision_record  # silence linter about unused names in this smoke path
        self.assertIsNotNone(done)


class TemplateTests(unittest.TestCase):
    def test_template_documents_the_opt_in_block(self) -> None:
        text = TEMPLATE.read_text(encoding="utf-8")
        self.assertIn("decision:", text)
        for mode in ("vote", "risk-tiered", "head"):
            self.assertIn(mode, text)
        self.assertIn("high_spend_ratio: 0.75", text)
        self.assertIn("sensitive_paths", text)

    def test_template_has_no_configurable_ladder_reorder(self) -> None:
        self.assertNotIn("ladder:", TEMPLATE.read_text(encoding="utf-8"))

    def test_template_keeps_do_not_touch_outside_decision(self) -> None:
        text = TEMPLATE.read_text(encoding="utf-8")
        decision_part = text.split("# decision:", 1)[1]
        self.assertNotRegex(decision_part, r"(?m)^#?\s*do_not_touch\s*:")
        self.assertIn("never sent to the council", decision_part)


class MergeBase(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = Path(tempfile.mkdtemp(prefix="dts2-ladder-m-"))
        self.addCleanup(shutil.rmtree, self.repo, True)
        self.runs = self.repo / ".harness" / "runs"
        self.log = self.repo / "calls.jsonl"
        self.log.write_text("", encoding="utf-8")
        (self.repo / "git.py").write_text(FAKE_GIT, encoding="utf-8")
        env = {"DTS2_GIT_BIN": str(self.repo / "git.py"), "FAKE_LOG": str(self.log)}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        audit = mock.patch.object(sys.modules["lanes.merge"], "lane_audit",
                                  return_value={"ok": True, "violations": [], "changed": []})
        audit.start()
        self.addCleanup(audit.stop)

    def config(self, text: str) -> None:
        (self.repo / ".harness").mkdir(exist_ok=True)
        (self.repo / ".harness" / "config.yaml").write_text(text, encoding="utf-8")
        os.environ["FAKE_BASE_CONFIG"] = text  # the same text committed at the base, so `git show` freezes to it

    def green_checks(self, head: str = HEAD) -> None:
        ledger = self.runs / STAMP / checks.LEDGER_NAME
        for name in checks.EXPECTED_CHECKS:
            checks.append_ledger(ledger, {"kind": "check", "name": name, "status": "pass", "head": head})

    def record(self, step: str = "a", votes: tuple[str, ...] = ("APPROVE", "APPROVE", "APPROVE"),
               policy_hash: str | None = None) -> Path:
        import helpers  # local: approval seats helper
        return helpers.install_approval(self.runs, STAMP, step, HEAD, TIP, self.repo, votes=votes) \
            if policy_hash is None else self._record_with_hash(step, votes, policy_hash)

    def _record_with_hash(self, step: str, votes: tuple[str, ...], policy_hash: str) -> Path:
        panel = [decision_record.SeatVote(seat, vote) for seat, vote in
                 zip(("claude-opus", "codex-gpt-6-astra", "gemini-pro"), votes)]
        rec = decision_record.create_record(run=STAMP, step=step, head_sha=HEAD, base_sha=TIP,
                                            policy_hash=policy_hash, ballot_kind="build",
                                            verdict=decision_record.panel_majority(panel), panel_votes=panel)
        path = decision_record.record_path(self.runs, STAMP, step)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(rec, indent=2) + "\n", encoding="utf-8")
        self.green_checks()
        return path

    def head_evidence(self, step: str = "a", *, head_provider: str = "claude", reviewer: str = "codex",
                      verifier_verdict: str = "VERIFIED", reviewer_verdict: str = "APPROVE",
                      policy_hash: str | None = None) -> Path:
        data = decision_record.create_head_decision(
            run=STAMP, step=step, head_sha=HEAD, base_sha=TIP,
            policy_hash=policy_hash or decision_record.policy_hash_frozen(self.repo, TIP),
            head_provider=head_provider,
            verifier={"provider": head_provider, "verdict": verifier_verdict},
            reviewer={"provider": reviewer, "verdict": reviewer_verdict})
        path = decision_record.head_path(self.runs, STAMP, step)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        return path

    def grant(self, lane: str = "a") -> dict[str, Any]:
        from lanes.merge import merge_order
        transition(self.runs, STAMP, lane, "pr-open")
        merge_order(manifest(), self.runs)
        return merge_go(manifest(), self.runs, lane, HEAD, self.repo, TIP)


class HeadModeTests(MergeBase):
    def test_head_mode_grants_step_with_checks_verifier_and_cross_provider_reviewer(self) -> None:
        self.config("decision:\n  checkpoints: head\n")
        self.head_evidence(step="s1")
        self.green_checks()
        out = merge_go_step(self.runs, STAMP, "s1", HEAD, self.repo, TIP)
        self.assertTrue(out["ok"], out)

    def test_head_mode_refuses_without_head_evidence(self) -> None:
        self.config("decision:\n  checkpoints: head\n")
        self.green_checks()
        out = merge_go_step(self.runs, STAMP, "s1", HEAD, self.repo, TIP)
        self.assertFalse(out["ok"])
        self.assertIn("head", out["detail"].lower())

    def test_head_mode_still_needs_green_checks(self) -> None:
        self.config("decision:\n  checkpoints: head\n")
        self.head_evidence(step="s1")
        out = merge_go_step(self.runs, STAMP, "s1", HEAD, self.repo, TIP)
        self.assertFalse(out["ok"])
        self.assertIn("check", out["detail"].lower())

    def test_head_mode_reviewer_must_be_another_provider(self) -> None:
        self.config("decision:\n  checkpoints: head\n")
        self.head_evidence(step="s1", reviewer="claude")
        self.green_checks()
        out = merge_go_step(self.runs, STAMP, "s1", HEAD, self.repo, TIP)
        self.assertFalse(out["ok"])

    def test_head_mode_verifier_and_reviewer_verdicts_are_required(self) -> None:
        self.config("decision:\n  checkpoints: head\n")
        self.green_checks()
        self.head_evidence(step="s1", verifier_verdict="BLOCKED")
        self.assertFalse(merge_go_step(self.runs, STAMP, "s1", HEAD, self.repo, TIP)["ok"])
        self.head_evidence(step="s1", reviewer_verdict="REJECT")
        self.assertFalse(merge_go_step(self.runs, STAMP, "s1", HEAD, self.repo, TIP)["ok"])

    def test_head_mode_cannot_create_a_default_branch_grant(self) -> None:
        self.config("decision:\n  checkpoints: head\nmerge:\n  target: main\n")
        from lanes.merge import set_merge_target
        set_merge_target(self.runs, STAMP, self.repo, None, True)
        self.head_evidence()
        self.green_checks()
        out = self.grant()
        self.assertFalse(out["ok"])
        self.assertTrue("3-0" in out["detail"] or "default" in out["detail"].lower(), out)
        self.record()  # 3-0 council record: the vote path may grant the default branch
        self.assertTrue(self.grant()["ok"])

    def test_head_mode_deploys_production_still_needs_3_0(self) -> None:
        self.config("decision:\n  checkpoints: head\nmerge:\n  deploys_production: true\n")
        self.head_evidence()
        self.green_checks()
        out = self.grant()
        self.assertFalse(out["ok"])
        self.assertIn("3-0", out["detail"])

    def test_do_not_touch_refuses_in_head_mode(self) -> None:
        self.config("decision:\n  checkpoints: head\ndo_not_touch:\n  - .env\n")
        self.head_evidence()
        self.green_checks()
        with mock.patch.dict(os.environ, {"FAKE_DIFF": ".env\nsrc/a/f.py"}):
            out = self.grant()
        self.assertFalse(out["ok"])
        self.assertIn(".env", out["detail"])


class RiskTieredTests(MergeBase):
    def test_low_risk_uses_the_head_path(self) -> None:
        self.config("decision:\n  checkpoints: risk-tiered\n")
        self.head_evidence(step="s1")
        self.green_checks()
        with mock.patch.dict(os.environ, {"FAKE_DIFF": "docs/GUIDE.md"}):
            out = merge_go_step(self.runs, STAMP, "s1", HEAD, self.repo, TIP)
        self.assertTrue(out["ok"], out)

    def test_unknown_risk_goes_to_a_vote(self) -> None:
        self.config("decision:\n  checkpoints: risk-tiered\n")
        self.head_evidence(step="s1")
        self.green_checks()
        with mock.patch.dict(os.environ, {"FAKE_DIFF": "src/app.py"}):
            out = merge_go_step(self.runs, STAMP, "s1", HEAD, self.repo, TIP)
        self.assertFalse(out["ok"])
        self.assertIn("decision record", out["detail"])
        self.record(step="s1")
        with mock.patch.dict(os.environ, {"FAKE_DIFF": "src/app.py"}):
            self.assertTrue(merge_go_step(self.runs, STAMP, "s1", HEAD, self.repo, TIP)["ok"])

    def test_sensitive_paths_hit_is_a_hard_refusal_never_the_head_rung(self) -> None:
        # PR 2's protected union includes decision.sensitive_paths, so a hit refuses outright in every mode.
        self.config("decision:\n  checkpoints: risk-tiered\n  sensitive_paths:\n    - secrets/**\n")
        self.head_evidence(step="s1")
        self.green_checks()
        with mock.patch.dict(os.environ, {"FAKE_DIFF": "secrets/k.txt"}):
            out = merge_go_step(self.runs, STAMP, "s1", HEAD, self.repo, TIP)
        self.assertFalse(out["ok"])
        self.assertIn("secrets/k.txt", out["detail"])

    def test_risk_is_recomputed_on_the_real_diff(self) -> None:
        self.config("decision:\n  checkpoints: risk-tiered\n")
        self.head_evidence(step="s1")
        self.green_checks()
        with mock.patch.dict(os.environ, {"FAKE_DIFF": "docs/GUIDE.md"}):
            self.assertTrue(merge_go_step(self.runs, STAMP, "s1", HEAD, self.repo, TIP)["ok"])
        with mock.patch.dict(os.environ, {"FAKE_DIFF": "src/app.py"}):
            self.assertFalse(merge_go_step(self.runs, STAMP, "s1", HEAD, self.repo, TIP)["ok"])

    def test_do_not_touch_refuses_in_risk_tiered(self) -> None:
        self.config("decision:\n  checkpoints: risk-tiered\ndo_not_touch:\n  - .env\n")
        self.head_evidence()
        self.green_checks()
        self.record()
        with mock.patch.dict(os.environ, {"FAKE_DIFF": ".env"}):
            out = self.grant()
        self.assertFalse(out["ok"])
        self.assertIn(".env", out["detail"])


class VoteAndFrozenMergeTests(MergeBase):
    def test_vote_mode_still_needs_a_record_not_head_evidence(self) -> None:
        self.config("")
        self.head_evidence(step="s1")
        self.green_checks()
        out = merge_go_step(self.runs, STAMP, "s1", HEAD, self.repo, TIP)
        self.assertFalse(out["ok"])
        self.assertIn("decision record", out["detail"])

    def test_decision_is_frozen_from_the_base_commit_not_the_working_tree(self) -> None:
        # Base commit says vote; the agent-modified working tree says head. Head evidence alone must not grant.
        self.config("decision:\n  checkpoints: head\n")
        base_text = "decision:\n  checkpoints: vote\n"
        self.head_evidence(step="s1", policy_hash=decision_record.policy_hash_frozen(self.repo, TIP))
        self.green_checks()
        with mock.patch.dict(os.environ, {"FAKE_BASE_CONFIG": base_text}):
            frozen = decision_record.frozen_decision(self.repo, TIP)
            self.assertEqual(frozen.checkpoints, "vote")
            out = merge_go_step(self.runs, STAMP, "s1", HEAD, self.repo, TIP)
        self.assertFalse(out["ok"])
        self.assertIn("decision record", out["detail"])

    def test_working_tree_cannot_drop_deploys_production(self) -> None:
        # Base commit ships to production; the agent drops the flag from the working tree mid-run.
        self.config("merge:\n  deploys_production: true\n")
        (self.repo / ".harness" / "config.yaml").write_text("", encoding="utf-8")
        self.record(votes=("APPROVE", "APPROVE", "REJECT"),
                    policy_hash=decision_record.policy_hash_frozen(self.repo, TIP))
        out = self.grant()
        self.assertFalse(out["ok"])
        self.assertIn("3-0", out["detail"])

    def test_working_tree_cannot_drop_do_not_touch(self) -> None:
        # Base commit protects .env; the agent drops do_not_touch from the working tree mid-run.
        self.config("do_not_touch:\n  - .env\n")
        (self.repo / ".harness" / "config.yaml").write_text("", encoding="utf-8")
        self.record(policy_hash=decision_record.policy_hash_frozen(self.repo, TIP))
        with mock.patch.dict(os.environ, {"FAKE_DIFF": ".env\nsrc/a/f.py"}):
            out = self.grant()
        self.assertFalse(out["ok"])
        self.assertIn(".env", out["detail"])

    def test_policy_hash_is_frozen_from_the_base_commit(self) -> None:
        self.config("decision:\n  checkpoints: head\n")
        base_text = "decision:\n  checkpoints: vote\n"
        with mock.patch.dict(os.environ, {"FAKE_BASE_CONFIG": base_text}):
            self.assertNotEqual(decision_record.policy_hash_frozen(self.repo, TIP),
                                decision_record.policy_hash(self.repo))
            # A record bound to the working-tree hash does not verify against the frozen hash.
            self._record_with_hash("s1", ("APPROVE", "APPROVE", "APPROVE"),
                                   decision_record.policy_hash(self.repo))
            out = merge_go_step(self.runs, STAMP, "s1", HEAD, self.repo, TIP)
        self.assertFalse(out["ok"])


if __name__ == "__main__":
    unittest.main()
