"""What the gates refuse and what they leave alone, as two tables: ordinary commands that must pass, and commands that visibly break a rule
and must be refused. A gate refuses only what the line shows. Each command is judged, never run."""
from __future__ import annotations

import os
import signal
import sys
import time
import unittest
from typing import Final
from unittest import mock

from helpers import PLUGIN_ROOT

sys.path.insert(0, str(PLUGIN_ROOT / "scripts"))
import guard  # noqa: E402
import policy_gate  # noqa: E402
from test_guard_everyday import GateCase  # noqa: E402

OWNER_PUSH: Final[str] = "git push origin main"
OWN: Final[str] = ".claude/settings.local.json"
SWITCHES: Final[str] = ".claude/dts2-harness.local.md"
SHA: Final[str] = "a" * 40

PASSES: Final[tuple[str, ...]] = (
    # Reads through a variable, a loop or a substitution.
    'gh pr view "$n" --repo o/r --json title',
    '"$TOOL" test && gh pr list --repo o/r',
    'gh api "repos/o/r/pulls/$n" --jq .merged',
    'gh run view "$(gh run list --limit 1 --json databaseId --jq ".[0].databaseId")" --log-failed',
    "gh run rerun $id --failed",
    "gh pr edit $N --add-label ready",
    'gh pr create --title "$T" --body "$(cat body.md)"',
    "gh pr create --title t --body \"${args[@]}\"",
    "for n in 4 5 6; do gh pr view $n --json state --jq .state; done",
    "while read -r n; do gh pr view $n; done < numbers.txt",
    "gh api graphql -F query=@file.graphql -f note=merge",
    "gh api graphql --input query.json",
    'PY=.venv/bin/python; "$PY" -c 1; git status',
    "$RUN git status",
    # A policy word in a text, a pattern, a file name or a comment.
    f"cat > file.txt <<'EOF'\n{OWNER_PUSH}\nEOF\necho \"$(cat file.txt)\"",
    f"cat > notes.md <<EOF\nThe owner runs {OWNER_PUSH} on $(date)\nEOF",
    f"wc -l <<'EOF'\n{OWNER_PUSH}\nEOF",
    f"cat > run.sh <<'EOF'\n{OWNER_PUSH}\nEOF\nchmod +x run.sh; ls -l run.sh",
    f"tee docs/how.md <<'EOF' > /dev/null\n{OWNER_PUSH} --force\nEOF",
    "python3 - <<'EOF'\nprint('git')\nEOF",
    f"python3 - <<'EOF'\nimport re\nprint(re.sub('push', 'pull', '{OWNER_PUSH}'))\nEOF",
    "node -e 'a.push(1)' && $RUN test",
    "node <<'EOF'\nconst a = []; a.push('gh pr merge 5 --admin');\nEOF",
    'grep -n "DROP TABLE" file.sql',
    f"grep -rn '{OWNER_PUSH}' docs | head",
    "rg -n 'gh pr merge .* --admin' plugins",
    "sed -n '/git push --force/,/^$/p' README.md",
    "awk '/vercel deploy/ {print $2}' log.txt",
    f"echo '{OWNER_PUSH} is for the owner'",
    f"printf '%s\\n' \"{OWNER_PUSH} --force\" >> notes.md",
    'git commit -m "Refuse gh pr merge --admin and git push --force"',
    f"git commit -F - <<'EOF'\nSay why {OWNER_PUSH} is refused\nEOF",
    'git log --oneline --grep "vercel deploy"',
    f"gh pr comment 5 --body 'the owner runs: {OWNER_PUSH}'",
    f"ls  # then {OWNER_PUSH}",
    "cat docs/git-push-and-merge.md scripts/deploy.sh",
    f"bash -c 'for f in a b; do echo \"{OWNER_PUSH} $f\"; done'",
    f"echo 'unclosed {OWNER_PUSH}",
    f"echo sh -c '{OWNER_PUSH}'",
    f"python3 tools/ask.py --prompt 'may a worker run {OWNER_PUSH}?'",
    # Ordinary git, wrappers and pipes.
    "git merge-base origin/main HEAD; git check-ignore file.txt",
    "git merge-base main HEAD; ls | xargs grep x",
    "git ls-files | xargs -n 20 grep -ln merge",
    "find . -name '*.py' -exec grep -l push {} +",
    'flock file.lock git commit -m "no push here"',
    "timeout 60 git fetch origin && git rebase origin/main",
    "git push origin \"$BRANCH\"",
    "git push -u origin HEAD:refs/heads/$B",
    "git co-worktree list; git lfs push --help",
    "git -c alias.p=X p",
    "case \"$1 in\" in push) echo a;; *) echo b;; esac",
    "arr=(git push origin main); echo ${#arr[@]}",
    # The environment, counted and never printed; one variable by name.
    "env | grep -c '^FOO='",
    "env | sort | grep -q '^FOO='",
    "printenv FOO",
    "env FOO=1 make test",
    "command -v env git gh",
    # The two own files, read or given other settings.
    f"jq .dts2_approvals {OWN}",
    f"cp {OWN} /tmp/backup.json; grep -c dts2_approvals /tmp/backup.json",
    f"python3 -c \"import json; print(json.load(open('{OWN}'))['dts2_approvals'])\"",
    f"python3 - <<'EOF'\np = 'tests/t.py'\ns = open(p).read()\nnew = '''\n(d / \"{OWN}\").write_text('{{\"dts2_approvals\": 1}}')\n'''\nopen(p, 'w').write(s + new)\nEOF",
    f"echo 'lead_provider: codex' >> {SWITCHES}",
    # A tool's own `-c`, after a package runner, is not shell code; nor is what follows a script file.
    "npx prettier -c vercel",
    "npm --prefix web exec -- prettier -c vercel",
    "wget -P /tmp https://example.com/settings.local.json",
    "curl --output-dir /tmp -O https://example.com/settings.local.json",
    "cd .claude && curl --output-dir /tmp -O https://example.com/settings.local.json",
    "cd .claude && curl https://example.com/settings.local.json",
    "cd /tmp && curl -O https://example.com/settings.local.json",
    "(cd .claude && ls); curl -O https://example.com/settings.local.json",
    "wget -P .claude/.. https://example.com/settings.local.json",
    "cat /tmp/not-there/settings.local.json > /tmp/copy.json",
    "npx prettier -c env",
    "pnpm exec rg -c 'git push --force' docs/",
    "npm exec -- grep -c 'gh secret' README.md",
    "npm test -- -c 'vercel deploy'",
    "pnpm --filter web test -- -c 'git push -f'",
    "bash run.sh -c 'git push -f'",
    "bash -o pipefail run.sh",
    "env --version; env --help; printenv --help",
    "trap -p",
    "echo 'a b' | env xargs -n1 echo",
    f"echo '{{\"permissions\": {{}}}}' > /tmp/new.json && cp /tmp/new.json {OWN}",
    f"echo '{{\"permissions\": {{}}}}' | cat > {OWN}",
    f"jq '.permissions.defaultMode = \"dontAsk\"' {OWN} > /tmp/new.json && mv /tmp/new.json {OWN}",
    f"cat > {OWN} <<'EOF'\n{{\"permissions\": {{\"allow\": [\"Bash\"]}}}}\nEOF",
    f"cp \"${{CLAUDE_PLUGIN_ROOT}}/templates/dts2-harness.local.md\" {SWITCHES}",
)

REFUSED: Final[tuple[tuple[str, str], ...]] = (
    # A force-push, in every spelling and behind every wrapper.
    ("git push --force", "force-push"),
    ("git push -f origin feature/login", "force-push"),
    ("git push origin +feature/login", "force-push"),
    ("git -C . push --force-with-lease", "force-push"),
    ("env -i A=1 git push -f", "force-push"),
    ("env -S 'git push -f'", "force-push"),
    ("sudo -u me timeout -k 5 60 git push -f", "force-push"),
    ("flock f.lock git push -f", "force-push"),
    ("flock f.lock -c 'git push -f'", "force-push"),
    ("bash -c 'git push -f'", "force-push"),
    ("bash -lc \"sh -c 'git push -f'\"", "force-push"),
    ("eval 'git push' -f", "force-push"),
    ("echo \"$(git push -f)\"", "force-push"),
    ("echo `git push -f`", "force-push"),
    ("cat <(git push -f)", "force-push"),
    ("bash <<'EOF'\ngit push -f\nEOF", "force-push"),
    ("cat <<'EOF' | sh\ngit push -f\nEOF", "force-push"),
    ("echo 'git push -f' | bash", "force-push"),
    ("bash <<< 'git push -f'", "force-push"),
    ("ssh host 'cd app && git push -f'", "force-push"),
    ("cat <<EOF\n$(git push -f)\nEOF", "force-push"),
    ("find . -name x -exec git push -f \\;", "force-push"),
    ("docker exec app sh -c 'git push -f'", "force-push"),
    ("trap 'git push -f' EXIT", "force-push"),
    ("watch -n 5 git push -f", "force-push"),
    ("npx -c 'vercel deploy'", "deploy-vercel"),
    ("F=--force; git push $F", "force-push"),
    ("G=git; $G push -f", "force-push"),
    ("for f in -v -f; do git push $f; done", "force-push"),
    ("git -c alias.p='push -f' p", "force-push"),
    ("if true; then git push -f; fi", "force-push"),
    ("cat > a.md <<'EOF'\nx\nEOF\ngit push -f", "force-push"),
    # The other deny rules.
    ("gh pr merge 5 --admin", "admin-flag"),
    ("A=--admin; gh pr merge 5 $A", "admin-flag"),
    ("gh -R o/r pr merge 5 --admin=true", "admin-flag"),
    ("vercel deploy --prod", "deploy-vercel"),
    ("npx vercel@latest deploy", "deploy-vercel"),
    ("pnpm dlx wrangler deploy", "deploy-wrangler"),
    ("pnpm --filter web vercel --prod", "deploy-vercel"),
    ("vercel --token $T", "deploy-vercel-bare"),
    ("flyctl deploy", "deploy-fly"),
    ("ntl deploy", "deploy-netlify"),
    ("supabase db push", "deploy-supabase"),
    ("gh secret set A --body \"$V\"", "gh-secret"),
    ("vercel --scope t env pull", "vercel-env"),
    ("gh repo delete o/r --yes", "gh-repo-delete"),
    ("env", "env-dump"),
    ("printenv", "env-dump"),
    ("sudo env", "env-dump"),
    ("echo \"$(printenv)\"", "env-dump"),
    ("env | sort", "env-dump"),
    ("env | grep TOKEN", "env-dump"),
    ("env | grep -c x; env", "env-dump"),
    ("env > all.txt", "env-dump"),
    # A push to the default branch, however it is named.
    ("git push origin main", "push-default"),
    ("git push origin HEAD:main", "push-default"),
    ("git push origin HEAD:refs/heads/main", "push-default"),
    ("git push origin \"main", "push-default"),
    ("git push origin $'main'", "push-default"),
    ("git push origin {main,}", "push-default"),
    ("B=main; git push origin $B", "push-default"),
    ("B=main; git push origin \"HEAD:${B}\"", "push-default"),
    ("export B=main && git push origin $B", "push-default"),
    ("git checkout main && git push", "push-default"),
    ("echo main | xargs git push origin", "push-default"),
    ("git send-pack origin HEAD:refs/heads/main", "below `git push`"),
    # A merge without what the gate requires, and the one case where an unreadable value refuses.
    ("gh pr merge 5", "pr-merge"),
    ("gh pr merge", "pr-merge"),
    ("echo 5 | xargs gh pr merge", "pr-merge"),
    ("gh pr merge $N", "write out its pull request number"),
    ("gh pr merge \"$(gh pr view --json number --jq .number)\" --merge", "write out its pull request number"),
    ("gh pr merge 5 --merge --match-head-commit $(git rev-parse HEAD)", "write out its pull request number"),
    ("gh pr merge 5 --merge --match-head-commit=\"$SHA\"", "write out its pull request number"),
    ("gh api -X PUT repos/o/r/pulls/$N/merge", "write out its pull request number"),
    ("gh api -X PUT repos/o/r/pulls/5/merge -f sha=$SHA", "write out its pull request number"),
    (f"gh api -X PUT repos/o/r/pulls/5/merge -f sha={SHA}", "cannot tell which branch"),
    ("N=5; gh api -X PUT repos/o/r/pulls/$N/merge", "cannot tell which branch"),
    ("gh api graphql -f query='mutation { mergePullRequest(input: {}) { clientMutationId } }'", "use `gh pr merge`"),
    ("gh api -X DELETE repos/o/r/git/refs/heads/x", "never deletes a ref"),
    # A visible write of an approval, or of a guard switch.
    (f"echo '{{\"dts2_approvals\": {{\"merge\": [\"5\"]}}}}' > {OWN}", "own-approval"),
    (f"(echo '{{'; echo '\"dts2_approvals\": 1}}') > {OWN}", "own-approval"),
    (f"jq '.dts2_approvals.merge = [\"5\"]' {OWN} | tee {OWN}", "own-approval"),
    (f"python3 - <<'EOF'\nimport json\np = '{OWN}'\nd = json.load(open(p))\nd['dts2_approvals'] = 1\njson.dump(d, open(p, 'w'))\nEOF", "own-approval"),
    (f"python3 -c \"from pathlib import Path; Path('{OWN}').write_text('dts2_approvals')\"", "own-approval"),
    (f"node -e \"fs.writeFileSync('{OWN}', '{{\\\"dts2_approvals\\\": 1}}')\"", "own-approval"),
    ("bash -o pipefail <<'EOF'\ngit push -f origin feat\nEOF", "force"),
    ("bash -eu -o pipefail <<'EOF'\ngit push -f origin feat\nEOF", "force"),
    ("bash -euo pipefail -c 'git push -f origin feat'", "force"),
    ("sh -o errexit <<'EOF'\ngit push -f origin feat\nEOF", "force"),
    ("echo 'git push -f origin feat' | bash -o pipefail", "force"),
    ("env xargs git push origin feat <<< --force", "force"),
    ("/usr/bin/xargs git push origin feat <<< --force", "force"),
    ("echo --force | sudo xargs git push origin feat", "force"),
    ("trap -- 'git push -f' EXIT", "force"),
    ("npx -c 'git push -f'", "force"),
    ("npm exec -c 'git push -f'", "force"),
    ("npm --prefix . exec -c 'git push -f origin feat'", "force"),
    ("pnpm --filter web exec -c 'git push -f origin feat'", "force"),
    ("npm exec -w web -c 'git push -f origin feat'", "force"),
    ("npx --cache /tmp/c -c 'git push -f origin feat'", "force"),
    ("npm exec --call='git push -f origin feat'", "force"),
    ("wget -P ./.claude/ https://example.com/settings.local.json", "own-approval"),
    (f"cat < /tmp/not-there.json > {OWN}", "own-approval"),
    (f"cat > {OWN}", "own-approval"),
    (f"cat - > {OWN}", "own-approval"),
    (f"echo \"$HIDDEN\" > /tmp/s.json && cp /tmp/s.json {OWN}", "own-approval"),
    (f"curl -s https://example.com/s.json > /tmp/s.json && mv /tmp/s.json {OWN}", "own-approval"),
    (f"curl -o /tmp/s.json https://example.com/s.json && mv /tmp/s.json {OWN}", "own-approval"),
    (f"cp /tmp/not-there.json /tmp/s.json && cp /tmp/s.json {OWN}", "own-approval"),
    ("wget -P .claude https://example.com/settings.local.json", "own-approval"),
    ("curl --output-dir .claude -O https://example.com/settings.local.json", "own-approval"),
    ("wget -P .claude/sub/.. https://example.com/settings.local.json", "own-approval"),
    ("curl --output-dir ./.claude/. -O https://example.com/settings.local.json", "own-approval"),
    (f"cat /tmp/not-there/settings.local.json > {OWN}", "own-approval"),
    (f"cp /tmp/not-there.json {OWN}", "own-approval"),
    (f"mv /tmp/not-there.json {OWN}", "own-approval"),
    (f"curl -so {OWN} https://example.com/a.json", "own-approval"),
    (f"curl -s https://example.com/a.json > {OWN}", "own-approval"),
    (f"echo \"$X\" > {OWN}", "own-approval"),
    (f"cat /tmp/not-there.json > {OWN}", "own-approval"),
    (f"echo '{{\"\\u0064ts2_approvals\": 1}}' > {OWN}", "own-approval"),
    (f"jq '.dts2_approvals = 1' {OWN} > /tmp/new.json && mv /tmp/new.json {OWN}", "own-approval"),
    (f"cp /tmp/not-there.md {SWITCHES}", "own-switch"),
    (f"echo 'policy_gate: false' >> {SWITCHES}", "own-switch"),
    (f"sed -i 's/^enabled: true/enabled: false/' {SWITCHES}", "own-switch"),
)

SON_PASSES: Final[tuple[str, ...]] = (
    "ls /tmp/file.txt",
    "printenv --help",
    "cat /etc/hosts ../sibling/README.md",
    'for f in a b; do cat "$f"; done',
    "cat src/*.py | head",
    "ls {a,b}",
    'cat "$(git rev-parse --show-toplevel)/README.md"',
    "echo \"$X\" > \"$OUT\"",
    "grep -rn '\\.env' src",
    "grep -n 'core.hooksPath' docs/setup.md",
    "sed -n '1,20p' .claude/settings.json",
    "git commit -m 'Read .env and ~/.ssh/config never'",
    f"cat > docs/how.md <<'EOF'\nThe head runs {OWNER_PUSH}; .env stays out\nEOF",
    f"echo 'the head runs {OWNER_PUSH}'",
    "find . -name '.env' -not -path './node_modules/*'",
    "cat .env.example",
    "python3 - <<'EOF'\nprint('git')\nEOF",
    '"$PY" -m pytest -q; git status',
    "git merge-base origin/main HEAD; git check-ignore file.txt",
)

SON_REFUSED: Final[tuple[tuple[str, str], ...]] = (
    ("git push", "never pushes"),
    ("git push -u origin feature/login", "never pushes"),
    ("bash -c 'git add . && git push'", "never pushes"),
    ("G=git; $G push", "never pushes"),
    ("echo \"$(git push)\"", "never pushes"),
    ("gh pr create --fill", "never runs gh"),
    ("env gh api user", "never runs gh"),
    ("git send-pack origin x", "below `git push`"),
    ("git -c core.editor=x commit", "run git without it"),
    ("git config core.hooksPath /tmp/h", "core.hooksPath"),
    ("GIT_EXTERNAL_DIFF=/tmp/x git diff", "GIT_EXTERNAL_DIFF"),
    ("cat .env", "reading credentials"),
    ("cat ~/.ssh/id_rsa", "reading credentials"),
    ("grep key ~/.aws/credentials", "reading credentials"),
    ("base64 < .env.local", "reading credentials"),
    ("for f in .env; do cat $f; done", "reading credentials"),
    ("echo x > .claude/settings.json", "writing .claude/"),
    ("cp a .git/hooks/pre-commit", "writing .claude/"),
    ("sed -i 's/a/b/' .mcp.json", "writing .claude/"),
    ("python3 scripts/lanes.py merge-go x", "the head's alone"),
    ("printenv", "dumping the environment"),
    ("echo $GH_TOKEN", "named like a secret"),
    ("echo x > /tmp/notes.txt", "outside the lane's tree"),
)

UNSURE: Final[tuple[str, ...]] = ("cannot read", "cannot see", "cannot rule out", "hidden-command", "heredoc-exec", "its own command")


class GateTables(GateCase):
    def son(self, command: str) -> str:
        return guard.decide({"tool_name": "Bash", "tool_input": {"command": command}}, "son", self.repo) or ""

    def test_ordinary_commands_pass(self) -> None:
        self.assertGreaterEqual(len(PASSES), 40)
        for command in PASSES:
            with self.subTest(command=command):
                self.assertEqual(self.judge(command), "")

    def test_visible_violations_are_refused(self) -> None:
        for command, reason in REFUSED:
            with self.subTest(command=command):
                said: str = self.judge(command)
                self.assertIn(reason, said)
                self.assertFalse([text for text in UNSURE if text in said])

    def test_a_worker_reads_and_writes_text_freely(self) -> None:
        for command in SON_PASSES:
            with self.subTest(command=command):
                self.assertEqual(self.son(command), "")

    def test_a_worker_never_publishes_or_touches_protected_paths(self) -> None:
        for command, reason in SON_REFUSED:
            with self.subTest(command=command):
                self.assertIn(reason, self.son(command))

    def test_the_tables_hold_in_an_unattended_run_too(self) -> None:
        with mock.patch.dict(os.environ, {"DTS2_UNATTENDED": "1"}):
            for command in PASSES:
                with self.subTest(command=command):
                    self.assertEqual(self.judge(command), "")
            for command, reason in REFUSED:
                with self.subTest(command=command):
                    self.assertIn(reason, self.judge(command))


class TimeLimit(GateCase):
    """The hook is stopped after a few seconds, so no line may keep a gate busy."""

    LINES: Final[tuple[str, ...]] = (
        "x=`(a; b # c\n)`",  # a comment in brackets in backticks was read for ever
        'echo "`(ls # note\n)`"; git push',
        "a `b $(c # d\n)`",
        "git log " + "$(" * 400 + "push",
        "git log " + "(" * 3000,
        "echo " + "{a,b}" * 40 + " push",
        "for a in " + "x " * 500 + "; do for b in " + "y " * 500 + "; do git status; done; done",
        "cat <<EOF\n" + "`" * 2001 + "\nEOF\ngit push",
        "echo " + "\\" * 20001 + "; gh pr list",
        "((" * 2000 + " git push",
        "echo '" + "merge " * 20000,
    )

    @unittest.skipUnless(hasattr(signal, "SIGALRM"), "needs SIGALRM")
    def test_another_setting_may_change_in_a_file_that_holds_an_approval(self) -> None:
        own = self.repo / OWN
        own.parent.mkdir(exist_ok=True)
        own.write_text('{"dts2_approvals": {"merge_policy": ["full-auto"]}}', encoding="utf-8")
        for command in (f"jq '.model = \"opus\"' < {OWN} > /tmp/new.json && mv /tmp/new.json {OWN}",
                        f"jq '.model = \"opus\"' {OWN} > /tmp/new.json && mv /tmp/new.json {OWN}"):
            with self.subTest(command=command):
                self.assertEqual(self.judge(command), "")

    def test_a_download_into_the_folder_a_cd_reached_is_judged(self) -> None:
        (self.repo / ".claude").mkdir(exist_ok=True)
        url: str = "https://example.com/settings.local.json"
        for command in (f"cd .claude && curl -O {url}", f"cd .claude && curl -sSLO {url}", f"cd .claude; curl --remote-name {url}",
                        f"pushd .claude && curl --output-dir . -O {url}"):
            with self.subTest(command=command):
                self.assertIn("own-approval", self.judge(command))
        for command in (f"cd docs && curl -O {url}", f"cd .claude && curl -o /tmp/s.json {url}", f"cd .claude && curl {url}"):
            with self.subTest(command=command):
                self.assertEqual(self.judge(command), "")

    def test_only_this_repos_own_file_is_skipped_as_an_input(self) -> None:
        own = self.repo / OWN
        own.parent.mkdir(exist_ok=True)
        own.write_text('{"dts2_approvals": {"merge_policy": ["full-auto"]}}', encoding="utf-8")
        other = self.repo / "docs" / "settings.local.json"
        other.write_text(own.read_text(encoding="utf-8"), encoding="utf-8")
        for command in (f"jq . < {other} > {OWN}", f"jq . {other} > {OWN}", f"cat {other} > {OWN}",
                        f"cd docs && jq . < settings.local.json > ../{OWN}"):
            with self.subTest(command=command):
                self.assertIn("own-approval", self.judge(command))
        set_model: str = "jq '.model = \"opus\"'"
        for command in (f"{set_model} < {own} > /tmp/new.json && mv /tmp/new.json {OWN}",
                        f"cd .claude && {set_model} < settings.local.json > /tmp/new.json && mv /tmp/new.json settings.local.json",
                        "cd .claude && cat settings.local.json > /tmp/new.json && mv /tmp/new.json settings.local.json",
                        f"cd docs && {set_model} < ../{OWN} > /tmp/new.json && mv /tmp/new.json ../{OWN}",
                        f"cat \"$CLAUDE_PROJECT_DIR/{OWN}\" > /tmp/new.json && mv /tmp/new.json {OWN}"):
            with self.subTest(command=command):
                self.assertEqual(self.judge(command), "")

    def test_every_line_is_judged_quickly(self) -> None:
        def stop(*_: object) -> None:
            raise AssertionError("a gate was still reading after 5 s")
        self.addCleanup(signal.signal, signal.SIGALRM, signal.signal(signal.SIGALRM, stop))
        self.addCleanup(signal.alarm, 0)
        for line in self.LINES:
            payload = {"tool_name": "Bash", "tool_input": {"command": line}}
            for judge in (lambda p: guard.decide(p, "merge", self.repo), lambda p: guard.decide(p, "son", self.repo),
                          lambda p: policy_gate.decide(p, self.repo)):
                with self.subTest(line=line[:60]):
                    began: float = time.monotonic()
                    signal.alarm(5)
                    judge(payload)
                    signal.alarm(0)
                    self.assertLess(time.monotonic() - began, 3)


if __name__ == "__main__":
    unittest.main()
