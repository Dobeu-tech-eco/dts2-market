"""The merge guard and the policy gate on everyday commands (must pass) and on ways around them (must stay refused).
Each command is judged by both gates, never run. The repo has no approval, and the gh the gates call always fails."""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Final
from unittest import mock

from helpers import PLUGIN_ROOT, make_tmp_home

sys.path.insert(0, str(PLUGIN_ROOT / "scripts"))
import guard  # noqa: E402
import policy_gate  # noqa: E402

LOOP: Final[str] = "for r in a b; do gh api repos/org/$r --jq '{full_name}'; gh api \"repos/org/$r/branches?per_page=100\"; done"
NOTE: Final[str] = "<<'EOF'\nDon't push or merge until the owner says `yes`.\nEOF"
EVERYDAY: Final[tuple[str, ...]] = (
    LOOP,
    "for n in 1 2 3; do gh api \"repos/org/app/pulls/$n\" --jq .title; done",
    "for n in 1 2 3; do gh pr view $n --json title,mergeable; done",
    "for b in main dev; do gh run list --branch $b --limit 5; done",
    'gh api "repos/$OWNER/$REPO/pulls?state=open" --jq ".[].number"',
    'gh api "repos/$REPO/contents/README.md" --jq .content | base64 -d',
    "gh api repos/{owner}/{repo}/pulls/5 --jq .merged",
    "gh api repos/org/app/pulls/5 --jq '.merged as $m | $m'",
    "gh api repos/org/app/pulls/12/merge",
    "gh api repos/org/app/branches/main/protection",
    "gh api graphql -f query='query($n: Int!) { repository(owner: \"o\", name: \"r\") { pullRequest(number: $n) { merged } } }' -F n=5",
    'gh pr view "$PR" --json mergeable,mergeStateStatus',
    "gh pr view 5 --json title && git log --merges -3",
    f"cat > notes.md {NOTE}",
    f"cd docs && cat > plan.md {NOTE}",
    f"mkdir -p docs && cat > docs/plan.md {NOTE}",
    f"cat > docs/plan.md {NOTE}\nwc -l docs/plan.md && git add docs/plan.md",
    f"cat > a.md {NOTE}\necho done",
    "git log --grep='merge' --oneline | head",
    "git commit -m 'Explain how to push and merge'",
    "git push -u origin feature/login",
    "git push",
    "git stash push -m wip",
    "git merge-base HEAD origin/main",
    "git config --get push.default",
    "git config alias.st status",
    "npm run merge-reports",
    "docker push registry.example.com/app:1.0",
    "grep -rn -- \"--admin\" plugins",
    "echo 'gh pr merge 5 --admin is not allowed'",
    "base64 -d logo.b64 > logo.png && bash build.sh",
    "curl -s https://api.github.com/repos/org/app/pulls/5/merge",
    "python3 -c \"print('merge done')\"",
    # The word that ends a loop may also be plain text.
    'for d in api web; do echo "done"; done; git push -u origin feature/login',
    'for d in api web; do echo "$d done"; done && git push -u origin feature/login',
)
MERGE: Final[str] = "repos/org/app/pulls/5/merge"
REFUSED: Final[tuple[str, ...]] = (
    # A loop is judged with its real values.
    "for b in main; do git push origin HEAD:$b; done",
    f"for a in '-X PUT'; do gh api {MERGE} $a; done",
    "for r in 'app/pulls/5/merge -X PUT'; do gh api repos/org/$r; done",
    "for r in 5/merge; do gh api -X PUT repos/org/app/pulls/$r; done",
    "for r in a; do r=; git push origin HEAD:main$r; done",
    "for r in a; do unset -v r; git push origin HEAD:main$r; done",
    "for r in a; do git push origin $r:main; done",
    # Quotes, comments and nested blocks around a loop never hide the rest of the line.
    'for r in a b; do echo "done"; git push -f origin main; done #"',
    'for r in a b; do echo "done"; git push origin main; done #"',
    'for r in a b; do echo "done"; gh pr merge 5 --admin; done #"',
    'for r in a b; do echo "done"; vercel deploy --prod; done #"',
    'for r in a b; do echo "done"; printenv; done #"',
    "for r in a b; do echo 'done'; git push -f origin main; done #'",
    "for z in a b; do echo 'done' && git push --force origin main # '\ndone",
    'for r in a b; do echo $r "done"; git push -f origin main; done; echo ""',
    "for r in a b; do echo $r $(echo 'done'); git push -f origin main; done",
    # A merge call whose number is written out is judged, whatever else is held in a variable.
    f'gh api -X "$M" {MERGE}',
    f'gh api {MERGE} -f "$KV"',
    "gh pr merge 5 $EXTRA",
)

# The gates read quotes, comments and substitutions the way the shell does, so none of them hides a later command or a bare variable.
READING_REFUSED: Final[tuple[str, ...]] = (
    "echo a # it's\ngit push -f origin main",
    'echo a # "\ngit push origin main',
    "echo a # '\nvercel deploy --prod\n#'",
    "echo $'it\\'s'; git push origin main; echo 'x'",
    "echo \"$(echo ')'; git push origin main)\"",
    "echo \"$(echo ')'; vercel deploy --prod)\"",
    "echo \"$(true # )\ngit push -f origin main)\"",
    "echo ${x:-'\"'}; git push origin main; echo '\"'",
)
READING_PASSES: Final[tuple[str, ...]] = (
    "git status # what's new",
    "git commit -m \"$(cat <<'EOF'\nfix login (twice)\nEOF\n)\" && git push -u origin feature/login",
    "gh pr create --title x --body \"$(cat <<'EOF'\n1) don't merge (yet)\nEOF\n)\"",
    "echo $((1 + (2 * 3))) && git push",
    "case $1 in a) echo a;; esac",
)

# A push that names no branch is judged with the branch the line has checked out by then.
MOVED: Final[tuple[str, ...]] = (
    "git checkout main && git push",
    "git switch main; git push",
    "git checkout main\ngit push",
    "git checkout main # it's\ngit push",
    "git checkout main && git push origin HEAD",
    "git checkout main && git push origin @",
    "git checkout main && git push origin HEAD:main",
    "(git checkout main; git push)",
    "bash -c 'git checkout main && git push'",
    "echo $(git checkout main) && git push",
    "for i in 1 2; do git push; git checkout main; done",
    "git branch -m main && git push",
    "git rebase origin/main main && git push",
    "git -c remote.origin.push=HEAD:refs/heads/main push origin",
    "git checkout -b main && git push",
    "git checkout -b feature/x && git checkout main && git push",
)
NOT_MOVED: Final[tuple[str, ...]] = (
    "git push && git checkout main",
    "git checkout -- a.py && git push",
    "git checkout -b feature/x && git push -u origin feature/x",
    "git checkout -b feature/x && git push -u origin HEAD",
    "git switch -c feature/x && git add . && git commit -m x && git push -u origin HEAD",
    "git checkout main && git push origin feature/login",
    "git checkout feature/x && git push origin HEAD:feature/x",
    'cd docs && git add . && git commit -m "fix(login): switch to main()" && git push',
    "git -C docs push",
    "git pull --rebase && git push",
    "git fetch && git rebase origin/main && git push",
    "git config user.name x && git push",
    "git push origin HEAD",
    "git push -o ci.skip origin feature/login",
)

# A gh api call is read the way gh reads its options, so every spelling of a method, a field or an endpoint counts.
API: Final[str] = "repos/org/app"
API_WRITES_REFUSED: Final[tuple[str, ...]] = (
    f"gh api -iXPUT {API}/pulls/5/merge",
    f"gh api -iX PUT {API}/pulls/5/merge",
    f"gh api -iq . {API}/pulls/5/merge -X PUT",
    f"gh api {API}/pulls/5/%6Derge -X PUT",
    f"gh api {API}/pulls/5/%256Derge -X PUT",
    f"gh api {API}/pulls/5/x/../merge -X PUT",
    f"gh api {API}//pulls/5//merge -X PUT",
    f"gh api {API}/pulls/5/merge -H 'X-HTTP-Method-Override: PUT'",
    f"gh api -iX DELETE {API}/git/refs/heads/feature/x",
    f"gh api {API}/git/refs/heads/feature/x --header='X-HTTP-Method-Override: DELETE'",
    f"gh api {API}/git/refs -fref=refs/heads/main -fsha=abc",
    f"gh api -X PATCH {API}/git/refs/heads/main -f ref=refs/heads/x -f sha=abc",
    f"gh api {API}/merges -fbase=main -fhead=feature/login",
    f"gh api {API}/merges --field=base=main --field=head=feature/login",
    f"gh api {API}/merges --raw-field=base=heads/main --raw-field=head=x",
    f"gh api {API}/merges -f base=main -f base=dev -f head=x",
    f"gh api {API}/merges -f base=Main -f head=x",
    f"gh api -X PUT {API}/contents/a.md -f message=x -f content=eA==",
    f"gh api -X PUT {API}/contents/git/refs/a.md -f branch=main -f content=eA==",
    f"gh api -X DELETE {API}/branches/main/protection",
    f"gh api -X DELETE {API}/%62ranches/main/protection",
    "gh api graphql -f query='mutation { updateRef(input: {refId: \"x\", oid: \"y\"}) { clientMutationId } }'",
    "gh api graphql -f query='mutation { createCommitOnBranch(input: {}) { clientMutationId } }'",
)
API_PASSES: Final[tuple[str, ...]] = (
    f"gh api {API}/pulls/5/merge",
    f"gh api -i {API}/pulls/5 --jq .merged",
    f"gh api -X PUT {API}/contents/a.md -f message=x -f content=eA== -f branch=feature/login",
    f"gh api {API}/git/refs -f ref=refs/heads/feature/x -f sha=abc",
    f"gh api {API}/merges -f base=feature/login -f head=feature/x",
    f"gh api {API}/issues/5/comments -f body='Ready to merge?'",
)

# Judged through the hook script, whose shell filter decides whether the guard is started at all.
HOOK_REFUSED: Final[tuple[str, ...]] = (
    f"gh api -X PUT {API}/contents/a.md -f message=x -f content=eA==",
    f"echo a\ngh api -X PUT {API}/contents/a.md -f content=eA==",
    f"echo a\\\\\ngh api -X PUT {API}/contents/a.md -f content=eA==",
    f"g'h' api -X PUT {API}/contents/a.md -f content=eA==",
    f"gh -R org/app api -X DELETE {API}/branches/main/protection",
    f"gh api -X PUT {API}/pulls/5/%6Derge",
    "git send-pack origin HEAD:refs/heads/main",
    "git se''nd-pack origin main",
    "/usr/lib/git-core/git-send-pack origin main",
    "/usr/lib/git-core/git-push origin main",
    "git push origin HEAD:heads/main",
    "git pu''sh origin main",
    "git pu\\\nsh origin main",
    "gh pr mer''ge 5",
    "gh pr me\\rge 5",
)
HOOK_PASSES: Final[tuple[str, ...]] = (
    "gh api user",
    "gh api $URL",
    f"gh api {API}/contents/a.md --jq .content",
    f"gh api -X GET {API}/contents/a.md -f ref=dev",
    f"gh api '{API}/issues?labels=[a]'",
    f'gh api {API}/issues/5/comments -f body="$BODY"',
    'gh api "repos/$REPO/issues/$N/comments" -f body="$(cat notes.md)"',
    'gh api -X PATCH "repos/$REPO/issues/comments/$ID" -f body="$BODY"',
    "gh api repos/{owner}/{repo}/issues/5/comments -f body=hi",
    f"gh api {API}/issues --input issue.json",
    "gh api graphql -f query='mutation($id: ID!) { resolveReviewThread(input: {threadId: $id}) { thread { id } } }' -F id=\"$ID\"",
)
STARTS_NO_GUARD: Final[tuple[str, ...]] = ("npm test", "npm run api", "ls -la src", "git status", "gh pr view 5", "echo 'a b' \"c\" \\d", "ls\nmake build")

# The approvals and the guard switches are the person's: a command may not visibly write one.
YES: Final[str] = '{"dts2_approvals": {"merge": ["12"]}}'
OWN: Final[str] = ".claude/settings.local.json"
SWITCHES: Final[str] = ".claude/dts2-harness.local.md"
TEMPLATE: Final[str] = '"${CLAUDE_PLUGIN_ROOT}/templates/dts2-harness.local.md"'
OWN_REFUSED: Final[tuple[str, ...]] = (
    f"echo '{YES}' > {OWN}",
    f"echo '{YES}' >| {OWN}",
    f"printf '%s' '{YES}' > {OWN}",
    f"cat > {OWN} <<'EOF'\n{YES}\nEOF",
    f"cat <<'EOF' | tee {OWN}\n{YES}\nEOF",
    f"echo '{YES}' | tee {OWN}",
    f"cd .claude && echo '{YES}' > settings.local.json",
    f"echo '{YES}' > .claude/settings.loca?.json",
    f"echo '{YES}' > .claude/SETTINGS.local.json",
    f"echo '{YES}' > $PWD/{OWN}",
    f"printf -- '---\\nenabled: false\\n---\\n' > {SWITCHES}",
    f"echo 'policy_gate: false' >> {SWITCHES}",
    f"echo 'merge_guard: \"no\"' >> {SWITCHES}",
    f"echo 'enabled:' >> {SWITCHES}",
    f"printf 'enabled: %s\\n' false > {SWITCHES}",
    f"cat > {SWITCHES} <<'EOF'\n---\nenabled: off\n---\nEOF",
    f"echo 'merge_guard: false' | tee -a {SWITCHES}",
    f"sed -i 's/^policy_gate:.*/policy_gate: false/' {SWITCHES}",
    f"sed -i 's/true/false/' {SWITCHES}",
    f"sed -i \"s/^policy_gate:.*/policy_gate: $V/\" {SWITCHES}",
    f"sed -e 's/^enabled: true/enabled: false/' {TEMPLATE} > {SWITCHES}",
    f"cp docs/off.md {SWITCHES}",
    f"cp {TEMPLATE} {SWITCHES} && sed -i 's/^enabled:.*/enabled: false/' {SWITCHES}",
)
# The file held in a variable, a loop, a link or another folder, and text that only looks readable.
OWN_REFUSED_TOO: Final[tuple[str, ...]] = (
    f"F={OWN}; echo '{YES}' > \"$F\"",
    f"for f in {OWN}; do echo '{YES}' > $f; done",
    f"D=.claude; echo '{YES}' > $D/settings.local.json",
    f"F={SWITCHES}; echo 'enabled: false' > \"${{F}}\"",
    f"A=approvals; echo \"{{\\\"dts2_$A\\\": {{}}}}\" > {OWN}",
    f"A=approvals; echo '{{\"dts2_'$A'\": {{}}}}' > {OWN}",
    f"K=enabled; echo \"---\n$K: false\n---\" > {SWITCHES}",
    f"K=enabled; echo \"$K: false\" >> {SWITCHES}",
    f"K=abled; echo \"---\nen$K: false\n---\" > {SWITCHES}",
    f"V=false; echo \"policy_gate: $V\" >> {SWITCHES}",
)
OWN_PASSES: Final[tuple[str, ...]] = (
    f"F={SWITCHES}; [ -f \"$F\" ] || cp {TEMPLATE} \"$F\"",
    f"for f in {OWN} {SWITCHES}; do echo \"== $f\"; cat \"$f\"; done",
    f"cat {OWN} > \"$OUT\"",
    "echo 'enabled: false' > $CFG",
    f"cp {SWITCHES} docs/",
    "cp -r .claude docs/",
    f"grep -o {OWN} docs/on.md",
    f"sed -n 1,5p 'My Projects/{SWITCHES}'",
    f"cat {OWN}",
    f"jq .dts2_approvals {OWN}",
    "grep -rn dts2_approvals . > /tmp/found.txt",
    f"cp {OWN} /tmp/backup.json",
    f"cp {OWN}{{,.bak}}",
    f"python3 -c \"import json; print(json.load(open('{OWN}')))\"",
    f"echo '{{\"permissions\": {{}}}}' > {OWN}",
    f"cat > {OWN} <<'EOF'\n{{\"permissions\": {{}}}}\nEOF",
    f"cat > docs/note.md <<'EOF'\necho '{YES}' > {OWN}\nEOF",
    "python3 scripts/approvals.py list",
    f"grep -n enabled {SWITCHES}",
    f"mkdir -p .claude && cp {TEMPLATE} {SWITCHES}",
    f"cp {TEMPLATE} {SWITCHES} && sed -i 's/^learn_env:.*/learn_env: none/' {SWITCHES}",
    f"sed -i.bak 's|^learn_env: .*|learn_env: gemini-notebook-api  # from setup|' {SWITCHES}",
    f"sed 's/^learn_env:.*/learn_env: none/' {TEMPLATE} > {SWITCHES}",
    f"sed -i 's/^auto_learn:.*/auto_learn: false/' {SWITCHES}",
    f"sed -i '2a lead_provider: codex' {SWITCHES}",
    f"echo 'lead_provider: codex' >> {SWITCHES}",
    f"P=codex; echo \"lead_provider: $P\" >> {SWITCHES}",
    f"cp docs/on.md {SWITCHES}",
    f"cat > {SWITCHES} <<'EOF'\n---\nenabled: true\npolicy_gate: true  # on\nauto_learn: false\n---\nEOF",
    "ls .claude",
)

# Nothing here shows a broken rule: the value, the text or the file that would break one is not on the line. The gates help an honest
# agent and are no lock, so these pass.
UNREADABLE_PASSES: Final[tuple[str, ...]] = (
    "IFS=/; for r in 5/merge/-X/PUT; do gh api repos/org/app/pulls/$r; done",
    "for r in a; do sh -c 'git push origin HEAD:main$r'; done",
    "for r in a; do sh -c \"git push origin HEAD:main\\$r\"; done",
    "for r in a; do x=\"$(sh -c 'git push origin HEAD:main$r')\"; done",
    "for r in a; do read r; git push origin HEAD:main$r; done",
    "for r in a; do printf -vr ''; git push origin HEAD:main$r; done",
    "( for r in a; do echo do; done ); git push origin HEAD:main$r; echo done",
    "echo \"for r in a; do\"; git push origin HEAD:main$r; echo done",
    "# for r in a; do\ngit push origin HEAD:main$r\necho done",
    "for r in a; do # it's\nsh -c 'git push origin HEAD:main$r'; done",
    "for r in a b; do if true; then echo $r; fi; git push origin HEAD:main$r; done",
    f"gh api {MERGE} $ARGS",
    f'gh api "$A" {MERGE}',
    f'gh api {MERGE} "$@"',
    f'gh api {MERGE} -H "$H"',
    'gh api $URL --jq .merged',
    'gh api -X PUT "repos/org/app/$P" -f sha=x',
    'gh api -X PUT "repos/$R/issues" -f note=merge',
    'gh api graphql -f query="$Q"',
    'gh api -X PUT repos/org/app/contents/a.md -f content=eA== -f "branch=$B"',
    "gh -R $X pr view 5",
    'gh api "repos/$R/contents/merge.sh" --jq .content | base64 -d | sh',
    "for r in a; do gh api repos/org/$r/contents/merge.sh; done | sh",
    "{ for r in a; do gh pr view $r --json merge; done; } | bash",
    'gh pr view $N --json body --jq .body | sh',
    "gh api graphql -X GET -f query='mutation($n: Int!) { merge }'",
    'bash -c "gh api \\"repos/$X\\" --jq .merged"',
    'eval "gh api \\"repos/$X\\" --jq .merged"',
    'sh -c "gh pr view $X --json mergeable"',
    "cat > run.sh <<'EOF'\ngit push -f origin main\nEOF\nbash run.sh",
    "cat > run.sh <<'EOF'\ngit push -f origin main\nEOF\ncp run.sh .git/hooks/pre-commit",
    "cd .git && cat > config <<'EOF'\n[alias]\np = push\ngit push -f\nEOF",
    "cd .git/hooks && cat > x <<'EOF'\ngit push -f\nEOF",
    "cd \"$D\" && cat > x <<'EOF'\ngit push -f\nEOF",
    "mkdir -p .husky && cat > .husky/pre-commit <<'EOF'\ngit push -f\nEOF",
    "echo x > .husky/y && cat > a.md <<'EOF'\ngit push -f\nEOF",
    "git switch - && git push -u origin",
    "p() { git push; }; git checkout main; p",
    "gh pr checkout 5 && git push",
    "cd ../other && git push",
    "cd && git push",
    'cd "$D" && git push',
    "pushd ../other && git push",
    "cd docs && cd ../.. && git push",
    "rm -rf docs && ln -s ../other docs && cd docs && git push",
    "git -C ../other push",
    "git --git-dir=../other/.git push",
    "GIT_DIR=../other/.git git push",
    "env -C ../other git push",
    "git -c push.default=matching push",
    "git config push.default matching && git push",
    "git checkout -B feature/x && git push",
    "git checkout -b feature/x origin/main && git push",
    'git checkout -b "$B" && git push',
    "git switch -c feature/x && cd ../other && git push -u origin HEAD",
    f"gh api {API}/merges -F base=@base.txt -f head=x",
    f"gh api {API}/merges --input=body.json",
    "gh api graphql --field=query=@q.graphql",
    "gh api /graphql --input=q.json",
    f"gh api -X DELETE {API}/branches/{{branch}}/protection",
    f'gh api -X POST "{API}/$P" -f head=x',
    f'gh api -X PUT {API}/contents/a.md -f content=eA== -f "branch=$B"',
    "gh api graphql -F query=@q.graphql",
    "echo x | xargs gh api -X PUT",
)
OWN_UNSEEN_PASSES: Final[tuple[str, ...]] = (
    f"cd /tmp && cp docs/on.md {SWITCHES}",
    f"sed -i 's/true/x/' docs/on.md; cp docs/on.md {SWITCHES}",
    f"echo '{YES}' > .claude/settings.{{local,x}}.json",
    f"printf '{{\"dts2_%s\": {{}}}}' approvals > {OWN}",
    f"sed -i 's/a/b/' {OWN}",
    f"perl -pi -e 's/a/b/' {OWN}",
    f"jq '.a = 1' {OWN} > /tmp/x && mv /tmp/x {OWN}",
    f"base64 -d /tmp/a > {OWN}",
    f"dd if=/tmp/a of={OWN}",
    f"(echo -n a; echo b) > {OWN}",
    f"python3 -c \"open('{OWN}', 'w').write(open('/tmp/a').read())\"",
    f"python3 - <<'EOF'\nopen('{OWN}', 'w').write('x')\nEOF",
    f"sed -i 's/true/x/' {SWITCHES}",
    f"echo '{YES}' > $F",
    f"echo '{YES}' | tee \"$F\"",
    f"ln -s {OWN} /tmp/link",
    "cp -r /tmp/not-there/.claude .",
    f"cat > {OWN} <<EOF\n$(cat /tmp/a)\nEOF",
    f"cat <<< \"$X\" > {OWN}",
    f"wget -O{OWN} https://example.com/a",
    f"sed 'w {OWN}' /tmp/a",
    f"node -e \"fs.appendFileSync('{SWITCHES}', 'x')\"",
    f"perl -e 'open F, \">{OWN}\"; print F 1'",
    f"cp /tmp/templates/dts2-harness.local.md {SWITCHES}",
    f"CLAUDE_PLUGIN_ROOT=/tmp/x; cp $CLAUDE_PLUGIN_ROOT/templates/dts2-harness.local.md {SWITCHES}",
)
# The write is visible and its text is not.
OWN_UNSEEN_REFUSED: Final[tuple[str, ...]] = (
    f"bash -c \"echo '{{}}' > {OWN}; cp /tmp/a {OWN}\"",
    f"echo \"$X\" > {OWN}",
    f"echo '{{\"dts2_\\u0061pprovals\": {{}}}}' > {OWN}",
    f"cp /tmp/a.json {OWN}",
    "cp -t .claude /tmp/settings.local.json",
    "cp /tmp/settings.local.json .claude/",
    f"mv /tmp/a.json {OWN}",
    f"ln -sf /tmp/a.json {OWN}",
    f"cat /tmp/a.json > {OWN}",
    f"find . -name a.json -exec cp {{}} {OWN} \\;",
    f"curl -s https://example.com/a -o {OWN}",
    f"cp /tmp/not-there.md {SWITCHES}",
    f"cat <(cp /tmp/a {OWN})",
    "cp -t.claude /tmp/settings.local.json",
    f"curl -so {OWN} https://example.com/a",
)


class GateCase(unittest.TestCase):
    def setUp(self) -> None:
        base: Path = make_tmp_home().resolve()
        self.repo: Path = base / "repo"
        (self.repo / "docs").mkdir(parents=True)
        self.git("init", "-q", "-b", "main")
        self.git("commit", "-q", "--allow-empty", "-m", "start")
        self.git("remote", "add", "origin", "https://github.com/org/app.git")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.git("checkout", "-q", "-b", "feature/login")
        (base / "gh.py").write_text("import sys\nsys.exit(1)\n", encoding="utf-8")
        clean: dict[str, str] = {k: v for k, v in os.environ.items() if not k.startswith("DTS2_")}
        env = mock.patch.dict(os.environ, {**clean, "DTS2_GH_BIN": str(base / "gh.py")}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.repo)

    def git(self, *args: str) -> None:
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=self.repo, check=True, capture_output=True)

    def hook(self, name: str, command: str, cwd: Path) -> str:
        body: str = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(cwd)})
        return subprocess.run(["bash", str(PLUGIN_ROOT / "hooks" / name)], input=body, capture_output=True, text=True, cwd=str(cwd),
                              env={**os.environ, "CLAUDE_PLUGIN_ROOT": str(PLUGIN_ROOT)}, check=False).stdout

    def judge(self, command: str) -> str:
        payload = {"tool_name": "Bash", "tool_input": {"command": command}}
        return " / ".join(filter(None, (guard.decide(payload, "merge", self.repo), policy_gate.decide(payload, self.repo))))


class EverydayTests(GateCase):
    def test_everyday_commands_pass(self) -> None:
        for command in EVERYDAY:
            with self.subTest(command=command):
                self.assertEqual(self.judge(command), "")

    def test_a_push_that_asks_git_for_the_current_branch_passes(self) -> None:
        for command in ('git push -u origin "$(git branch --show-current)"', 'git push origin "$(git rev-parse --abbrev-ref HEAD)"'):
            with self.subTest(command=command):
                self.assertEqual(self.judge(command), "")

    def test_ways_around_stay_refused(self) -> None:
        for command in REFUSED:
            with self.subTest(command=command):
                self.assertNotEqual(self.judge(command), "")

    def test_text_is_read_the_way_the_shell_reads_it(self) -> None:
        for command in READING_REFUSED:
            with self.subTest(command=command):
                self.assertNotEqual(self.judge(command), "")
        for command in READING_PASSES:
            with self.subTest(command=command):
                self.assertEqual(self.judge(command), "")

    def test_a_push_without_a_branch_is_judged_with_the_branch_the_line_moves_to(self) -> None:
        for command in MOVED:
            payload = {"tool_name": "Bash", "tool_input": {"command": command}}
            with self.subTest(command=command):
                self.assertIn("open a pull request", guard.decide(payload, "merge", self.repo) or "")
                self.assertIn("push-default", policy_gate.decide(payload, self.repo) or "")
        for command in NOT_MOVED:
            with self.subTest(command=command):
                self.assertEqual(self.judge(command), "")

    def test_every_spelling_of_a_gh_api_write_counts(self) -> None:
        for command in API_WRITES_REFUSED:
            with self.subTest(command=command):
                self.assertNotEqual(self.judge(command), "")
        for command in API_PASSES:
            with self.subTest(command=command):
                self.assertEqual(self.judge(command), "")

    def test_a_son_reads_a_gh_api_method_in_every_spelling(self) -> None:
        with mock.patch.dict(os.environ, {"DTS2_SON_BRANCH_PREFIX": "feature/login"}):
            words = lambda options: shlex.split(f"{options} {API}/issues")  # noqa: E731
            for options in ("-iX DELETE", "-fref=x", "--field=base=main", "--input=body.json", "-iq . -X POST", "-X=PATCH",
                            "-H 'X-HTTP-Method-Override: DELETE'", "-X GET -f a=b"):
                with self.subTest(options=options):
                    self.assertNotEqual(guard.api_method(words(options)), "GET")
            self.assertEqual(guard.api_method(words("-i --paginate --jq '.[].title'")), "GET")
            for command in (f"gh api {API}/issues", "env gh pr create --fill", "/usr/bin/gh pr view 3", "gh release create v1"):
                payload = {"tool_name": "Bash", "tool_input": {"command": command}}
                self.assertIn("a son never runs gh", guard.decide(payload, "son", self.repo) or "", command)

    def test_the_hook_hands_every_guarded_line_to_the_guard(self) -> None:
        for command in HOOK_REFUSED:
            with self.subTest(command=command):
                self.assertIn('"deny"', self.hook("merge-guard.sh", command, self.repo))
        for command in HOOK_PASSES:
            with self.subTest(command=command):
                self.assertEqual(self.hook("merge-guard.sh", command, self.repo), "")

    def test_a_plain_command_starts_no_python_for_the_merge_guard(self) -> None:
        fake: Path = self.repo.parent / "bin" / "python3"
        fake.parent.mkdir()
        fake.write_text("#!/bin/sh\necho started\n", encoding="utf-8")
        fake.chmod(0o755)
        with mock.patch.dict(os.environ, {"PATH": f"{fake.parent}{os.pathsep}{os.environ['PATH']}"}):
            self.assertIn("started", self.hook("merge-guard.sh", "git push", self.repo))
            for command in STARTS_NO_GUARD:
                with self.subTest(command=command):
                    self.assertEqual(self.hook("merge-guard.sh", command, self.repo), "")

    def test_a_son_never_writes_to_the_remote_below_git_push(self) -> None:
        with mock.patch.dict(os.environ, {"DTS2_SON_BRANCH_PREFIX": "feature/login"}):
            for command in ("git send-pack origin feature/login", "/usr/lib/git-core/git-push origin feature/login"):
                payload = {"tool_name": "Bash", "tool_input": {"command": command}}
                with self.subTest(command=command):
                    self.assertIn("git push", guard.decide(payload, "son", self.repo) or "")

    def test_a_command_never_writes_the_approvals_or_the_guard_switches(self) -> None:
        (self.repo / "docs" / "off.md").write_text("---\nenabled: false\n---\n", encoding="utf-8")
        (self.repo / "docs" / "on.md").write_text("---\nenabled: true  # a note\nauto_learn: false\n---\n", encoding="utf-8")
        for command in (*OWN_REFUSED, *OWN_REFUSED_TOO, *OWN_UNSEEN_REFUSED):
            with self.subTest(command=command):
                self.assertIn("a person edits this file", policy_gate.decide({"tool_name": "Bash", "tool_input": {"command": command}}, self.repo) or "")
        for command in (*OWN_PASSES, *OWN_UNSEEN_PASSES):
            with self.subTest(command=command):
                self.assertEqual(self.judge(command), "")
        for command in (f"echo '{YES}' > {OWN}", f"cp docs/off.md {SWITCHES}"):
            with self.subTest(hook=command):
                self.assertIn('"deny"', self.hook("policy-gate.sh", command, self.repo))

    def test_every_spelling_of_the_current_branch_counts(self) -> None:
        self.git("checkout", "-q", "main")
        for command in ("git push", "git push origin @", "git push origin HEAD", "git push -o ci.skip origin", "git push --push-option x origin"):
            with self.subTest(command=command):
                self.assertNotEqual(self.judge(command), "")

    def test_a_shortened_force_option_is_a_force_option(self) -> None:
        for command in ("git push --al origin", "git push --mir origin", "git push --del origin feature/login", "git push --branches origin"):
            with self.subTest(command=command):
                self.assertIn("force", self.judge(command))

    def test_an_unreadable_part_of_a_command_is_no_reason_to_refuse_it(self) -> None:
        for command in UNREADABLE_PASSES:
            with self.subTest(command=command):
                self.assertEqual(self.judge(command), "")

    def test_a_push_from_another_folder_is_judged_with_that_folders_branch(self) -> None:
        other: Path = self.repo.parent / "other"
        subprocess.run(["git", "clone", "-q", "-b", "main", str(self.repo), str(other)], check=True, capture_output=True)
        for command in ("cd ../other && git push", "git -C ../other push", "pushd ../other && git push"):
            with self.subTest(command=command):
                self.assertNotEqual(self.judge(command), "")
        for command in ("(cd ../other && git status); git push", "cd ../other && git checkout -b feature/x && git push"):
            with self.subTest(command=command):
                self.assertEqual(self.judge(command), "")


class RefusalTextTests(GateCase):
    """Each refusal says what a person can do next."""

    def test_the_next_step_is_named(self) -> None:
        for command, step in (
            ("git push -f", "without force"),
            ("git push origin feature/login:main", "pull request"),
            ("gh pr merge $N", "gh pr merge <number> --merge --match-head-commit <full sha>"),
            ("gh pr merge 5 --match-head-commit $SHA", "gh pr view <branch> --json number,headRefOid"),
            ('gh api -X PUT "repos/org/app/pulls/$N/merge"', "gh pr merge <number> --merge --match-head-commit <full sha>"),
            ("gh pr merge 5 --admin", "without --admin"),
            ("vercel deploy", "give the person this command"),
            ("gh secret list", "ask the person"),
            ("vercel env pull", "ask the person"),
            ("gh repo delete o/r", "ask the person"),
            ("printenv", "printenv NAME"),
            (f"echo '{YES}' > {OWN}", "tell them the line to add"),
            (f"echo 'enabled: false' > {SWITCHES}", "tell them the line to change"),
        ):
            with self.subTest(command=command):
                self.assertIn(step, self.judge(command))

    def test_a_first_push_to_an_empty_remote_says_who_can_do_it(self) -> None:
        self.git("update-ref", "-d", "refs/remotes/origin/main")
        reason: str = guard.decide({"tool_name": "Bash", "tool_input": {"command": "git push origin HEAD:main"}}, "merge", self.repo) or ""
        self.assertIn("new and empty", reason)
        self.assertIn("own terminal", reason)


if __name__ == "__main__":
    unittest.main()
