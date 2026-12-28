"""A `$` word that is the value of a known value-taking gh flag cannot become a flag: gh never reads a flag's value as a flag.
Field report 2026-12-21: `gh pr create --body-file "$S/pr.md"` and `gh run view "$id" --log-failed` were denied as
`admin-flag`, which named a flag the command never had. A free `$` argument still fails closed, under its own reason."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Final

SCRIPTS: Final[Path] = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
import policy_gate  # noqa: E402


def denied(command: str) -> str | None:
    return policy_gate.deny_reason(policy_gate.load_policy(), command)


class ValueExpansion(unittest.TestCase):
    def test_flag_value_expansion_is_allowed(self) -> None:
        for command in (
            'gh pr create --base main --title "t" --body-file "$S/pr.md"',
            'gh pr create --title="$T" --body "$B"',
            'gh pr view 5 --repo "$REPO" --json title',
            'gh pr list -R "$REPO"',
        ):
            with self.subTest(command=command):
                self.assertIsNone(denied(command))

    def test_at_sign_after_scalar_expansion_is_one_word(self) -> None:
        for command in (
            'gh pr create --title fix --body "Fix $ISSUE reported by @reporter"',
            'gh pr create --title t --body "mail $NAME at dev@example.com"',
            'gh pr create --title fix --body "Contact ${REPORTER:-dev@example.com}"',
        ):
            with self.subTest(command=command):
                self.assertIsNone(denied(command))

    def test_assignment_and_redirect_expansions_do_not_split_gh_arguments(self) -> None:
        for command in (
            'GH_REPO=$REPO gh pr create --title "Release $VERSION" --body details',
            'gh pr create --title "Release $VERSION" --body details > $OUT',
            'gh pr create --title "Release $VERSION" --body details 2>$ERR',
        ):
            with self.subTest(command=command):
                self.assertIsNone(denied(command))
        for command in ("GH_REPO=$REPO gh pr merge 5 $FLAG", "gh pr merge 5 $FLAG > $OUT"):
            with self.subTest(command=command):
                self.assertIsNotNone(denied(command))

    def test_multi_word_expansion_inside_quotes_still_fails_closed(self) -> None:
        for command in (
            'gh pr create --title t --body "$@"',
            'gh pr create --title t --body "${args[@]}"',
            'gh pr create --title t --body "${!prefix@}"',
            'gh pr create --title t --body "${@:2}"',
            'gh pr create --title t --body "${!args[@]}"',
            'gh pr create --title t --body "${args[@]:-x}"',
        ):
            with self.subTest(command=command):
                self.assertIsNotNone(denied(command))

    def test_multi_word_expansion_inside_nested_substitution_is_one_word(self) -> None:
        for command in (
            'gh pr create --title fix --body "Details: $(cat "${files[@]}")"',
            'gh pr create --title fix --body "$(printf %s "$@")"',
            'gh pr create --title fix --body "`cat ${files[@]}`"',
        ):
            with self.subTest(command=command):
                self.assertIsNone(denied(command))
        for command in (
            'gh pr create --title t --body "$(cat x) ${args[@]}"',
            'gh pr create --title t --body "${args[@]}$(cat x)"',
            "gh pr create --title t --body \"$(echo '$(' ) ${args[@]} )\"",
            'gh pr create --title t --body "$(echo \\$( ) ${args[@]} )"',
            'gh pr create --title t --body "$(cat x ${args[@]}"',
        ):
            with self.subTest(command=command):
                self.assertIsNotNone(denied(command))

    def test_free_expansion_still_fails_closed_with_its_own_reason(self) -> None:
        for command in ('gh run view "$id" --log-failed', "gh pr merge 5 $FLAG", 'gh pr view "$N"'):
            with self.subTest(command=command):
                reason = denied(command) or ""
                self.assertTrue(reason.startswith("admin-flag"), reason)
                self.assertIn("shell expansion", reason)
                self.assertNotIn("skips branch protection", reason)

    def test_real_admin_flag_keeps_its_reason(self) -> None:
        self.assertEqual(denied("gh pr merge 5 --admin"), "admin-flag: --admin skips branch protection and is denied")
        self.assertIsNotNone(denied('gh pr create --body-file "$S/pr.md" --admin'))


if __name__ == "__main__":
    unittest.main()
