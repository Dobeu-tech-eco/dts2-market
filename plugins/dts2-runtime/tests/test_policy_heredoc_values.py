"""Heredocs and gh flag values that come from a shell expansion (field report, 2026-12-21).

A heredoc fed to a data command (`cat`, `tee`, `git commit -F -`, `gh pr create --body-file -`) is text, not commands: its
body must not be parsed as shell lines by the policy gate or the merge guard. A heredoc fed to a shell or interpreter, an
unquoted body's `$(...)`, and an unquoted expansion in a gh command (the shell splits it, so it can add `--admin`) all stay
refused, as do force pushes, deploys and free `$` arguments. Each refused case below has its own test line."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Final

SCRIPTS: Final[Path] = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
import guard  # noqa: E402
import policy_gate  # noqa: E402

CWD: Final[Path] = Path(__file__).resolve().parent


def denied(command: str) -> str | None:
    return policy_gate.deny_reason(policy_gate.load_policy(), command)


def merge_denied(command: str) -> str | None:
    return guard.merge_denial({"tool_name": "Bash", "tool_input": {"command": command}}, CWD)


PR_BODY: Final[str] = (
    'gh pr create --base main --title "fix: gate" --body "$(cat <<\'EOF\'\n'
    "## Summary\n"
    "- `gh pr merge --admin` is still refused; we don't push --force.\n"
    "EOF\n"
    ')"'
)

DATA_HEREDOCS: Final[tuple[str, ...]] = (
    PR_BODY,
    "cat > notes.md <<'EOF'\n`gh pr merge` needs approval\ngit push --force is denied, don't merge yet\nEOF",
    "git commit -F - <<'EOF'\nfix: never git push -f; it's denied\nEOF",
    "tee notes.md <<'EOF' >/dev/null\ngit push --force is denied\nEOF",
    'git commit -s -m "$(cat <<\'EOF\'\nfix: never git push -f\nEOF\n)"',
    "cat <<-'EOF' >> notes.md\n\tgit push --force stays denied\n\tEOF",
    "gh pr comment 5 --body-file - <<'EOF'\n$(gh pr merge 5 --admin) is text here\nEOF",
)


class DataHeredocsPass(unittest.TestCase):
    def test_policy_gate_allows_data_heredocs(self) -> None:
        for command in DATA_HEREDOCS:
            with self.subTest(command=command):
                self.assertIsNone(denied(command))

    def test_merge_guard_allows_data_heredocs(self) -> None:
        for command in DATA_HEREDOCS:
            with self.subTest(command=command):
                self.assertIsNone(merge_denied(command))

    def test_a_repo_kept_in_a_hooks_like_folder_can_still_write_text(self) -> None:
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            repo: str = os.path.join(tmp, "webhooks", "api")
            os.makedirs(os.path.join(repo, ".git", "hooks"))
            self.addCleanup(os.chdir, os.getcwd())
            os.chdir(repo)
            self.assertIsNone(denied("cat > a.md <<'EOF'\ngit push --force is denied\nEOF"))
            self.assertIsNotNone(denied("cat > hooks/a <<'EOF'\ngit push --force\nEOF"))
            os.chdir(os.path.join(repo, ".git", "hooks"))
            self.assertIsNotNone(denied("cat > a.md <<'EOF'\ngit push --force\nEOF"))

    def test_command_after_a_data_heredoc_is_still_judged(self) -> None:
        self.assertTrue((denied("cat > a.md <<'EOF'\nhello\nEOF\ngit push --force") or "").startswith("force-push"))
        self.assertIsNotNone(merge_denied("cat > a.md <<'EOF'\nhello\nEOF\ngit push --force origin main"))


class GhValueExpansionsPass(unittest.TestCase):
    def test_quoted_values_of_value_flags_pass(self) -> None:
        for command in (
            'gh pr create --title "$T" --body "$B" --base main --head "$BR"',
            'gh pr list --limit "$N" --jq "$Q" --json number',
            'gh pr create --title "$(cat t.txt)" --body-file "$S/pr.md"',
            'gh -R "$REPO" pr view 5 --json title',
        ):
            with self.subTest(command=command):
                self.assertIsNone(denied(command))


class StillRefused(unittest.TestCase):
    def assert_refused(self, command: str, prefix: str) -> None:
        reason: str = denied(command) or ""
        self.assertTrue(reason.startswith(prefix), f"{command!r} -> {reason!r}")

    def test_literal_admin(self) -> None:
        for command in ("gh pr merge 5 --admin", "gh pr merge 5 --admin=true", "gh -R o/r pr merge 5 --squash --admin"):
            with self.subTest(command=command):
                self.assert_refused(command, "admin-flag")

    def test_admin_reachable_through_an_expansion(self) -> None:
        for command in (
            "gh pr merge 5 $FLAG",                      # free, unquoted
            'gh pr merge 5 "$FLAG"',                    # free, quoted: "--admin" is still one flag word
            "gh pr merge 5 --body $B",                  # a value, but unquoted: B='x --admin' splits
            "gh pr merge 5 --subject=$S",               # same, glued form
            "gh pr create --title $(cat t.txt)",        # unquoted command substitution can add a flag
            "gh pr merge 5 -b x `printf -- --admin`",   # backticks, unquoted
            "gh -R $REPO pr merge 5",                   # unquoted global value
            "F=--admin; gh pr merge 5 $F",
            "gh pr merge 5 --body \"$B\" $(echo --admin)",
            'gh pr merge 5 --body "$@"',                # quoted, but "$@" is many words
            'gh pr create --title "${ARGS[@]}"',        # same for an array
            'gh pr create -t "${!PRE@}"',
            'gh pr merge 5 -s "$X"',                    # -s is a boolean in gh pr merge, so "$X" is free
            'gh pr create -t "$T"',                     # short forms are not exempt: their meaning varies by sub-command
        ):
            with self.subTest(command=command):
                self.assert_refused(command, "admin-flag")

    def test_free_dollar_arguments(self) -> None:
        for command in ('gh run rerun "$id" --failed', 'gh pr edit "$N"', "gh -R $R pr view 5"):
            with self.subTest(command=command):
                self.assert_refused(command, "admin-flag")

    def test_force_pushes(self) -> None:
        for command in ("git push --force", "git push -f origin main", "git push origin +main", "git push --force-with-lease",
                        'git push origin "$BRANCH"', "git push --forc origin main"):
            with self.subTest(command=command):
                self.assert_refused(command, "force-push")

    def test_deploys(self) -> None:
        for command, prefix in (("vercel deploy --prod", "deploy-vercel"), ("vercel --prod", "deploy-vercel"),
                                ("npx wrangler deploy", "deploy-wrangler"), ("fly deploy", "deploy-fly"),
                                ("netlify deploy", "deploy-netlify"), ("supabase db push", "deploy-supabase")):
            with self.subTest(command=command):
                self.assert_refused(command, prefix)

    def test_heredoc_a_data_reader_can_still_run(self) -> None:
        # An editor, a preprocessor, a compression program or a bash 5.3 or arithmetic substitution can run the body, so
        # both gates judge it as commands.
        for command in (
            "GIT_EDITOR=bash git commit -e -F - <<'EOF'\ngit push --force origin main\nEOF",
            "git commit --edit -F - <<'EOF'\ngit push --force origin main\nEOF",
            "git commit -veF - <<'EOF'\ngit push --force origin main\nEOF",
            "export EDITOR=bash; git commit -e -F - <<'EOF'\ngit push --force\nEOF",
            "VISUAL=bash git tag -a v1 -e -F - <<'EOF'\ngit push --force\nEOF",
            "tee run.txt <<'EOF' >/dev/null; rg --pre bash x run.txt\ngit push --force\nEOF",
            "sort -S 1 --compress-program=bash <<'EOF'\ngit push --force\nEOF",
            "cat <<EOF\n${ gh pr merge 5 --admin; }\nEOF",
            "cat <<EOF\n${| gh pr merge 5 --admin; }\nEOF",
            "cat <<EOF\n$((a[$(gh pr merge 5 --admin)]))\nEOF",
        ):
            with self.subTest(command=command):
                self.assertIsNotNone(denied(command))
                self.assertFalse(guard.heredoc_view(command).stripped)

    def test_only_allowlisted_lines_are_read_as_text(self) -> None:
        # The body is read as text only for quoted heredocs fed to cat or tee (into a plain file), git commit, or a gh
        # create/edit/comment/review, with no other command, wrapper or assignment on the line.
        for command in (
            "cat <<EOF > f.txt\ngit push --force\nEOF",                         # unquoted: the shell expands the body
            "wc -l <<'EOF'\ngit push --force\nEOF",                             # not an allowlisted reader
            "jq . <<'EOF'\ngit push --force\nEOF",
            "gh api repos/o/r/issues --input - <<'EOF'\ngit push --force\nEOF",
            "gh pr create --editor --body-file - <<'EOF'\ngit push --force\nEOF",
            "env cat <<'EOF'\ngit push --force\nEOF",                           # a wrapper
            "X=1 cat <<'EOF'\ngit push --force\nEOF",                           # an assignment
            "cat > a.md <<'EOF'; ./x\ngit push --force\nEOF",                    # a second command that can run a file
            "cat > a.md <<'EOF'; cp a.md b\ngit push --force\nEOF",              # or move it
            "git commit -c HEAD -F - <<'EOF'\ngit push --force\nEOF",            # an option outside the list
            "/bin/cat > a.md <<'EOF'\ngit push --force\nEOF",                    # a path as the command
            "cat > \"$F\" <<'EOF'\ngit push --force\nEOF",                       # an expanded target
        ):
            with self.subTest(command=command):
                self.assertIsNotNone(denied(command))
                self.assertFalse(guard.heredoc_view(command).stripped)

    def test_heredoc_target_symlinked_into_git_dir_stays_judged(self) -> None:
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, ".git", "hooks"))
            os.symlink(os.path.join(tmp, ".git", "hooks"), os.path.join(tmp, "h"))
            cwd: str = os.getcwd()
            os.chdir(tmp)
            try:
                command: str = "cat > h/pre-push <<'EOF'\ngit push --force origin main\nEOF"
                self.assertFalse(guard.heredoc_view(command).stripped)
                self.assertIsNotNone(denied(command))
            finally:
                os.chdir(cwd)

    def test_heredoc_write_to_custom_hooks_dir_stays_judged(self) -> None:
        # core.hooksPath can point anywhere, so a file named like a git hook, or any path through a hooks-like folder
        # (.husky, .githooks, myhooks), is judged as commands too.
        for command in (
            "cat > .husky/pre-push <<'EOF'\ngit push --force origin main\nEOF",
            "tee .githooks/pre-commit <<'EOF' >/dev/null\ngh pr merge 5 --admin\nEOF",
            "cat > myhooks/pre-push <<'EOF'\ngit push --force origin main\nEOF",
            "cat > tools/pre-push <<'EOF'\ngit push --force origin main\nEOF",
            "tee ci/post-checkout <<'EOF' >/dev/null\ngit push -f\nEOF",
        ):
            with self.subTest(command=command):
                self.assertFalse(guard.heredoc_view(command).stripped)
                self.assertIsNotNone(denied(command))

    def test_heredoc_dot_source_and_hook_writes_stay_judged(self) -> None:
        # The `.` builtin sources a file, and a write anywhere under the git dir (or a patch) can install a hook that a later
        # git command runs, so both gates judge the body as commands.
        for command in (
            "cat <<'EOF' > run.txt; . run.txt\ngit push --force origin main\nEOF",
            "tee run.txt <<'EOF' >/dev/null; builtin . run.txt\ngh pr merge 5 --admin\nEOF",
            "tee run.txt <<'EOF' >/dev/null; command . run.txt\ngit push --force\nEOF",
            "cat > \"$GIT_DIR/hooks/pre-push\" <<'EOF'\ngit push --force origin main\nEOF",
            "cat > .git/./hooks/pre-push <<'EOF'\ngit push --force origin main\nEOF",
            "tee .git/modules/sub/hooks/pre-push <<'EOF'\ngit push --force\nEOF",
            "cat > \"$(git rev-parse --git-path hooks)/pre-push\" <<'EOF'\ngit push --force\nEOF",
            "git apply --unsafe-paths <<'EOF'\ngit push --force\nEOF",
            "git am <<'EOF'\ngit push --force\nEOF",
        ):
            with self.subTest(command=command):
                self.assertIsNotNone(denied(command))
                self.assertFalse(guard.heredoc_view(command).stripped)

    def test_heredoc_fed_to_a_shell(self) -> None:
        for command in (
            "bash <<'EOF'\ngh pr merge 5 --admin\nEOF",
            "sh -s <<'EOF'\ngit push --force\nEOF",
            "cat <<'EOF' | sh\ngit push --force\nEOF",
            "eval \"$(cat <<'EOF'\ngit push -f\nEOF\n)\"",
            "source /dev/stdin <<'EOF'\ngit push -f\nEOF",
            "ssh host <<'EOF'\ngit push --force\nEOF",
            "tee run.sh <<'EOF' >/dev/null && bash run.sh\ngit push -f\nEOF",
            "cat <<'EOF' > >(bash)\ngit push --force\nEOF",               # process substitution hides bash
            "tee >(sh) <<'EOF'\ngit push --force\nEOF",
            "cat > .git/hooks/pre-push <<'EOF'\ngit push --force origin main\nEOF\ngit push",
            "git -c core.hooksPath=h commit -F - <<'EOF'\ngit push --force\nEOF",
            'cat() { "$SHELL"; }; cat <<\'EOF\'\ngit push --force\nEOF',   # cat redefined as a shell
            "function cat { $SHELL; }; cat <<'EOF'\ngit push --force\nEOF",
            "hash -p /bin/sh cat; cat <<'EOF'\ngit push --force\nEOF",
            "PATH=.:$PATH cat <<'EOF'\ngit push --force\nEOF",
            "$RUNNER <<'EOF'\ngit push --force\nEOF",
        ):
            with self.subTest(command=command):
                self.assertIsNotNone(denied(command))

    def test_heredoc_fed_to_an_interpreter(self) -> None:
        for command in (
            "python3 - <<'EOF'\nimport subprocess\nsubprocess.run(['git', 'push', '--force'])\nEOF",
            "node <<'EOF'\nrequire('child_process').execSync('gh pr merge 1 --admin')\nEOF",
            "xargs gh pr merge 5 <<'EOF'\n--admin\nEOF",
        ):
            with self.subTest(command=command):
                self.assert_refused(command, "heredoc-exec")

    def test_heredoc_fed_to_a_versioned_or_alternate_interpreter(self) -> None:
        body: str = "import subprocess\nsubprocess.run(['git', 'push', '--force', 'origin', 'main'])\n"
        for interpreter in ("python3.12", "/usr/bin/python3.12", "pypy3", "ipython", "node18", "nodejs20", "ruby3.3",
                            "perl5.36", "php8.2", "lua5.4", "julia", "tsx", "ts-node", "Rscript-4"):
            command: str = f"{interpreter} <<'EOF'\n{body}EOF"
            with self.subTest(command=command):
                self.assert_refused(command, "heredoc-exec")

    def test_unquoted_body_substitution_runs(self) -> None:
        self.assert_refused("cat <<EOF\n$(gh pr merge 5 --admin)\nEOF", "admin-flag")
        self.assert_refused("cat <<EOF\n`git push --force`\nEOF", "force-push")
        self.assertIsNotNone(merge_denied("cat <<EOF\n$(git push --force origin main)\nEOF"))

    def test_lookalikes_are_not_heredocs(self) -> None:
        for command in (
            "cat <<'EOF'\ngit push --force",                       # never closed: judged as written
            'echo "<<EOF"; git push -f\nEOF',                       # quoted, not an operator
            "echo x # cat <<EOF\ngit push -f\nEOF",                 # a comment, not an operator
            "echo $((1<<2))\ngit push -f\n2",                       # arithmetic shift, not an operator
            "myscript <<'EOF'\ngit push -f\nEOF",                   # unknown receiver: fails closed
            # bash joins "a\" with "EOF", so the first body ends at the second EOF and git push -f runs
            "cat <<EOF\na\\\nEOF\ncat <<'X'\nEOF\ngit push -f\nX",
        ):
            with self.subTest(command=command):
                self.assert_refused(command, "force-push")


if __name__ == "__main__":
    unittest.main()
