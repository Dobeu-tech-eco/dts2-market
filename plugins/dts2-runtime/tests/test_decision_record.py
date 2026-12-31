"""decision_record.py: the SHA-bound decision record that merge-go and merge-go-step require (PR 2 approval gate).

The record binds run, step (or lane), head sha, base sha, the policy hash, the ballot kind, the verdict and the panel
votes, so a grant can only name the exact commit, base and policy it was voted on."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Final

from helpers import PLUGIN_ROOT

SCRIPTS: Final[Path] = PLUGIN_ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import decision_record  # noqa: E402

STAMP: Final[str] = "20261105-9"
HEAD: Final[str] = "f" * 40
BASE: Final[str] = "a" * 40
SEATS: Final[tuple[str, ...]] = ("claude-opus", "codex-gpt-6-astra", "gemini-pro")


def call(*args: str, cwd: Path | None = None) -> tuple[int, dict[str, Any]]:
    done = subprocess.run([sys.executable, "-I", str(SCRIPTS / "decision_record.py"), *args],
                          capture_output=True, text=True, cwd=str(cwd or PLUGIN_ROOT), check=False)
    return done.returncode, json.loads(done.stdout)


def repo() -> Path:
    root: Path = Path(tempfile.mkdtemp(prefix="dts2-dr-"))
    (root / ".harness").mkdir()
    return root


def panel(votes: tuple[str, ...]) -> list[decision_record.SeatVote]:
    return [decision_record.SeatVote(seat, vote) for seat, vote in zip(SEATS, votes)]


def make_record(**overrides: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {"run": STAMP, "step": "a", "head_sha": HEAD, "base_sha": BASE,
                              "policy_hash": "b" * 64, "ballot_kind": "build", "verdict": "APPROVE",
                              "panel_votes": panel(("APPROVE", "APPROVE", "APPROVE"))}
    fields.update(overrides)
    return decision_record.create_record(**fields)


class PolicyHashTests(unittest.TestCase):
    def test_hash_is_deterministic_and_hex(self) -> None:
        root: Path = repo()
        first: str = decision_record.policy_hash(root)
        self.assertEqual(first, decision_record.policy_hash(root))
        self.assertRegex(first, r"^[0-9a-f]{64}$")
        code, out = call("policy-hash", "--cwd", str(root))
        self.assertEqual((code, out["policy_hash"]), (0, first))

    def test_hash_changes_with_the_repo_config(self) -> None:
        root: Path = repo()
        before: str = decision_record.policy_hash(root)
        (root / ".harness" / "config.yaml").write_text("commands:\n  test: true\n", encoding="utf-8")
        after: str = decision_record.policy_hash(root)
        self.assertNotEqual(before, after)
        (root / ".harness" / "config.yaml").write_text("commands:\n  test: false\n", encoding="utf-8")
        self.assertNotEqual(after, decision_record.policy_hash(root))


class CreateValidateTests(unittest.TestCase):
    def test_a_well_formed_record_validates(self) -> None:
        record = make_record()
        parsed = decision_record.validate(record)
        self.assertIsInstance(parsed, decision_record.DecisionRecord)
        assert isinstance(parsed, decision_record.DecisionRecord)
        self.assertEqual((parsed.run, parsed.step, parsed.head_sha, parsed.base_sha, parsed.policy_hash,
                          parsed.ballot_kind, parsed.verdict),
                         (STAMP, "a", HEAD, BASE, "b" * 64, "build", "APPROVE"))
        self.assertEqual([v.vote for v in parsed.panel_votes], ["APPROVE"] * 3)

    def test_json_round_trip_validates(self) -> None:
        parsed = decision_record.validate(json.loads(json.dumps(make_record())))
        self.assertIsInstance(parsed, decision_record.DecisionRecord)

    def test_every_ballot_kind_is_accepted(self) -> None:
        for kind in ("plan", "build", "risk"):
            self.assertIsInstance(decision_record.validate(make_record(ballot_kind=kind)), decision_record.DecisionRecord)

    def test_invalid_records_name_their_reasons(self) -> None:
        cases: list[tuple[str, Any]] = [
            ("not an object", ["nope"]),
            ("wrong kind", make_record() | {"kind": "other"}),
            ("missing head_sha", {k: v for k, v in make_record().items() if k != "head_sha"}),
            ("short head sha", make_record(head_sha="xyz")),
            ("non-hex base sha", make_record(base_sha="z" * 40)),
            ("bad policy hash", make_record(policy_hash="nothex")),
            ("unknown ballot kind", make_record(ballot_kind="deploy")),
            ("unknown verdict", make_record(verdict="MAYBE", panel_votes=panel(("APPROVE", "APPROVE", "APPROVE")))),
            ("verdict against the panel majority", make_record(verdict="APPROVE", panel_votes=panel(("REJECT", "REJECT", "REJECT")))),
            ("short panel", make_record(panel_votes=panel(("APPROVE", "APPROVE")))),
            ("duplicate seats", make_record(panel_votes=[decision_record.SeatVote("x", "APPROVE")] * 3)),
            ("bad vote token", make_record(panel_votes=[decision_record.SeatVote(s, "MAYBE") for s in SEATS])),
        ]
        for name, data in cases:
            with self.subTest(name):
                parsed = decision_record.validate(data)
                self.assertIsInstance(parsed, decision_record.Invalid, name)
                self.assertTrue(parsed.reasons, name)

    def test_panel_majority(self) -> None:
        self.assertEqual(decision_record.panel_majority(panel(("APPROVE", "APPROVE", "REJECT"))), "APPROVE")
        self.assertEqual(decision_record.panel_majority(panel(("APPROVE", "REJECT", "REJECT"))), "REJECT")


class VerifyTests(unittest.TestCase):
    def test_matching_binding_verifies(self) -> None:
        out = decision_record.verify(make_record(), run=STAMP, step="a", head_sha=HEAD, base_sha=BASE, policy_hash="b" * 64)
        self.assertTrue(out["ok"], out["problems"])
        self.assertIsInstance(out["record"], decision_record.DecisionRecord)

    def test_each_mismatched_field_is_refused(self) -> None:
        expected: dict[str, Any] = {"run": STAMP, "step": "a", "head_sha": HEAD, "base_sha": BASE, "policy_hash": "b" * 64}
        for field, other in (("run", "20261105-8"), ("step", "b"), ("head_sha", "e" * 40), ("base_sha", "d" * 40),
                             ("policy_hash", "c" * 64)):
            with self.subTest(field):
                wanted: dict[str, Any] = {**expected, field: other}
                out = decision_record.verify(make_record(), **wanted)
                self.assertFalse(out["ok"])
                self.assertTrue(any(field in p for p in out["problems"]), out["problems"])

    def test_verify_path_reads_the_file_and_reports_a_missing_one(self) -> None:
        root: Path = repo()
        path: Path = root / ".harness" / "runs" / STAMP / "a" / decision_record.RECORD_NAME
        path.parent.mkdir(parents=True)
        record: dict[str, Any] = make_record(policy_hash=decision_record.policy_hash(root))
        path.write_text(json.dumps(record), encoding="utf-8")
        out = decision_record.verify_path(path, run=STAMP, step="a", head_sha=HEAD, base_sha=BASE,
                                          policy_hash=decision_record.policy_hash(root))
        self.assertTrue(out["ok"], out["problems"])
        missing = decision_record.verify_path(path.with_name("nope.json"), run=STAMP, step="a", head_sha=HEAD,
                                              base_sha=BASE, policy_hash=decision_record.policy_hash(root))
        self.assertFalse(missing["ok"])

    def test_unanimous_approve_helper(self) -> None:
        self.assertTrue(decision_record.is_unanimous_approve(decision_record.validate(make_record())))
        split = decision_record.validate(make_record(panel_votes=panel(("APPROVE", "APPROVE", "REJECT"))))
        assert isinstance(split, decision_record.DecisionRecord)
        self.assertFalse(decision_record.is_unanimous_approve(split))
        rejecting = decision_record.validate(make_record(verdict="REJECT", panel_votes=panel(("REJECT", "REJECT", "REJECT"))))
        assert isinstance(rejecting, decision_record.DecisionRecord)
        self.assertFalse(decision_record.is_unanimous_approve(rejecting))


class CliTests(unittest.TestCase):
    def test_create_then_verify(self) -> None:
        root: Path = repo()
        out_file: Path = root / "record.json"
        code, out = call("create", "--run", STAMP, "--step", "a", "--head-sha", HEAD, "--base-sha", BASE,
                         "--ballot-kind", "risk", "--verdict", "APPROVE", "--votes", "s1=APPROVE,s2=APPROVE,s3=REJECT",
                         "--cwd", str(root), "--out", str(out_file))
        self.assertEqual(code, 0, out)
        self.assertTrue(out["ok"])
        written: dict[str, Any] = json.loads(out_file.read_text(encoding="utf-8"))
        self.assertEqual(written["ballot_kind"], "risk")
        self.assertEqual(written["panel_votes"], [{"seat": "s1", "vote": "APPROVE"}, {"seat": "s2", "vote": "APPROVE"},
                                                  {"seat": "s3", "vote": "REJECT"}])
        code, verified = call("verify", str(out_file), "--run", STAMP, "--step", "a", "--head-sha", HEAD,
                              "--base-sha", BASE, "--cwd", str(root))
        self.assertEqual((code, verified["ok"]), (0, True))
        code, refused = call("verify", str(out_file), "--run", STAMP, "--step", "a", "--head-sha", "e" * 40,
                             "--base-sha", BASE, "--cwd", str(root))
        self.assertEqual((code, refused["ok"]), (1, False))

    def test_create_refuses_a_verdict_against_the_panel(self) -> None:
        root: Path = repo()
        code, out = call("create", "--run", STAMP, "--step", "a", "--head-sha", HEAD, "--base-sha", BASE,
                         "--ballot-kind", "build", "--verdict", "APPROVE", "--votes", "s1=REJECT,s2=REJECT,s3=REJECT",
                         "--cwd", str(root), "--out", str(root / "r.json"))
        self.assertNotEqual(code, 0)
        self.assertFalse(out["ok"])

    def test_verify_require_unanimous(self) -> None:
        root: Path = repo()
        split: Path = root / "split.json"
        code, _ = call("create", "--run", STAMP, "--step", "a", "--head-sha", HEAD, "--base-sha", BASE,
                       "--ballot-kind", "build", "--verdict", "APPROVE", "--votes", "s1=APPROVE,s2=APPROVE,s3=REJECT",
                       "--cwd", str(root), "--out", str(split))
        self.assertEqual(code, 0)
        code, out = call("verify", str(split), "--run", STAMP, "--step", "a", "--head-sha", HEAD, "--base-sha", BASE,
                         "--cwd", str(root), "--require-unanimous")
        self.assertEqual((code, out["ok"]), (1, False))
        unanimous: Path = root / "uni.json"
        call("create", "--run", STAMP, "--step", "a", "--head-sha", HEAD, "--base-sha", BASE, "--ballot-kind", "build",
             "--verdict", "APPROVE", "--votes", "s1=APPROVE,s2=APPROVE,s3=APPROVE", "--cwd", str(root), "--out", str(unanimous))
        code, out = call("verify", str(unanimous), "--run", STAMP, "--step", "a", "--head-sha", HEAD, "--base-sha", BASE,
                         "--cwd", str(root), "--require-unanimous")
        self.assertEqual((code, out["ok"]), (0, True))

    def test_verify_ballot_kind_blocks_plan_replay_and_short_sha(self) -> None:
        plan_rec: dict[str, Any] = make_record(ballot_kind="plan")
        out = decision_record.verify(plan_rec, run=STAMP, step="a", head_sha=HEAD, base_sha=BASE,
                                     policy_hash="b" * 64, ballot_kind=("build", "risk"))
        self.assertFalse(out["ok"])
        self.assertTrue(any("ballot_kind" in p for p in out["problems"]), out["problems"])
        short_sha = decision_record.validate(make_record(head_sha="abc"))
        self.assertFalse(bool(short_sha))


if __name__ == "__main__":
    unittest.main()
