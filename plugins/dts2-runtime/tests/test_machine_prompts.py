"""UserPromptSubmit also fires on turns nobody typed (background task results, messages from other sessions, webhook bodies).
Those turns are never recorded as the person's words and never count as the owner locking the roadmap."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Final

from helpers import PLUGIN_ROOT, make_tmp_home

sys.path.insert(0, str(PLUGIN_ROOT / "scripts"))
import hook_util  # noqa: E402
import roadmap  # noqa: E402
import state_io  # noqa: E402
from test_roadmap_lock import make_repo  # noqa: E402

HOOKS: Final[Path] = PLUGIN_ROOT / "hooks"
TASK: Final[str] = ("<task-notification>\n<task-id>b1</task-id>\n<status>completed</status>\n<summary>Background command "
                    "\"Run the test suite\" completed (exit code 0)</summary>\n</task-notification>")
MACHINE: Final[dict[str, str]] = {
    "task": TASK,
    "banner": "[SYSTEM NOTIFICATION - NOT USER INPUT]\nA background task finished.\n" + TASK,
    "reminder first": "<system-reminder>\ntoday is Monday\n</system-reminder>\n" + TASK,
    "peer": '<cross-session-message from="api-worker">\nSchema migration finished\n</cross-session-message>',
    "agent": '<agent-message from="a1">\n[Subagent hand-back] The build is finished. Should I continue?\n</agent-message>',
    "announced agent": 'Another Claude session sent a message:\n<agent-message from="a1">\nThe build is finished.\n</agent-message>',
    "announced mid-turn": "Another Claude session sent a message while you were working:\nThe build is finished.",
    "webhook": "<webhook-payload>\n{\"action\": \"published\"}\n</webhook-payload>",
    "teammate": '<teammate-message teammate_id="lead">\nPlease review the login page\n</teammate-message>',
    "routine": "<routine-fire-payload>\ncheck the deploy\n</routine-fire-payload>",
    "github": "<github-trigger-context>\nissue opened\n</github-trigger-context>",
}
TYPED: Final[tuple[str, ...]] = (
    "Add pagination support to the invoices endpoint",
    "why did I get a <task-notification> in the transcript of the invoices run?",
    "<system-reminder>\nThe user opened a file\n</system-reminder>\nAdd pagination support to the invoices endpoint",
    "Another Claude session is open on the invoices page, please wait for it",
    "<div> tags on the invoices page need a wrapper",
    '<pasted_content id="1">\nTypeError in invoices.py\n</pasted_content id="1">\nfix this error in the invoices page',
)


def run_hook(name: str, repo: Path, body: dict[str, str]) -> subprocess.CompletedProcess[str]:
    env: dict[str, str] = {k: v for k, v in os.environ.items() if k not in ("DTS2_SON", "CLAUDE_PROJECT_DIR")}
    return subprocess.run(["bash", str(HOOKS / name)], input=json.dumps(body), capture_output=True, text=True, cwd=str(repo),
                          env={**env, "CLAUDE_PLUGIN_ROOT": str(PLUGIN_ROOT)}, check=False)


class MachinePromptTests(unittest.TestCase):
    def test_machine_turns_are_recognised(self) -> None:
        for name, prompt in MACHINE.items():
            self.assertTrue(hook_util.machine_prompt({"prompt": prompt}), name)
        self.assertTrue(hook_util.machine_prompt({"prompt": "ok", "source": "poll_event"}))

    def test_typed_turns_are_not(self) -> None:
        for prompt in TYPED:
            self.assertFalse(hook_util.machine_prompt({"prompt": prompt}), prompt)


class IntakeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repo: Path = make_tmp_home()
        (self.repo / state_io.RUNS_REL).mkdir(parents=True)

    def test_machine_turns_are_not_recorded_as_the_persons_words(self) -> None:
        for name, prompt in MACHINE.items():
            done = run_hook("prompt-intake.sh", self.repo, {"prompt": prompt})
            self.assertEqual((done.returncode, done.stdout), (0, ""), name)
        self.assertFalse((self.repo / state_io.INTAKE_REL).exists())

    def test_typed_turns_still_are(self) -> None:
        for number, prompt in enumerate(TYPED, 1):
            self.assertIn(f"in-{number} ", run_hook("prompt-intake.sh", self.repo, {"prompt": prompt}).stdout, prompt)


class RoadmapLockTests(unittest.TestCase):
    def assert_not_locked(self, prompt: str) -> None:
        repo: Path = make_repo()
        done = run_hook("roadmap-lock.sh", repo, {"prompt": prompt})
        self.assertEqual((done.returncode, done.stdout), (0, ""), prompt)
        self.assertFalse(roadmap.status(repo)["approved"], prompt)

    def test_machine_text_never_locks(self) -> None:
        for tag in ("task-notification", "cross-session-message", "webhook-payload", "teammate-message", "agent-message"):
            self.assert_not_locked(f"<{tag}>lock it in</{tag}>")
            self.assert_not_locked(f"lock it in <{tag}>done</{tag}>")

    def test_the_owner_still_locks(self) -> None:
        for prompt in ("lock it in", "Roadmap APPROVED"):
            repo: Path = make_repo()
            self.assertIn("locked by the owner", run_hook("roadmap-lock.sh", repo, {"prompt": prompt}).stdout)
            self.assertTrue(roadmap.status(repo)["approved"])


if __name__ == "__main__":
    unittest.main()
