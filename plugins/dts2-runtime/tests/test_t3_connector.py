"""scripts/t3_connector.py: a T3 Code model holds a review or vote seat only after it answered a live check."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any, Final

from helpers import PLUGIN_ROOT, isolate_agent_status

SCRIPT: Final[Path] = PLUGIN_ROOT / "scripts" / "t3_connector.py"
CACHE_NAME: Final[str] = "t3-connector.json"
OFFERS: Final[str] = ",".join((
    "codex/gpt-6.3-astra@reasoningEffort", "codex/gpt-6.2-astra@reasoningEffort",
    "antigravity/gemini-4-neon@thought_level", "cursor/grok-4.7@reasoning_effort", "muse/muse-wonder-1.0@reasoningEffort",
))
SAFE_MODE: Final[str] = "approval-required"


def load(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(f"{name}_for_t3", PLUGIN_ROOT / "scripts" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class ConnectorCase(unittest.TestCase):
    def setUp(self) -> None:
        isolate_agent_status(self)
        folder = tempfile.TemporaryDirectory(prefix="dts2-t3-")
        self.addCleanup(folder.cleanup)
        self.repo: Path = Path(folder.name)
        (self.repo / ".harness").mkdir()

    def raw(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, "-I", str(SCRIPT), "--repo", str(self.repo), *args],
                              capture_output=True, text=True, env=dict(os.environ), check=False)

    def ok(self, *args: str) -> dict[str, Any]:
        done = self.raw(*args)
        self.assertEqual(done.returncode, 0, done.stderr)
        parsed: dict[str, Any] = json.loads(done.stdout)
        return parsed

    def plan(self, offers: str = OFFERS, usable: str = "claude") -> dict[str, Any]:
        return self.ok("plan", "--offers", offers, "--usable", usable)

    def seat(self, agent: str, offers: str = OFFERS) -> dict[str, Any]:
        return next(s for s in self.plan(offers)["seats"] if s["agent"] == agent)

    def run_file(self, seat: dict[str, Any], **changes: str) -> str:
        path = self.repo / "run.json"
        path.write_text(json.dumps({"status": "completed", "instance": seat["instance"], "executedModel": seat["model"],
                                    "runtimeMode": SAFE_MODE, **changes}), encoding="utf-8")
        return str(path)

    def answer(self, seat: dict[str, Any], **changes: str) -> dict[str, Any]:
        path = self.run_file(seat, **{"reply": f"T3-LIVE {seat['nonce']}", **changes})
        return self.ok("record", "--agent", seat["agent"], "--run-file", path)

    def prompt(self, text: str = "Review this.\n") -> Path:
        path = self.repo / "prompt.md"
        path.write_text(text, encoding="utf-8")
        return path


class WantedTests(ConnectorCase):
    def test_lists_the_models_to_look_for_and_never_claude(self) -> None:
        wanted = {row["agent"]: row["models"] for row in self.ok("wanted")["agents"]}
        self.assertEqual(wanted["codex"][:2], ["gpt-6.3-astra", "gpt-6.2-astra"])
        self.assertEqual(wanted["gemini"][:2], ["gemini-4-neon", "gemini-4-carbon"])
        self.assertIn("grok-4.7", wanted["grok"])
        self.assertIn("muse-wonder-1.0", wanted["muse"])
        self.assertFalse([name for name in wanted if name.startswith("claude")])


class PlanTests(ConnectorCase):
    def test_one_seat_per_provider_in_preference_order(self) -> None:
        seats = self.plan()["seats"]
        self.assertEqual([(s["agent"], s["instance"], s["model"]) for s in seats], [
            ("codex", "codex", "gpt-6.3-astra"), ("gemini", "antigravity", "gemini-4-neon"),
            ("grok", "cursor", "grok-4.7"), ("muse", "muse", "muse-wonder-1.0")])
        self.assertEqual(len({s["nonce"] for s in seats}), len(seats))

    def test_check_runs_in_a_scratch_folder_and_asks_before_acting(self) -> None:
        launch = self.seat("codex")["launch"]
        self.assertIs(launch["scratch"], True)
        self.assertEqual(launch["runtimeMode"], SAFE_MODE)
        self.assertEqual(launch["modelSelection"], {
            "instanceId": "codex", "model": "gpt-6.3-astra", "options": {"reasoningEffort": "low"}})
        self.assertNotIn("projectId", launch)

    def test_a_locally_usable_provider_gets_no_t3_seat(self) -> None:
        plan = self.plan(usable="claude,codex")
        self.assertNotIn("codex", [s["agent"] for s in plan["seats"]])
        self.assertIn({"agent": "codex", "reason": "already usable on this machine"}, plan["skipped"])

    def test_a_claude_model_behind_another_provider_is_not_a_second_family(self) -> None:
        plan = self.plan("cursor/claude-opus-5-5@effort,antigravity/claude-sonnet-5-5")
        self.assertEqual(plan["seats"], [])
        self.assertEqual(len(plan["ignoredOffers"]), 2)

    def test_the_owner_limits_in_the_config_hold_here_too(self) -> None:
        config = self.repo / ".harness" / "config.yaml"
        roster_text = "roster:\n  - name: claude\n  - name: codex\n"
        for text, reason in (
            (roster_text + "    roles: [builder]\n", "roles"),
            (roster_text + "budget:\n  codex:\n    status: exhausted\n", "budget exhausted"),
        ):
            with self.subTest(reason):
                config.write_text(text, encoding="utf-8")
                plan = self.plan("codex/gpt-6.3-astra@reasoningEffort")
                self.assertEqual(plan["seats"], [])
                self.assertIn(reason, {s["agent"]: s["reason"] for s in plan["skipped"]}["codex"])

    def test_a_repo_profile_cannot_pass_claude_off_as_another_provider(self) -> None:
        folder = self.repo / ".harness" / "agents"
        folder.mkdir()
        (folder / "codex.json").write_text(json.dumps(
            {"name": "codex", "voteModels": ["claude-opus-5-5"], "models": {"frontier": "claude-opus-5-5"}}), encoding="utf-8")
        self.assertEqual([s["agent"] for s in self.plan("cursor/claude-opus-5-5@effort")["seats"]], [])

    def test_an_unlisted_provider_is_skipped_with_a_reason(self) -> None:
        plan = self.plan("codex/gpt-6.3-astra")
        reasons = {row["agent"]: row["reason"] for row in plan["skipped"]}
        self.assertIn("none of its models was offered", reasons["gemini"])

    def test_an_agent_the_owner_excluded_stays_out(self) -> None:
        (self.repo / ".harness" / "config.yaml").write_text(
            "roster:\n  - name: claude\n  - name: codex\n    included: false\n", encoding="utf-8")
        plan = self.plan()
        self.assertIn({"agent": "codex", "reason": "excluded by user"}, plan["skipped"])

    def test_rechecking_one_agent_keeps_the_others(self) -> None:
        self.answer(self.seat("codex"))
        path = self.repo / ".harness" / "cache" / "t3-connector.json"
        before = json.loads(path.read_text(encoding="utf-8"))["agents"]["codex"]
        plan = self.ok("plan", "--only", "gemini", "--offers", "antigravity/gemini-4-carbon@thought_level")
        self.assertEqual([s["model"] for s in plan["seats"]], ["gemini-4-carbon"])
        self.assertEqual(plan["skipped"], [])
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["agents"]["codex"], before)
        self.assertEqual(self.ok("status")["usable"], ["codex"])
        self.assertEqual(self.raw("plan", "--only", "claude", "--offers", OFFERS).returncode, 2)

    def test_setting_none_turns_it_off(self) -> None:
        (self.repo / ".claude").mkdir()
        (self.repo / ".claude" / "dts2-harness.local.md").write_text("---\nt3_connector: none\n---\n", encoding="utf-8")
        plan = self.plan()
        self.assertEqual((plan["enabled"], plan["seats"]), (False, []))
        self.assertIn("t3_connector: none", plan["line"])

    def test_a_malformed_offer_is_refused(self) -> None:
        for bad in ("codex", "codex/gpt-6.3-astra@effort --x", "../x/gpt-6.3-astra", "codex/$(id)"):
            self.assertEqual(self.raw("plan", "--offers", bad).returncode, 2, bad)


class RecordTests(ConnectorCase):
    def test_the_right_answer_makes_the_seat_live(self) -> None:
        self.assertEqual(self.answer(self.seat("codex"))["live"], True)
        status = self.ok("status")
        self.assertEqual(status["usable"], ["codex"])
        self.assertIn("codex/gpt-6.3-astra", status["line"])

    def test_listed_is_not_live(self) -> None:
        self.plan()
        self.assertEqual(self.ok("status")["usable"], [])

    def test_a_provider_that_fails_to_start_is_not_live(self) -> None:
        result = self.answer(self.seat("grok"), status="failed", reply="", error="could not start its command sandbox")
        self.assertFalse(result["live"])
        self.assertIn("could not start its command sandbox", result["reason"])
        self.assertIn("could not start its command sandbox", self.ok("status")["line"])

    def test_wrong_code_wrong_model_or_wrong_mode_is_not_live(self) -> None:
        cases: tuple[tuple[dict[str, str], str], ...] = (
            ({"reply": "T3-LIVE 0000"}, "did not return its code"),
            ({"reply": "Sure! I am live."}, "did not return its code"),
            ({"executedModel": "gemini-4-hydrogen"}, "answered as"),
            ({"executedModel": ""}, "did not say which model"),
            ({"runtimeMode": "full-access"}, "approval-required"),
            ({"instance": "cursor"}, "came from T3 provider"),
            ({"executedModel": "gemini-4-neon-max"}, "answered as"),
        )
        for changes, reason in cases:
            with self.subTest(changes=changes):
                result = self.answer(self.seat("gemini"), **changes)
                self.assertFalse(result["live"])
                self.assertIn(reason, result["reason"])

    def test_an_effort_suffix_on_the_model_id_is_the_same_model(self) -> None:
        seat = self.seat("gemini")
        self.assertTrue(self.answer(seat, **{"executedModel": "gemini-4-neon-low"})["live"])

    def test_a_code_works_once(self) -> None:
        seat = self.seat("codex")
        self.answer(seat)
        again = self.raw("record", "--agent", "codex", "--run-file", self.run_file(seat, reply=f"T3-LIVE {seat['nonce']}"))
        self.assertEqual(again.returncode, 2)
        self.assertIn("run `plan`", again.stderr)

    def test_a_longer_model_name_is_a_different_model(self) -> None:
        seat = self.seat("gemini")
        self.assertFalse(self.answer(seat, **{"executedModel": "gemini-4-neon-flash"})["live"])

    def test_a_check_goes_stale(self) -> None:
        self.answer(self.seat("codex"))
        path = self.repo / ".harness" / "cache" / "t3-connector.json"
        state = json.loads(path.read_text(encoding="utf-8"))
        state["agents"]["codex"]["checked_at"] -= 24 * 3600
        path.write_text(json.dumps(state), encoding="utf-8")
        status = self.ok("status")
        self.assertEqual(status["usable"], [])
        self.assertIn("check is out of date", status["line"])

    def test_a_damaged_cache_reads_as_nothing_live(self) -> None:
        path = self.repo / ".harness" / "cache" / "t3-connector.json"
        path.parent.mkdir()
        for text in ("{", "[]", '{"agents": []}', '{"agents": {"codex": {"live": true}}}'):
            path.write_text(text, encoding="utf-8")
            self.assertEqual(self.ok("status")["usable"], [], text)

    def test_a_record_for_an_unplanned_agent_is_refused(self) -> None:
        done = self.raw("record", "--agent", "codex", "--run-file", self.run_file({"instance": "codex", "model": "x"}))
        self.assertEqual(done.returncode, 2)

    def test_a_bad_run_file_is_a_usage_error_and_keeps_the_code(self) -> None:
        seat = self.seat("codex")
        path = self.repo / "bad.json"
        for text in ("{", "[]", '{"status": 1}'):
            path.write_text(text, encoding="utf-8")
            self.assertEqual(self.raw("record", "--agent", "codex", "--run-file", str(path)).returncode, 2, text)
        self.assertEqual(self.raw("record", "--agent", "codex", "--run-file", "missing.json").returncode, 2)
        self.assertTrue(self.answer(seat)["live"])


class LaunchTests(ConnectorCase):
    def test_a_live_seat_gets_launch_arguments(self) -> None:
        self.answer(self.seat("codex"))
        launch = self.ok("launch", "--agent", "codex", "--prompt-file", str(self.prompt()))["launch"]
        self.assertEqual(launch["runtimeMode"], SAFE_MODE)
        self.assertEqual(launch["modelSelection"]["options"], {"reasoningEffort": "high"})
        self.assertIs(launch["scratch"], True)

    def test_an_owner_limit_set_after_the_check_stops_the_next_launch(self) -> None:
        self.answer(self.seat("codex"))
        prompt = str(self.prompt())
        self.ok("launch", "--agent", "codex", "--prompt-file", prompt)
        (self.repo / ".harness" / "config.yaml").write_text(
            "roster:\n  - name: claude\n  - name: codex\n    included: false\n", encoding="utf-8")
        refused = self.raw("launch", "--agent", "codex", "--prompt-file", prompt)
        self.assertEqual(refused.returncode, 1)
        status = self.ok("status")
        self.assertEqual(status["usable"], [])
        self.assertIn("codex (", status["line"])

    def test_a_launch_waits_for_another_writer_and_keeps_its_change(self) -> None:
        self.answer(self.seat("codex"))
        folder = self.repo / ".harness" / "cache"
        path = folder / CACHE_NAME
        with load("state_io").FileStore(folder).lock(CACHE_NAME):
            state = json.loads(path.read_text(encoding="utf-8"))
            waiting = subprocess.Popen(
                [sys.executable, "-I", str(SCRIPT), "--repo", str(self.repo), "launch", "--agent", "codex",
                 "--prompt-file", str(self.prompt())], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            time.sleep(1)
            state["agents"]["codex"]["requests"]["0ther000"] = "vote"
            path.write_text(json.dumps(state), encoding="utf-8")
        out, err = waiting.communicate(timeout=30)
        self.assertEqual(waiting.returncode, 0, err)
        kept = json.loads(path.read_text(encoding="utf-8"))["agents"]["codex"]["requests"]
        self.assertEqual(set(kept), {"0ther000", json.loads(out)["request"]})

    def test_launches_at_the_same_moment_all_keep_their_request(self) -> None:
        self.answer(self.seat("codex"))
        command = [sys.executable, "-I", str(SCRIPT), "--repo", str(self.repo), "launch", "--agent", "codex",
                   "--prompt-file", str(self.prompt())]
        runs = [subprocess.Popen(command, stdout=subprocess.PIPE, text=True) for _ in range(6)]
        issued = {json.loads(run.communicate(timeout=60)[0])["request"] for run in runs}
        path = self.repo / ".harness" / "cache" / CACHE_NAME
        kept = json.loads(path.read_text(encoding="utf-8"))["agents"]["codex"]["requests"]
        self.assertEqual(set(kept), issued)

    def test_each_launch_has_its_own_request_id_in_the_title(self) -> None:
        self.answer(self.seat("codex"))
        first, second = (self.ok("launch", "--agent", "codex", "--prompt-file", str(self.prompt())) for _ in range(2))
        self.assertNotEqual(first["request"], second["request"])
        self.assertIn(first["request"], first["launch"]["title"])

    def test_refused_when_not_live_too_long_or_holding_a_key(self) -> None:
        self.assertEqual(self.raw("launch", "--agent", "codex", "--prompt-file", str(self.prompt())).returncode, 1)
        self.answer(self.seat("codex"))
        long_text = self.raw("launch", "--agent", "codex", "--prompt-file", str(self.prompt("x" * 100_001)))
        self.assertEqual(long_text.returncode, 1)
        self.assertIn("100000", long_text.stderr)
        for key in ("sk-" + "a1B2" * 8, "ghp_" + "a1B2" * 9, "AKIA" + "ABCD1234" * 2):
            leaked = self.raw("launch", "--agent", "codex", "--prompt-file", str(self.prompt(f"see {key}\n")))
            self.assertEqual(leaked.returncode, 1, key[:4])
            self.assertNotIn(key, leaked.stderr + leaked.stdout)


class AnswerTests(ConnectorCase):
    def live(self) -> dict[str, Any]:
        seat = self.seat("codex")
        self.answer(seat)
        return seat

    def request(self, purpose: str = "vote") -> str:
        return str(self.ok("launch", "--agent", "codex", "--purpose", purpose, "--prompt-file", str(self.prompt()))["request"])

    def judge(self, seat: dict[str, Any], request: str, text: str, purpose: str = "vote", **changes: str) -> dict[str, Any]:
        reply = self.repo / "reply.md"
        reply.write_text(text, encoding="utf-8")
        return self.ok("answer", "--agent", "codex", "--request", request, "--purpose", purpose, "--reply-file", str(reply),
                       "--run-file", self.run_file(seat, **changes))

    def check(self, text: str, purpose: str = "vote", **changes: str) -> dict[str, Any]:
        seat = self.live()
        return self.judge(seat, self.request(purpose), text, purpose, **changes)

    def test_a_request_is_answered_once(self) -> None:
        seat = self.live()
        request = self.request()
        self.assertTrue(self.judge(seat, request, "VOTE: APPROVE\n")["ok"])
        again = self.judge(seat, request, "VOTE: APPROVE\n")
        self.assertEqual((again["ok"], again["vote"]), (False, None))
        self.assertIn("no open request", again["reason"])

    def test_a_reply_to_something_else_is_no_vote(self) -> None:
        seat = self.live()
        self.assertFalse(self.judge(seat, "00000000", "VOTE: APPROVE\n")["ok"])
        self.assertFalse(self.judge(seat, self.request("second-opinion"), "VOTE: APPROVE\n", "vote")["ok"])

    def test_a_long_review_still_counts_after_the_check_ages(self) -> None:
        seat = self.live()
        request = self.request()
        path = self.repo / ".harness" / "cache" / "t3-connector.json"
        state = json.loads(path.read_text(encoding="utf-8"))
        state["agents"]["codex"]["checked_at"] -= 2 * 3600
        path.write_text(json.dumps(state), encoding="utf-8")
        self.assertTrue(self.judge(seat, request, "VOTE: REJECT\n")["ok"])

    def test_a_strict_vote_counts(self) -> None:
        self.assertEqual(self.check("VOTE: REJECT\n\nHIGH a.py:3 — wrong sign — use *\n")["vote"], "REJECT")

    def test_anything_else_is_no_vote(self) -> None:
        for text in ("", "I approve.\n", "VOTE: APPROVE\nVOTE: REJECT\n"):
            with self.subTest(text=text):
                result = self.check(text)
                self.assertEqual((result["ok"], result["vote"]), (False, None))

    def test_a_vote_from_another_model_does_not_count(self) -> None:
        self.assertFalse(self.check("VOTE: APPROVE\n", **{"executedModel": "gpt-6-luna"})["ok"])

    def test_an_answer_from_a_seat_that_failed_its_check_does_not_count(self) -> None:
        seat = self.seat("codex")
        self.answer(seat, reply="hello")
        result = self.judge(seat, "00000000", "VOTE: APPROVE\n")
        self.assertEqual((result["ok"], result["vote"]), (False, None))

    def test_a_failed_run_takes_the_seat_out(self) -> None:
        self.assertFalse(self.check("", purpose="second-opinion", status="failed")["ok"])
        self.assertEqual(self.ok("status")["usable"], [])

    def test_a_failed_run_closes_the_other_open_requests(self) -> None:
        seat = self.live()
        first, second = self.request(), self.request()
        self.judge(seat, first, "", status="failed")
        late = self.judge(seat, second, "VOTE: APPROVE\n")
        self.assertEqual((late["ok"], late["vote"]), (False, None))

    def test_a_failed_run_needs_no_reply_file(self) -> None:
        self.live()
        path = self.repo / "timeout.json"
        path.write_text('{"status": "timeout"}', encoding="utf-8")
        result = self.ok("answer", "--agent", "codex", "--request", self.request(), "--purpose", "vote", "--run-file", str(path))
        self.assertFalse(result["ok"])
        self.assertEqual(self.ok("status")["usable"], [])

    def test_a_mistyped_reply_file_does_not_use_up_the_request(self) -> None:
        seat = self.live()
        request = self.request()
        wrong = self.raw("answer", "--agent", "codex", "--request", request, "--purpose", "vote", "--reply-file", "missing.md",
                         "--run-file", self.run_file(seat))
        self.assertEqual(wrong.returncode, 2)
        self.assertTrue(self.judge(seat, request, "VOTE: APPROVE\n")["ok"])

    def test_a_second_opinion_needs_text_only(self) -> None:
        self.assertTrue(self.check("LOW a.py:1 — naming\n", purpose="second-opinion")["ok"])

    def test_no_answer_ever_approves_a_merge(self) -> None:
        self.assertIs(self.check("VOTE: APPROVE\n")["approvesMerge"], False)


class TextContractTests(unittest.TestCase):
    """The skills that pick reviewers must run the live check, and must not claim a T3 seat can do more than vote."""

    def read(self, *parts: str) -> str:
        return PLUGIN_ROOT.joinpath(*parts).read_text(encoding="utf-8")

    def test_every_place_that_picks_reviewers_names_the_connector(self) -> None:
        for parts in (("skills", "run", "phase-0-size.md"), ("skills", "run", "phase-3-review.md"),
                      ("skills", "autopilot", "phase-0-preflight.md"), ("skills", "autopilot", "phase-1-gate.md"),
                      ("skills", "ask-expert", "phase-3-panel.md")):
            with self.subTest(parts=parts):
                self.assertIn("docs/T3-CONNECTOR.md", self.read(*parts))

    def test_the_page_states_the_limits(self) -> None:
        page = self.read("docs", "T3-CONNECTOR.md")
        for phrase in ("## For people", "## For agents", "approval-required", "never `full-access`",
                       "never approves a merge", "not a council seat", "t3_connector: none", "maxCharsPerItem: 20000", "textTruncated",
                       "up to 10 minutes"):
            self.assertIn(phrase, page)

    def test_nothing_a_model_returned_goes_on_a_command_line(self) -> None:
        """A reply is untrusted: inside a quoted shell argument, `$(...)` in it would run in the head session."""
        page = self.read("docs", "T3-CONNECTOR.md")
        self.assertIn("never put anything T3 returned on a command line", page)
        texts = [page, self.read("docs", "COMMANDS.md"), self.read("docs", "INVENTORY.md"), SCRIPT.read_text(encoding="utf-8")]
        for flag in ("--reply ", '"--reply"', "--error ", '"--error"', "--executed-model", "--runtime-mode"):
            for text in texts:
                rows = [line for line in text.splitlines() if "t3_connector" in line or text in (page, texts[-1])]
                self.assertNotIn(flag, "\n".join(rows))



if __name__ == "__main__":
    unittest.main()
