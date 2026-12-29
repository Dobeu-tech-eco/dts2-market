"""Quoted shell operators (a grep `\\|` pattern) do not split a command, so a read-only line naming merge is not unparseable."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Final

PLUGIN_ROOT: Final[Path] = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PLUGIN_ROOT / "scripts"))
import guard  # noqa: E402

PREFIX: Final[str] = "lane-a"
GREP: Final[str] = 'cd .harness && grep -nA12 "^supervisor:\\|^budget:\\|^merge:" .harness/config.yaml | head -50'
READ_ONLY: Final[tuple[str, ...]] = (
    GREP,
    'grep -n "push\\|merge" .harness/config.yaml 2>/dev/null | head',
    "grep -rn 'merge; push' docs | head -5",
    'grep -c "^merge:" $(git rev-parse --show-toplevel)/.harness/config.yaml',
    'echo "a|b;c merge" > /dev/null',
)
# A quote that never closes runs to the end of the line, so what follows it is text.
UNCLOSED_TEXT: Final[tuple[str, ...]] = (
    'echo "oops; git push origin main',
    "echo 'x && gh pr merge 5",
    'echo "unclosed ; gh api repos/o/r/pulls/5/merge -X PUT',
)
UNCLOSED_COMMAND: Final[tuple[str, ...]] = (
    'bash -c "git push origin main',
    'eval "git pu"sh origin main"',
    'git push origin "main',
)


def bash(command: str) -> dict[str, Any]:
    return {"tool_name": "Bash", "tool_input": {"command": command}}


class QuotedOperatorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="dts2-quoted-"))

    def test_quoted_operators_do_not_split(self) -> None:
        self.assertEqual(guard.segments('grep "a\\|b" f | head; x'), [["grep", "a\\|b", "f"], ["head"], ["x"]])
        self.assertEqual(guard.segments(r"echo a\;b && ls"), [["echo", "a;b"], ["ls"]])

    def test_read_only_commands_naming_merge_parse(self) -> None:
        for command in READ_ONLY:
            with self.subTest(command=command):
                self.assertIsNone(guard.merge_denial(bash(command), self.root))
                self.assertIsNone(guard.son_denial(bash(command), PREFIX))

    def test_an_unclosed_quote_is_text_unless_a_shell_runs_it(self) -> None:
        for command in UNCLOSED_TEXT:
            with self.subTest(command=command):
                self.assertIsNone(guard.merge_denial(bash(command), self.root))
                self.assertIsNone(guard.son_denial(bash(command), PREFIX))
        for command in UNCLOSED_COMMAND:
            with self.subTest(command=command):
                self.assertIsNotNone(guard.merge_denial(bash(command), self.root))
                self.assertIsNotNone(guard.son_denial(bash(command), PREFIX))

    def test_real_publish_after_a_quoted_operator_is_still_seen(self) -> None:
        words = guard.segments('grep "a;b" f && git ' + "push origin main")
        self.assertIn(["git", "push", "origin", "main"], words)

    def test_quote_in_a_comment_does_not_hide_the_next_line(self) -> None:
        command = "echo ready # don't publish yet\ngit " + "push --force origin main\n# '"
        self.assertIn(["git", "push", "--force", "origin", "main"], guard.segments(command))
        self.assertIsNotNone(guard.merge_denial(bash(command), self.root))

    def test_hash_inside_a_word_is_not_a_comment(self) -> None:
        self.assertEqual(guard.segments("echo a#b; ls"), [["echo", "a#b"], ["ls"]])


if __name__ == "__main__":
    unittest.main()
