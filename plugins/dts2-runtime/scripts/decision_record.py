#!/usr/bin/env python3
"""The SHA-bound decision record: the one artefact a merge-go / merge-go-step grant requires (PR 2 approval gate).

A record binds the run (stamp), the step or lane, the verified head sha, the base sha, the policy hash of the effective
repo config/policy, the ballot kind (`plan` | `build` | `risk`), the verdict, and the panel votes (three seat votes, e.g.
a 3-0 APPROVE). `lanes.py merge-go` and `merge-go-step` read `<runs>/<stamp>/<step>/decision-record.json` and refuse unless
it verifies against the exact (run, step, head, base, policy hash) they are asked to grant.

Subcommands print one JSON object each:
  policy-hash  [--cwd DIR] [--base-sha B]           the deterministic hash of the effective repo config and policy;
                                                    with --base-sha, the config freezes from that commit, not the tree
  create       --run S --step S --head-sha H --base-sha B --ballot-kind plan|build|risk --verdict APPROVE|REJECT
               --votes seat=APPROVE,... [--policy-hash H | --cwd DIR] --out FILE
                                                    write the record and print it (refused when the verdict contradicts the panel)
  verify       FILE --run S --step S --head-sha H --base-sha B [--policy-hash H | --cwd DIR] [--require-unanimous]
                                                    ok only when the record is valid and matches every binding field;
                                                    --require-unanimous also demands a hard-coded 3-0 APPROVE panel
  decision-config [--cwd DIR] [--base-sha B]        the opt-in decision ladder frozen from the base commit (PR 6)
  create-head  --run S --step S --head-sha H --base-sha B --head-provider P --verifier-provider P
               --reviewer-provider P [--policy-hash H | --cwd DIR] --out FILE
                                                    write the head-rung evidence (verifier VERIFIED, reviewer APPROVE)
  verify-head  FILE --run S --step S --head-sha H --base-sha B [--policy-hash H | --cwd DIR]
                                                    ok only when the head evidence matches every binding field

Stdlib only, like state_io.py and miniyaml.py; the record file is JSON written with state_io.atomic_write.
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

sys.path.insert(0, str(Path(__file__).resolve().parent))
import miniyaml  # noqa: E402
import state_io  # noqa: E402
from state_io import atomic_write  # noqa: E402

RECORD_NAME: Final[str] = "decision-record.json"
KIND: Final[str] = "decision-record"
RECORD_VERSION: Final[int] = 1
BALLOT_KINDS: Final[tuple[str, ...]] = ("plan", "build", "risk")
VERDICTS: Final[tuple[str, ...]] = ("APPROVE", "REJECT")
PANEL_SEATS: Final[int] = 3
SHA_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{7,64}$")
HASH_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")
NAME_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
SEAT_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
CONFIG_REL: Final[str] = state_io.CONFIG_REL
PLUGIN_ROOT: Final[Path] = Path(__file__).resolve().parents[1]
POLICY_REL: Final[Path] = PLUGIN_ROOT / "templates" / "policy.json"


@dataclass(frozen=True)
class Invalid:
    reasons: tuple[str, ...]

    def __bool__(self) -> bool:  # `if parsed:` reads as "is it valid"
        return False


@dataclass(frozen=True)
class SeatVote:
    seat: str
    vote: str


@dataclass(frozen=True)
class DecisionRecord:
    run: str
    step: str
    head_sha: str
    base_sha: str
    policy_hash: str
    ballot_kind: str
    verdict: str
    panel_votes: tuple[SeatVote, ...]


def policy_hash(cwd: Path | str) -> str:
    """The deterministic hash of the effective repo config/policy: `.harness/config.yaml` of the repo (empty when absent)
    plus the plugin's policy table that the merge gates honour. Same repo state, same hash, on any machine."""
    root: Path = Path(cwd)
    config_path: Path = root / CONFIG_REL
    config_text: str = config_path.read_text(encoding="utf-8") if config_path.is_file() else ""
    return _hash_config(config_text)


CHECKPOINT_MODES: Final[tuple[str, ...]] = ("vote", "risk-tiered", "head")
DEFAULT_CHECKPOINTS: Final[str] = "vote"
DEFAULT_HIGH_SPEND_RATIO: Final[float] = 0.75
GIT_TIMEOUT_S: Final[int] = 30
HEAD_NAME: Final[str] = "head-decision.json"
HEAD_KIND: Final[str] = "head-decision"
VERIFIER_VERDICT: Final[str] = "VERIFIED"
HIGH_SEGMENTS: Final[frozenset[str]] = frozenset({".github", "migrations", "secrets", "credentials", "auth", "security"})
LOW_SUFFIXES: Final[tuple[str, ...]] = (".md", ".rst", ".txt")


@dataclass(frozen=True)
class DecisionConfig:
    """The parsed `decision:` block. `checkpoints` is one of CHECKPOINT_MODES; anything else fails closed to vote."""
    checkpoints: str = DEFAULT_CHECKPOINTS
    sensitive_paths: tuple[str, ...] = ()
    high_spend_ratio: float = DEFAULT_HIGH_SPEND_RATIO


def parse_decision(data: Any) -> DecisionConfig:
    """The DecisionConfig of a parsed config mapping. A missing or malformed block is the vote default, so omitting
    `decision:` (or writing only `autonomy: unattended`) never selects the ladder."""
    if not isinstance(data, dict):
        return DecisionConfig()
    block: Any = data.get("decision")
    if not isinstance(block, dict):
        return DecisionConfig()
    mode: str = miniyaml.get_str(block, "checkpoints", DEFAULT_CHECKPOINTS).strip().lower()
    ratio: float = miniyaml.get_float(block, "high_spend_ratio", DEFAULT_HIGH_SPEND_RATIO)
    return DecisionConfig(checkpoints=mode if mode in CHECKPOINT_MODES else DEFAULT_CHECKPOINTS,
                          sensitive_paths=tuple(miniyaml.get_list(block, "sensitive_paths")),
                          high_spend_ratio=ratio if 0 < ratio <= 1 else DEFAULT_HIGH_SPEND_RATIO)


def decision_from_text(text: str) -> DecisionConfig:
    return parse_decision(miniyaml.parse(text))


def _hash_config(config_text: str) -> str:
    policy_text: str = POLICY_REL.read_text(encoding="utf-8") if POLICY_REL.is_file() else ""
    digest = hashlib.sha256()
    digest.update(b"config\x1f")
    digest.update(config_text.encode("utf-8"))
    digest.update(b"\x1fpolicy\x1f")
    digest.update(policy_text.encode("utf-8"))
    return digest.hexdigest()


def base_config_text(cwd: Path | str, base_sha: str | None) -> str | None:
    """`.harness/config.yaml` as of `base_sha` (`git show <base>:.harness/config.yaml`); None when that commit or file
    cannot be read, so the caller fails closed instead of trusting the working tree or crashing."""
    if not base_sha or not SHA_RE.match(base_sha):
        return None
    git: str | None = os.environ.get("DTS2_GIT_BIN") or shutil.which("git")
    if not git:
        return None
    cmd: list[str] = [sys.executable, git] if git.endswith(".py") else [git]
    try:
        done = subprocess.run([*cmd, "show", f"{base_sha}:{CONFIG_REL}"], cwd=str(cwd), capture_output=True,
                              text=True, timeout=GIT_TIMEOUT_S, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0 or not done.stdout.strip():
        return None
    # Only YAML-shaped output counts as a base config: anything else (a stub git answering junk) falls back cleanly.
    if any(not (miniyaml.KEY_LINE.match(content) or miniyaml.is_item(content))
           for _, content in miniyaml.logical_lines(done.stdout)):
        return None
    return done.stdout


def frozen_config_text(cwd: Path | str, base_sha: str | None) -> str:
    """The config text a grant is judged against. With a `base_sha`, only that commit's config counts: when it
    cannot be read (unresolvable sha, no config at the base, git error, junk output) the result is `""`, which
    fails closed to `checkpoints: vote` — never the working tree's config, which the agent under review may have
    tampered with. Without a `base_sha` there is no commit to freeze from, so the working tree's config is used."""
    if base_sha is not None:
        frozen: str | None = base_config_text(cwd, base_sha)
        return frozen if frozen is not None else ""
    path: Path = Path(cwd) / CONFIG_REL
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def frozen_decision(cwd: Path | str, base_sha: str | None) -> DecisionConfig:
    """The decision block frozen from the base commit, never from an agent-modified working tree."""
    return decision_from_text(frozen_config_text(cwd, base_sha))


def policy_hash_frozen(cwd: Path | str, base_sha: str | None) -> str:
    """policy_hash over the frozen config text; equals policy_hash when no base sha is given."""
    return _hash_config(frozen_config_text(cwd, base_sha))


def _matches(path: str, pattern: str) -> bool:
    patterns: list[str] = [pattern, pattern[3:]] if pattern.startswith("**/") and len(pattern) > 3 else [pattern]
    return any(fnmatch.fnmatch(path, pat) or fnmatch.fnmatch(Path(path).name, pat) for pat in patterns)


def _is_low(path: str) -> bool:
    name: str = Path(path).name
    parts: set[str] = set(Path(path).parts)
    return path.endswith(LOW_SUFFIXES) or bool(parts & {"docs", "tests", "test"}) \
        or name.startswith("test_") or name.endswith(("_test.py", ".test.ts", "_spec.py"))


def classify_risk(files: list[str] | tuple[str, ...], config: DecisionConfig,
                  spend_ratio: float | None = None) -> str:
    """Risk of the real diff: low, high or unknown. A sensitive_paths hit, a hard area (.github, migrations, secrets,
    credentials, auth, security, .env files) or spend at/over high_spend_ratio is high; docs/tests-only is low;
    anything else is unknown, and unknown goes to a vote. An empty diff is low: nothing changes."""
    if spend_ratio is not None and spend_ratio >= config.high_spend_ratio:
        return "high"
    for path in files:
        name: str = Path(path).name
        if any(_matches(path, pattern) for pattern in config.sensitive_paths) \
                or bool(set(Path(path).parts) & HIGH_SEGMENTS) or name == ".env" or name.startswith(".env."):
            return "high"
    return "low" if all(_is_low(path) for path in files) else "unknown"


@dataclass(frozen=True)
class HeadDecision:
    """Head-rung evidence: the verifier's VERIFIED and an independent reviewer's APPROVE, SHA-bound like the record."""
    run: str
    step: str
    head_sha: str
    base_sha: str
    policy_hash: str
    head_provider: str
    verifier_provider: str
    reviewer_provider: str


def create_head_decision(*, run: str, step: str, head_sha: str, base_sha: str, policy_hash: str,
                         head_provider: str, verifier: dict[str, str], reviewer: dict[str, str],
                         created: int | None = None) -> dict[str, Any]:
    return {"v": RECORD_VERSION, "kind": HEAD_KIND, "run": run, "step": step, "head_sha": head_sha,
            "base_sha": base_sha, "policy_hash": policy_hash, "head_provider": head_provider,
            "verifier": dict(verifier), "reviewer": dict(reviewer),
            "created": int(time.time()) if created is None else created}


def validate_head(data: Any) -> HeadDecision | Invalid:
    """A typed HeadDecision, or Invalid. The reviewer must be a provider other than the head's, with verdict APPROVE;
    the verifier must say VERIFIED. The default branch is not decidable here at all (the merge gate enforces that)."""
    if not isinstance(data, dict):
        return Invalid(("head decision is not a JSON object",))
    problems: list[str] = []
    if data.get("v") != RECORD_VERSION:
        problems.append(f"v must be {RECORD_VERSION}")
    if data.get("kind") != HEAD_KIND:
        problems.append(f"kind must be {HEAD_KIND!r}")
    run, step = data.get("run"), data.get("step")
    if not isinstance(run, str) or not NAME_RE.match(run):
        problems.append("run must be a plain id string")
    if not isinstance(step, str) or not NAME_RE.match(step):
        problems.append("step (or lane) must be a plain id string")
    head_sha, base_sha = data.get("head_sha"), data.get("base_sha")
    if not isinstance(head_sha, str) or not SHA_RE.match(head_sha):
        problems.append("head_sha must be a commit sha")
    if not isinstance(base_sha, str) or not SHA_RE.match(base_sha):
        problems.append("base_sha must be a commit sha")
    hash_value = data.get("policy_hash")
    if not isinstance(hash_value, str) or not HASH_RE.match(hash_value):
        problems.append("policy_hash must be a sha256 hex digest")
    head_provider = data.get("head_provider")
    if not isinstance(head_provider, str) or not SEAT_RE.match(head_provider):
        problems.append("head_provider must be a plain id string")
    verifier, reviewer = data.get("verifier"), data.get("reviewer")
    verifier_provider = verifier.get("provider") if isinstance(verifier, dict) else None
    reviewer_provider = reviewer.get("provider") if isinstance(reviewer, dict) else None
    if not isinstance(verifier, dict) or verifier.get("verdict") != VERIFIER_VERDICT \
            or not isinstance(verifier_provider, str) or not SEAT_RE.match(verifier_provider):
        problems.append(f"verifier must be {{provider: plain-id, verdict: {VERIFIER_VERDICT}}}")
    if not isinstance(reviewer, dict) or reviewer.get("verdict") != "APPROVE" \
            or not isinstance(reviewer_provider, str) or not SEAT_RE.match(reviewer_provider):
        problems.append("reviewer must be {provider: plain-id, verdict: APPROVE}")
    if isinstance(head_provider, str) and isinstance(reviewer_provider, str) \
            and head_provider.strip().lower() == reviewer_provider.strip().lower():
        problems.append("the reviewer must be from another provider than the head")
    if problems:
        return Invalid(tuple(problems))
    return HeadDecision(run=str(run), step=str(step), head_sha=str(head_sha), base_sha=str(base_sha),
                        policy_hash=str(hash_value), head_provider=str(head_provider),
                        verifier_provider=str(verifier_provider), reviewer_provider=str(reviewer_provider))


def verify_head(data: Any, *, run: str, step: str, head_sha: str, base_sha: str,
                policy_hash: str) -> dict[str, Any]:
    parsed = validate_head(data)
    problems: list[str] = list(parsed.reasons) if isinstance(parsed, Invalid) else []
    record: HeadDecision | None = None if isinstance(parsed, Invalid) else parsed
    if record is not None:
        for field, wanted in (("run", run), ("step", step), ("head_sha", head_sha), ("base_sha", base_sha),
                              ("policy_hash", policy_hash)):
            if str(getattr(record, field)) != str(wanted):
                problems.append(f"{field} mismatch: record has {getattr(record, field)!r}, grant wants {wanted!r}")
    return {"ok": not problems, "problems": problems, "record": record}


def verify_head_path(path: Path, *, run: str, step: str, head_sha: str, base_sha: str,
                     policy_hash: str) -> dict[str, Any]:
    try:
        data: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"ok": False, "problems": [f"cannot read {path}: {exc}"], "record": None}
    return verify_head(data, run=run, step=step, head_sha=head_sha, base_sha=base_sha, policy_hash=policy_hash)


def head_path(runs_dir: Path | str, stamp: str, step: str) -> Path:
    return Path(runs_dir) / stamp / step / HEAD_NAME


def panel_majority(panel_votes: list[SeatVote] | tuple[SeatVote, ...]) -> str:
    """The panel's verdict: APPROVE when approvals are the strict majority, else REJECT (a tie stays REJECT)."""
    approve: int = sum(1 for v in panel_votes if v.vote == "APPROVE")
    return "APPROVE" if approve > len(panel_votes) - approve else "REJECT"


def is_unanimous_approve(record: DecisionRecord, seats: int = PANEL_SEATS) -> bool:
    """The hard-coded production panel: exactly `seats` votes, every one APPROVE. Nothing in YAML can weaken this."""
    return len(record.panel_votes) == seats and all(v.vote == "APPROVE" for v in record.panel_votes)


def create_record(*, run: str, step: str, head_sha: str, base_sha: str, policy_hash: str, ballot_kind: str,
                  verdict: str, panel_votes: list[SeatVote] | tuple[SeatVote, ...], created: int | None = None) -> dict[str, Any]:
    """The record as a JSON-ready dict. Validation happens in `validate`; create only assembles."""
    return {"v": RECORD_VERSION, "kind": KIND, "run": run, "step": step, "head_sha": head_sha, "base_sha": base_sha,
            "policy_hash": policy_hash, "ballot_kind": ballot_kind, "verdict": verdict,
            "panel_votes": [{"seat": v.seat, "vote": v.vote} for v in panel_votes],
            "created": int(time.time()) if created is None else created}


def validate(data: Any) -> DecisionRecord | Invalid:
    """A typed record from `data`, or Invalid with the reasons. The verdict must match the panel majority: a record
    cannot claim APPROVE over a rejecting panel."""
    if not isinstance(data, dict):
        return Invalid(("record is not a JSON object",))
    problems: list[str] = []
    if data.get("v") != RECORD_VERSION:
        problems.append(f"v must be {RECORD_VERSION}")
    if data.get("kind") != KIND:
        problems.append(f"kind must be {KIND!r}")
    run, step = data.get("run"), data.get("step")
    if not isinstance(run, str) or not NAME_RE.match(run):
        problems.append("run must be a plain id string")
    if not isinstance(step, str) or not NAME_RE.match(step):
        problems.append("step (or lane) must be a plain id string")
    head_sha, base_sha = data.get("head_sha"), data.get("base_sha")
    if not isinstance(head_sha, str) or not SHA_RE.match(head_sha):
        problems.append("head_sha must be a commit sha")
    if not isinstance(base_sha, str) or not SHA_RE.match(base_sha):
        problems.append("base_sha must be a commit sha")
    hash_value = data.get("policy_hash")
    if not isinstance(hash_value, str) or not HASH_RE.match(hash_value):
        problems.append("policy_hash must be a sha256 hex digest")
    ballot_kind = data.get("ballot_kind")
    if ballot_kind not in BALLOT_KINDS:
        problems.append(f"ballot_kind must be one of {', '.join(BALLOT_KINDS)}")
    verdict = data.get("verdict")
    if verdict not in VERDICTS:
        problems.append(f"verdict must be one of {', '.join(VERDICTS)}")
    raw_panel = data.get("panel_votes")
    panel: list[SeatVote] = []
    if not isinstance(raw_panel, list) or len(raw_panel) != PANEL_SEATS:
        problems.append(f"panel_votes must list exactly {PANEL_SEATS} seat votes")
    else:
        seats: list[str] = []
        for item in raw_panel:
            if not isinstance(item, dict) or not isinstance(item.get("seat"), str) or not SEAT_RE.match(item["seat"]) \
                    or item.get("vote") not in VERDICTS:
                problems.append("each panel vote must be {seat: plain-id, vote: APPROVE|REJECT}")
                continue
            seats.append(item["seat"])
            panel.append(SeatVote(item["seat"], str(item["vote"])))
        if len(set(seats)) != len(seats):
            problems.append("panel seats must be distinct")
    if panel and not problems and verdict != panel_majority(panel):
        problems.append(f"verdict {verdict} contradicts the panel majority {panel_majority(panel)}")
    if problems:
        return Invalid(tuple(problems))
    return DecisionRecord(run=str(run), step=str(step), head_sha=str(head_sha), base_sha=str(base_sha),
                          policy_hash=str(hash_value), ballot_kind=str(ballot_kind), verdict=str(verdict),
                          panel_votes=tuple(panel))


def load(path: Path) -> DecisionRecord | Invalid:
    """Read and validate the record file; a missing or torn file is Invalid."""
    try:
        data: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return Invalid((f"cannot read {path}: {exc}",))
    return validate(data)


def verify(data: Any, *, run: str, step: str, head_sha: str, base_sha: str, policy_hash: str,
           ballot_kind: str | tuple[str, ...] | None = None, require_unanimous: bool = False) -> dict[str, Any]:
    """Ok only when the record is valid and matches every binding field. `ballot_kind` (a single kind or tuple of
    allowed kinds) prevents e.g. a `plan` record from replaying for a `build`/`risk` grant. `require_unanimous` adds
    the hard-coded 3-0 APPROVE panel the default branch and `merge.deploys_production` demand."""
    parsed = validate(data)
    problems: list[str] = list(parsed.reasons) if isinstance(parsed, Invalid) else []
    record: DecisionRecord | None = None if isinstance(parsed, Invalid) else parsed
    if record is not None:
        expected: dict[str, tuple[str, str]] = {"run": ("run", run), "step": ("step", step), "head_sha": ("head_sha", head_sha),
                                                "base_sha": ("base_sha", base_sha), "policy_hash": ("policy_hash", policy_hash)}
        for field, (label, wanted) in expected.items():
            if str(getattr(record, field)) != str(wanted):
                problems.append(f"{label} mismatch: record has {getattr(record, field)!r}, grant wants {wanted!r}")
        if ballot_kind is not None:
            allowed: tuple[str, ...] = (ballot_kind,) if isinstance(ballot_kind, str) else tuple(ballot_kind)
            if record.ballot_kind not in allowed:
                problems.append(f"ballot_kind mismatch: record has {record.ballot_kind!r}, grant wants {' or '.join(allowed)}")
        if require_unanimous and not is_unanimous_approve(record):
            problems.append(f"requires a hard-coded {PANEL_SEATS}-0 APPROVE panel, got "
                            f"{'-'.join(v.vote for v in record.panel_votes)}")
    return {"ok": not problems, "problems": problems, "record": record}


def verify_path(path: Path, *, run: str, step: str, head_sha: str, base_sha: str, policy_hash: str,
                ballot_kind: str | tuple[str, ...] | None = None, require_unanimous: bool = False) -> dict[str, Any]:
    """verify over the record file at `path`; a missing or unreadable file is a refusal, never a pass."""
    try:
        data: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"ok": False, "problems": [f"cannot read {path}: {exc}"], "record": None}
    return verify(data, run=run, step=step, head_sha=head_sha, base_sha=base_sha,
                  policy_hash=policy_hash, ballot_kind=ballot_kind, require_unanimous=require_unanimous)


def record_path(runs_dir: Path | str, stamp: str, step: str) -> Path:
    """Where a run keeps the decision record of one step or lane: `<runs>/<stamp>/<step>/decision-record.json`."""
    return Path(runs_dir) / stamp / step / RECORD_NAME


def parse_votes(text: str) -> list[SeatVote] | Invalid:
    """`seat=APPROVE,other=REJECT` from the CLI into seat votes."""
    panel: list[SeatVote] = []
    for part in text.split(","):
        seat, sep, vote = part.partition("=")
        seat, vote = seat.strip(), vote.strip()
        if not sep or not SEAT_RE.match(seat) or vote not in VERDICTS:
            return Invalid((f"bad vote {part.strip()!r}: want seat=APPROVE|REJECT",))
        panel.append(SeatVote(seat, vote))
    return panel


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    ph = sub.add_parser("policy-hash", help="print the policy hash of the effective repo config/policy")
    ph.add_argument("--cwd", default=".")
    ph.add_argument("--base-sha", default=None, help="freeze the config from this commit instead of the working tree")
    dc = sub.add_parser("decision-config", help="print the decision ladder frozen from the base commit")
    dc.add_argument("--cwd", default=".")
    dc.add_argument("--base-sha", default=None)
    cr = sub.add_parser("create", help="write a decision record")
    cr.add_argument("--run", required=True)
    cr.add_argument("--step", required=True)
    cr.add_argument("--head-sha", required=True)
    cr.add_argument("--base-sha", required=True)
    cr.add_argument("--ballot-kind", required=True, choices=list(BALLOT_KINDS))
    cr.add_argument("--verdict", required=True, choices=list(VERDICTS))
    cr.add_argument("--votes", required=True, help="comma-separated seat=APPROVE|REJECT (three seats)")
    cr.add_argument("--policy-hash", default=None)
    cr.add_argument("--cwd", default=".")
    cr.add_argument("--out", required=True)
    vf = sub.add_parser("verify", help="verify a record file against the expected bindings")
    vf.add_argument("file")
    vf.add_argument("--run", required=True)
    vf.add_argument("--step", required=True)
    vf.add_argument("--head-sha", required=True)
    vf.add_argument("--base-sha", required=True)
    vf.add_argument("--policy-hash", default=None)
    vf.add_argument("--cwd", default=".")
    vf.add_argument("--ballot-kind", default=None, choices=list(BALLOT_KINDS),
                    help="require this exact ballot_kind (plan|build|risk)")
    vf.add_argument("--require-unanimous", action="store_true", help="also require a hard-coded 3-0 APPROVE panel")
    ch = sub.add_parser("create-head", help="write head-rung evidence (verifier VERIFIED, cross-provider reviewer APPROVE)")
    ch.add_argument("--run", required=True)
    ch.add_argument("--step", required=True)
    ch.add_argument("--head-sha", required=True)
    ch.add_argument("--base-sha", required=True)
    ch.add_argument("--head-provider", required=True)
    ch.add_argument("--verifier-provider", required=True)
    ch.add_argument("--reviewer-provider", required=True)
    ch.add_argument("--policy-hash", default=None)
    ch.add_argument("--cwd", default=".")
    ch.add_argument("--out", required=True)
    vh = sub.add_parser("verify-head", help="verify head-rung evidence against the expected bindings")
    vh.add_argument("file")
    vh.add_argument("--run", required=True)
    vh.add_argument("--step", required=True)
    vh.add_argument("--head-sha", required=True)
    vh.add_argument("--base-sha", required=True)
    vh.add_argument("--policy-hash", default=None)
    vh.add_argument("--cwd", default=".")
    args = parser.parse_args()

    if args.cmd == "policy-hash":
        print(json.dumps({"ok": True, "policy_hash": policy_hash_frozen(Path(args.cwd), args.base_sha)}))
        return 0
    if args.cmd == "decision-config":
        config = frozen_decision(Path(args.cwd), args.base_sha)
        print(json.dumps({"ok": True, "checkpoints": config.checkpoints,
                          "sensitive_paths": list(config.sensitive_paths),
                          "high_spend_ratio": config.high_spend_ratio,
                          "policy_hash": policy_hash_frozen(Path(args.cwd), args.base_sha)}))
        return 0

    hash_value: str = args.policy_hash or policy_hash_frozen(Path(args.cwd), args.base_sha)
    if args.cmd == "create":
        panel_or_invalid = parse_votes(args.votes)
        if isinstance(panel_or_invalid, Invalid):
            print(json.dumps({"ok": False, "problems": list(panel_or_invalid.reasons)}))
            return 1
        record = create_record(run=args.run, step=args.step, head_sha=args.head_sha, base_sha=args.base_sha,
                               policy_hash=hash_value, ballot_kind=args.ballot_kind, verdict=args.verdict,
                               panel_votes=panel_or_invalid)
        parsed = validate(record)
        if isinstance(parsed, Invalid):
            print(json.dumps({"ok": False, "problems": list(parsed.reasons)}))
            return 1
        atomic_write(Path(args.out), json.dumps(record, indent=2, sort_keys=True) + "\n")
        print(json.dumps({"ok": True, "out": args.out, "record": record}))
        return 0
    if args.cmd == "create-head":
        head_record = create_head_decision(
            run=args.run, step=args.step, head_sha=args.head_sha, base_sha=args.base_sha, policy_hash=hash_value,
            head_provider=args.head_provider,
            verifier={"provider": args.verifier_provider, "verdict": VERIFIER_VERDICT},
            reviewer={"provider": args.reviewer_provider, "verdict": "APPROVE"})
        parsed_head = validate_head(head_record)
        if isinstance(parsed_head, Invalid):
            print(json.dumps({"ok": False, "problems": list(parsed_head.reasons)}))
            return 1
        atomic_write(Path(args.out), json.dumps(head_record, indent=2, sort_keys=True) + "\n")
        print(json.dumps({"ok": True, "out": args.out, "record": head_record}))
        return 0
    if args.cmd == "verify-head":
        head_result = verify_head_path(Path(args.file), run=args.run, step=args.step, head_sha=args.head_sha,
                                       base_sha=args.base_sha, policy_hash=hash_value)
        print(json.dumps({"ok": head_result["ok"], "problems": head_result["problems"]}))
        return 0 if head_result["ok"] else 1

    result = verify_path(Path(args.file), run=args.run, step=args.step, head_sha=args.head_sha, base_sha=args.base_sha,
                         policy_hash=hash_value, ballot_kind=args.ballot_kind, require_unanimous=args.require_unanimous)
    printable: dict[str, Any] = {"ok": result["ok"], "problems": result["problems"]}
    if result["record"] is not None:
        printable["record"] = create_record(run=result["record"].run, step=result["record"].step,
                                            head_sha=result["record"].head_sha, base_sha=result["record"].base_sha,
                                            policy_hash=result["record"].policy_hash, ballot_kind=result["record"].ballot_kind,
                                            verdict=result["record"].verdict, panel_votes=result["record"].panel_votes)
    print(json.dumps(printable))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
