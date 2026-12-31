"""model_scores.py: shadow scores keyed by provider, model, role and task class; head-only, gitignored, never seating."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any, Final

from helpers import PLUGIN_ROOT, make_tmp_home

SCRIPT: Final[Path] = PLUGIN_ROOT / "scripts" / "model_scores.py"
REPO_ROOT: Final[Path] = PLUGIN_ROOT.parent.parent

sys.path.insert(0, str(PLUGIN_ROOT / "scripts"))
import state_io  # noqa: E402


def run(*args: str, cwd: Path, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["python3", "-I", str(SCRIPT), *args], capture_output=True, text=True, check=False,
                          cwd=str(cwd), env={**os.environ, **(env or {})})


def record(root: Path, *changes: str, env: dict[str, str] | None = None) -> tuple[int, dict[str, Any]]:
    argv = ["record", "--provider", "anthropic", "--model", "opus-5", "--role", "reviewer",
            "--task-class", "council", "--score", "80", "--root", str(root), *changes]
    done = run(*argv, cwd=root, env=env)
    return done.returncode, json.loads(done.stdout)


class RecordCase(unittest.TestCase):
    def setUp(self) -> None:
        self.dir: Path = make_tmp_home()

    def stored(self) -> dict[str, Any]:
        return json.loads((self.dir / ".harness" / "model-scores.json").read_text(encoding="utf-8"))

    def test_record_writes_the_gitignored_head_file(self) -> None:
        code, out = record(self.dir)
        self.assertEqual(code, 0, out)
        row: dict[str, Any] = self.stored()["scores"][0]
        self.assertEqual((row["provider"], row["model"], row["role"], row["task_class"], row["score"]),
                         ("anthropic", "opus-5", "reviewer", "council", 80))
        self.assertIn(".harness/model-scores.json", str(out["path"]))

    def test_scores_are_keyed_by_provider_model_role_and_task_class(self) -> None:
        self.assertEqual(record(self.dir)[0], 0)
        _, again = record(self.dir, "--score", "90")
        self.assertEqual((again["replaced"], len(self.stored()["scores"])), (True, 1))
        self.assertEqual(self.stored()["scores"][0]["score"], 90)
        _, other = record(self.dir, "--task-class", "review", "--score", "70")
        self.assertEqual((other["replaced"], len(self.stored()["scores"])), (False, 2))
        keys = sorted((r["task_class"], r["score"]) for r in self.stored()["scores"])
        self.assertEqual(keys, [("council", 90), ("review", 70)])

    def test_a_son_never_writes(self) -> None:
        for marker in ("DTS2_SON", "DTS2_SON_BRANCH_PREFIX"):
            code, out = record(self.dir, env={marker: "1"})
            self.assertEqual(code, 2, (marker, out))
            self.assertTrue(out["refused"])
        self.assertFalse((self.dir / ".harness" / "model-scores.json").exists())

    def test_a_score_out_of_range_or_a_blank_key_is_refused(self) -> None:
        for changes in (("--score", "101"), ("--model", " ")):
            code, out = record(self.dir, *changes)
            self.assertEqual(code, 2, changes)
            self.assertFalse(out["ok"])
        self.assertFalse((self.dir / ".harness" / "model-scores.json").exists())


class ShowCase(unittest.TestCase):
    def setUp(self) -> None:
        self.dir: Path = make_tmp_home()
        self.assertEqual(record(self.dir)[0], 0)
        self.assertEqual(record(self.dir, "--role", "builder", "--score", "40")[0], 0)

    def test_show_lists_and_filters_the_rows(self) -> None:
        done = run("show", "--root", str(self.dir), cwd=self.dir)
        self.assertEqual(len(json.loads(done.stdout)["rows"]), 2)
        done = run("show", "--role", "reviewer", "--root", str(self.dir), cwd=self.dir)
        out: dict[str, Any] = json.loads(done.stdout)
        self.assertEqual((out["count"], out["rows"][0]["role"]), (1, "reviewer"))

    def test_show_reads_nothing_when_the_file_is_missing(self) -> None:
        empty: Path = make_tmp_home()
        out = json.loads(run("show", "--root", str(empty), cwd=empty).stdout)
        self.assertEqual((out["count"], out["rows"]), (0, []))


class SeatCase(unittest.TestCase):
    def setUp(self) -> None:
        self.dir: Path = make_tmp_home()

    def seat(self, *extra: str) -> dict[str, Any]:
        done = run("seat", "--seats", "a,b,c", "--root", str(self.dir), *extra, cwd=self.dir)
        return json.loads(done.stdout)

    def test_shadow_is_the_default_and_never_changes_who_votes(self) -> None:
        out = self.seat()
        self.assertEqual((out["seat_preference"], out["seats"], out["unchanged"]), ("shadow", ["a", "b", "c"], True))
        self.assertEqual((out["weighted_votes"], out["tie"]), (False, "REJECT"))

    def test_configured_shadow_and_scores_alone_do_not_reorder_seats(self) -> None:
        (self.dir / ".harness").mkdir(parents=True)
        (self.dir / ".harness" / "config.yaml").write_text("model_scores:\n  seat_preference: shadow\n", encoding="utf-8")
        self.assertEqual(record(self.dir)[0], 0)
        self.assertEqual(self.seat()["seats"], ["a", "b", "c"])

    def test_an_empty_seats_list_is_refused(self) -> None:
        done = run("seat", "--seats", " , ", "--root", str(self.dir), cwd=self.dir)
        self.assertEqual(done.returncode, 2)


class FileContractCase(unittest.TestCase):
    def test_the_state_constant_and_the_ignore_rules_name_the_file(self) -> None:
        self.assertEqual(state_io.MODEL_SCORES_REL, ".harness/model-scores.json")
        ensure_ignored = (PLUGIN_ROOT / "scripts" / "ensure-ignored.py").read_text(encoding="utf-8")
        self.assertIn(".harness/model-scores.json", ensure_ignored)
        self.assertIn(".harness/model-scores.json", (REPO_ROOT / ".gitignore").read_text(encoding="utf-8"))

    def test_privacy_names_the_score_file(self) -> None:
        self.assertIn(".harness/model-scores.json", (REPO_ROOT / "PRIVACY.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
