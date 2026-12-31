#!/usr/bin/env python3
"""Second opinions and votes from models connected through T3 Code, used only after each one answers a live check.

`roster.py probe` finds agent CLIs installed on this machine. A session that runs elsewhere (a cloud container, for example)
finds only Claude, even when its T3 Code connector reaches other providers. A script cannot call a connector, so the session
makes the T3 calls and this script decides what to ask, whether an answer counts, and which seats are live.

  wanted                           the model ids to look for in T3's provider list, per agent
  plan --offers LIST [--usable L]  one check per agent that this machine cannot run itself, with a one-time code;
                                   --only A plans that agent alone and keeps the other results
  record --agent A --run-file F    the result of that check; the seat is live only when every condition holds. A code works once
  status                           live seats and one line for the run status
  launch --agent A --prompt-file F launch arguments and a request id for a real prompt; refused when the seat is not live
  answer --agent A --request R ... whether the answer to that request counts, once; a failed run takes the seat out

What T3 returned is untrusted, so it comes in through files and never as an argument: a shell would run `$(...)` in it.
A run file is JSON with `status`, `instance`, `executedModel`, `runtimeMode`, and `reply` or `error`.

An offer is `<T3 instance>/<model id>` with an optional `@<effort option id>`. See docs/T3-CONNECTOR.md."""
from __future__ import annotations

import argparse
import contextlib
import json
import re
import secrets
import sys
import time
from pathlib import Path
from typing import Any, Final

sys.path.insert(0, str(Path(__file__).resolve().parent))
import checks  # noqa: E402
import contracts  # noqa: E402
import profiles as profile_store  # noqa: E402
import roster  # noqa: E402
import settings_cache  # noqa: E402
import state_io  # noqa: E402

CACHE_PARTS: Final[tuple[str, ...]] = ("cache", "t3-connector.json")
WRITERS: Final[tuple[str, ...]] = ("plan", "record", "launch", "answer")  # they read the cache, change it and save it
SETTING: Final[str] = "t3_connector"
SETTING_OFF: Final[str] = "none"
LEAD_FAMILY: Final[str] = "claude"
TIER: Final[str] = "frontier"
REVIEW_TASK: Final[str] = "review"
RUNTIME_MODE: Final[str] = "approval-required"  # the strictest T3 mode: a provider that cannot run in it gets no seat
STATUS_OK: Final[str] = "completed"
CHECK_EFFORT: Final[str] = "low"
SEAT_EFFORT: Final[str] = "high"
CODE_BYTES: Final[int] = 4
CHECK_TTL_S: Final[int] = 3600
MAX_PROMPT_CHARS: Final[int] = 100_000  # T3 takes 120,000 characters in one message
MAX_REASON_CHARS: Final[int] = 300
REPLY_FORMAT: Final[str] = "T3-LIVE {code}"
CHECK_PROMPT: Final[str] = (
    "Connector check. Use no tools and read no files. Reply with exactly this one line and nothing else: " + REPLY_FORMAT)
VOTE: Final[str] = "vote"
PURPOSES: Final[tuple[str, ...]] = (VOTE, roster.SECOND_OPINION)
RUN_FIELDS: Final[dict[str, str]] = {  # key in the run file -> name used here
    "status": "status", "instance": "instance", "executedModel": "executed_model", "runtimeMode": "runtime_mode",
    "reply": "reply", "error": "error"}
OFFER: Final[re.Pattern[str]] = re.compile(
    r"(?P<instance>[A-Za-z0-9][\w.:-]*)/(?P<model>[A-Za-z0-9][\w.:-]*)(?:@(?P<effort>[A-Za-z][\w-]*))?", re.ASCII)


class UsageError(Exception):
    """Bad arguments: exit 2."""


class Refused(Exception):
    """The seat may not be used: exit 1."""


def cache_file(repo: Path) -> Path:
    return state_io.harness_path(repo, *CACHE_PARTS)


def config_file(repo: Path) -> Path:
    return repo / state_io.CONFIG_REL


def enabled(repo: Path) -> bool:
    return str(settings_cache.load(repo)["local"][SETTING]).strip().lower() != SETTING_OFF


def read_agents(repo: Path) -> dict[str, dict[str, Any]]:
    """The cached seats by agent name; a missing or damaged cache reads as no seats."""
    try:
        data: Any = json.loads(cache_file(repo).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    agents: Any = data.get("agents") if isinstance(data, dict) else None
    return {k: v for k, v in agents.items() if isinstance(v, dict)} if isinstance(agents, dict) else {}


def write_agents(repo: Path, agents: dict[str, dict[str, Any]]) -> None:
    path: Path = cache_file(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    state_io.atomic_write(path, json.dumps({"agents": agents}, indent=2) + "\n")


def models_for(profile: dict[str, Any]) -> list[str]:
    """The model ids this agent may use for a vote or second opinion, best first. A Claude id never counts, whatever a
    repository's own profile says: it would be the lead's family under another name."""
    listed: list[Any] = [*(profile.get("voteModels") or []), *(profile.get("t3Models") or []), profile["models"].get(TIER)]
    allowed: list[str] = []
    for model in listed:
        if not isinstance(model, str) or not model or model in allowed or model.lower().startswith(LEAD_FAMILY):
            continue
        try:
            roster.check_read_only_model(profile, roster.SECOND_OPINION, model, False)
        except roster.RosterError:
            continue
        allowed.append(model)
    return allowed


def candidates(repo: Path) -> dict[str, dict[str, Any]]:
    """Agents from another model family that may hold a second-opinion seat and name a frontier model."""
    found: dict[str, dict[str, Any]] = {}
    for name, profile in roster.load_profiles(repo).items():
        if name.startswith(LEAD_FAMILY) or profile.get("keyRequired") is True or profile.get("leadEligible") is False:
            continue
        if roster.SECOND_OPINION in profile["roles"] and models_for(profile):
            found[name] = profile
    return found


def owner_refusal(repo: Path, name: str, profile: dict[str, Any]) -> str | None:
    """Why the owner's roster, budget, this agent's rules or a cooldown keep it out, or None."""
    config: Path = config_file(repo)
    entry: dict[str, Any] = next((e for e in roster.read_roster(config) if e["name"] == name), {"name": name})
    if entry.get("included") is False:
        return roster.EXCLUDED_REASON
    if entry.get("roles") and roster.SECOND_OPINION not in entry["roles"]:
        return "its roster roles do not include second-opinion"
    if roster.ledger_budget(entry, profile, roster.read_budget(config).get(name, ""), repo) == "exhausted":
        return "budget exhausted"
    cooling: dict[str, Any] | None = roster.cooling_entry(name)
    if cooling is not None:
        return roster.COOLDOWN_REASON_FMT.format(reset=cooling.get("reset_at", ""), why=cooling.get("reason", ""))
    return roster.dispatch_denial(entry, profile, REVIEW_TASK, TIER)


def parse_offers(text: str) -> list[dict[str, str | None]]:
    offers: list[dict[str, str | None]] = []
    for part in filter(None, (p.strip() for p in text.split(","))):
        match = OFFER.fullmatch(part)
        if match is None:
            raise UsageError(f"bad offer {part!r}; write <T3 instance>/<model id>, with @<effort option id> when it has one")
        offers.append(match.groupdict())
    return offers


def launch_args(seat: dict[str, Any], title: str, effort: str) -> dict[str, Any]:
    """Arguments for T3's thread launch. A scratch folder, so the model never sees or edits a repository checkout."""
    selection: dict[str, Any] = {"instanceId": seat["instance"], "model": seat["model"]}
    if seat.get("effortOption"):
        selection["options"] = {seat["effortOption"]: effort}
    return {"title": title, "scratch": True, "runtimeMode": RUNTIME_MODE, "generateTitle": False, "modelSelection": selection}


def new_seat(name: str, offer: dict[str, str | None]) -> dict[str, Any]:
    seat: dict[str, Any] = {
        "agent": name, "instance": offer["instance"], "model": offer["model"], "effortOption": offer["effort"],
        "nonce": secrets.token_hex(CODE_BYTES), "live": False, "reason": "not checked yet", "checked_at": 0, "requests": {},
    }
    seat["launch"] = {**launch_args(seat, f"Connector check: {name}", CHECK_EFFORT),
                      "message": CHECK_PROMPT.format(code=seat["nonce"])}
    return seat


def make_plan(repo: Path, offers: list[dict[str, str | None]], usable: set[str], only: str | None = None) -> dict[str, Any]:
    if not enabled(repo):
        write_agents(repo, {})
        return {"enabled": False, "seats": [], "skipped": [], "ignoredOffers": [], "line": status_line(repo)}
    by_model: dict[str | None, dict[str, str | None]] = {}
    for offer in offers:
        by_model.setdefault(offer["model"], offer)
    seats: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    known: set[str] = set()
    agents: dict[str, dict[str, Any]] = candidates(repo)
    usable_providers: set[str] = {roster.logical_provider(u) for u in usable}
    if only is not None and only not in agents:
        raise UsageError(f"'{only}' cannot hold a T3 seat; `wanted` lists the agents that can")
    for name, profile in agents.items():
        models: list[str] = models_for(profile)
        known.update(models)
        if only not in (None, name):
            continue
        match: str | None = next((m for m in models if m in by_model), None)
        reason: str | None = "already usable on this machine" if (
            name in usable or roster.logical_provider(name) in usable_providers
        ) else owner_refusal(repo, name, profile)
        if reason is None and match is None:
            reason = f"none of its models was offered (looked for {', '.join(models)})"
        if reason is not None:
            skipped.append({"agent": name, "reason": reason})
        else:
            seats.append(new_seat(name, by_model[match]))
    kept: dict[str, dict[str, Any]] = {} if only is None else {n: s for n, s in read_agents(repo).items() if n != only}
    write_agents(repo, {**kept, **{seat["agent"]: seat for seat in seats}})
    ignored: list[str] = [f"{o['instance']}/{o['model']}" for o in offers if o["model"] not in known]
    return {"enabled": True, "seats": seats, "skipped": skipped, "ignoredOffers": ignored, "line": status_line(repo)}


def same_model(asked: str, ran: str, effort: str) -> bool:
    """T3 may add the effort it was given to the id it reports (`<model>-high`). Any other difference is another model.
    A bare id is accepted because some providers report no effort, and T3 has no separate field for it."""
    return ran in (asked, f"{asked}-{effort}")


def run_problem(seat: dict[str, Any], args: argparse.Namespace, effort: str) -> str | None:
    """Why this finished T3 run cannot be trusted as the seat's own answer, or None."""
    if args.status != STATUS_OK:
        detail: str = " ".join((args.error or "").split())[:MAX_REASON_CHARS]
        return f"T3 run {args.status or 'has no status'}" + (f": {detail}" if detail else "")
    if args.runtime_mode != RUNTIME_MODE:
        return f"it ran in '{args.runtime_mode}' mode; only {RUNTIME_MODE} counts"
    if args.instance != seat["instance"]:
        return f"it came from T3 provider '{args.instance}', not '{seat['instance']}'"
    if not args.executed_model:
        return "T3 did not say which model answered"
    if not same_model(seat["model"], args.executed_model, effort):
        return f"asked for {seat['model']} but it answered as {args.executed_model}"
    return None


def planned_seat(repo: Path, name: str) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    agents: dict[str, dict[str, Any]] = read_agents(repo)
    seat: dict[str, Any] | None = agents.get(name)
    if seat is None or not all(isinstance(seat.get(k), str) and seat[k] for k in ("instance", "model")):
        raise UsageError(f"no planned T3 check for '{name}'; run `plan` first")
    return agents, seat


def settle(repo: Path, agents: dict[str, dict[str, Any]], seat: dict[str, Any], problem: str | None) -> None:
    """Save the seat's state. A failure also closes its other open requests, so a late answer cannot count."""
    seat.update({"live": problem is None, "reason": problem or "ok", "checked_at": int(time.time())})
    if problem is not None:
        seat["requests"] = {}
    write_agents(repo, agents)


def record(repo: Path, args: argparse.Namespace) -> dict[str, Any]:
    agents, seat = planned_seat(repo, args.agent)
    code: Any = seat.pop("nonce", None)  # one use, whatever the result
    if not code:
        raise UsageError(f"the check for '{args.agent}' was already recorded; run `plan` again for a new code")
    problem: str | None = run_problem(seat, args, CHECK_EFFORT)
    if problem is None and args.reply.strip() != REPLY_FORMAT.format(code=code):
        problem = "it did not return its code"
    settle(repo, agents, seat, problem)
    return {"agent": args.agent, "live": seat["live"], "reason": seat["reason"], "line": status_line(repo)}


def is_live(seat: dict[str, Any]) -> bool:
    checked: Any = seat.get("checked_at")
    fresh: bool = isinstance(checked, int) and 0 <= time.time() - checked <= CHECK_TTL_S
    return seat.get("live") is True and fresh and isinstance(seat.get("instance"), str) and isinstance(seat.get("model"), str)


def split_seats(repo: Path) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    """(usable seats, reason for each other seat). The owner's limits are read again here, so a stop set after the live
    check holds from the next launch."""
    agents: dict[str, dict[str, Any]] = candidates(repo)
    live: dict[str, dict[str, Any]] = {}
    down: dict[str, str] = {}
    for name, seat in read_agents(repo).items():
        why: str | None = "it may not hold this seat"
        if not is_live(seat):
            why = "check is out of date" if seat.get("live") is True else str(seat.get("reason", "unknown"))
        elif name in agents:
            why = owner_refusal(repo, name, agents[name])
            if why is None and seat.get("model") not in models_for(agents[name]):
                why = f"model {seat.get('model')} is no longer allowed by profile"
        if why is None:
            live[name] = seat
        else:
            down[name] = why
    return live, down


def live_seats(repo: Path) -> dict[str, dict[str, Any]]:
    return split_seats(repo)[0] if enabled(repo) else {}


def status_line(repo: Path) -> str:
    if not enabled(repo):
        return f"T3 connector: off ({SETTING}: {SETTING_OFF})"
    live, reasons = split_seats(repo)
    down: list[str] = [f"{name} ({why})" for name, why in reasons.items()]
    names: str = ", ".join(f"{name}/{seat['model']}" for name, seat in live.items()) or "none"
    return f"T3 connector: live {names}" + (f"; not used: {'; '.join(down)}" if down else "")


def open_requests(seat: dict[str, Any]) -> dict[str, Any]:
    """Launched prompts that have no judged answer yet: request id -> purpose."""
    value: Any = seat.get("requests")
    return dict(value) if isinstance(value, dict) else {}


def launch(repo: Path, args: argparse.Namespace) -> dict[str, Any]:
    agents: dict[str, dict[str, Any]] = read_agents(repo)
    seat: dict[str, Any] | None = agents.get(args.agent)
    if seat is None or args.agent not in live_seats(repo):
        raise Refused(f"'{args.agent}' has no live T3 seat; run the check again or use the harness roster")
    try:
        text: str = Path(args.prompt_file).read_text(encoding="utf-8")
    except OSError as error:
        raise UsageError(f"cannot read the prompt file: {error.strerror}") from error
    if len(text) > MAX_PROMPT_CHARS:
        raise Refused(f"the prompt is {len(text)} characters; the limit is {MAX_PROMPT_CHARS}. Split it or skip this seat and say so")
    if profile_store.has_raw_key(text) or any(shape.search(text) for shape in checks.KEY_SHAPES):
        raise Refused("the prompt holds something that looks like an API key; remove it before it leaves this machine")
    request: str = secrets.token_hex(CODE_BYTES)
    seat["requests"] = {**open_requests(seat), request: args.purpose}
    write_agents(repo, agents)
    return {"agent": args.agent, "request": request, "promptFile": args.prompt_file, "promptChars": len(text),
            "launch": launch_args(seat, f"{args.purpose}: {args.agent} {request}", SEAT_EFFORT)}


def reply_text(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError as error:
        raise UsageError(f"cannot read the reply file: {error.strerror}") from error


def answer(repo: Path, args: argparse.Namespace) -> dict[str, Any]:
    agents, seat = planned_seat(repo, args.agent)
    waiting: dict[str, Any] = open_requests(seat)
    problem: str | None = run_problem(seat, args, SEAT_EFFORT)
    # Read before anything is saved, so a mistyped path does not use up the request. A failed run has no reply to read.
    text: str = reply_text(args.reply_file) if problem is None else ""
    if waiting.pop(args.request, None) != args.purpose:
        problem = f"no open request '{args.request}' for a {args.purpose} from this seat"
    elif problem is not None:
        settle(repo, agents, seat, problem)
    else:
        seat["requests"] = waiting
        write_agents(repo, agents)
    if problem is None and not text.strip():
        problem = "the answer is empty"
    vote: str | None = None
    if problem is None and args.purpose == VOTE:
        ballot: Any = contracts.parse_ballot(text, args.agent)
        vote = None if isinstance(ballot, contracts.Invalid) else ballot.vote
        problem = None if vote else "no single `VOTE: APPROVE` or `VOTE: REJECT` on the first line"
    return {"agent": args.agent, "model": seat["model"], "ok": problem is None, "seatFailed": problem is not None,
            "reason": problem or "ok", "vote": vote, "approvesMerge": False}


def names_of(text: str) -> set[str]:
    return {part.strip() for part in text.split(",") if part.strip()}


def load_run(args: argparse.Namespace) -> None:
    """Add the fields of the run file to `args`; a missing field is empty."""
    try:
        data: Any = json.loads(Path(args.run_file).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise UsageError(f"cannot read the run file: {type(error).__name__}") from error
    if not isinstance(data, dict) or not all(isinstance(data.get(key, ""), str) for key in RUN_FIELDS):
        raise UsageError(f"the run file must be a JSON object of texts: {', '.join(RUN_FIELDS)}")
    for key, name in RUN_FIELDS.items():
        setattr(args, name, data.get(key, ""))


def add_run_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--agent", required=True)
    parser.add_argument("--run-file", required=True, help="JSON file with what T3 returned for the run")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", default=".")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("wanted")
    plan = sub.add_parser("plan")
    plan.add_argument("--offers", required=True, help="comma-separated <T3 instance>/<model id>[@<effort option id>]")
    plan.add_argument("--usable", default="", help="the `usable` list from roster.py probe")
    plan.add_argument("--only", default=None, help="plan this agent alone and keep the other results")
    rec = sub.add_parser("record")
    add_run_flags(rec)
    sub.add_parser("status")
    lau = sub.add_parser("launch")
    lau.add_argument("--agent", required=True)
    lau.add_argument("--prompt-file", required=True)
    lau.add_argument("--purpose", choices=PURPOSES, default=roster.SECOND_OPINION)
    ans = sub.add_parser("answer")
    add_run_flags(ans)
    ans.add_argument("--request", required=True, help="the `request` id that `launch` printed")
    ans.add_argument("--reply-file", default="", help="the saved reply; not needed when the run failed")
    ans.add_argument("--purpose", choices=PURPOSES, default=roster.SECOND_OPINION)
    return parser


def dispatch(repo: Path, args: argparse.Namespace) -> dict[str, Any]:
    if args.command == "wanted":
        return {"enabled": enabled(repo), "agents": [{"agent": n, "models": models_for(p)} for n, p in candidates(repo).items()]}
    if args.command == "plan":
        return make_plan(repo, parse_offers(args.offers), names_of(args.usable), args.only)
    if args.command == "record":
        load_run(args)
        return record(repo, args)
    if args.command == "launch":
        return launch(repo, args)
    if args.command == "answer":
        load_run(args)
        return answer(repo, args)
    return {"enabled": enabled(repo), "usable": list(live_seats(repo)), "line": status_line(repo)}


def cache_lock(repo: Path, command: str) -> contextlib.AbstractContextManager[Any]:
    """Hold the cache for a whole command that changes it. Panel seats start together, and without this the last one
    to save would drop the requests the others had just opened."""
    if command not in WRITERS:
        return contextlib.nullcontext()
    path: Path = cache_file(repo)
    return state_io.FileStore(path.parent).lock(path.name)


def main() -> int:
    args = build_parser().parse_args()
    repo: Path = Path(args.repo)
    try:
        with cache_lock(repo, args.command):
            result: dict[str, Any] = dispatch(repo, args)
        print(json.dumps(result))
    except state_io.LockBusy:
        print("t3 connector: another command is using the seat cache; run this one again", file=sys.stderr)
        return 2
    except (UsageError, roster.RosterError) as error:
        print(f"t3 connector: {error}", file=sys.stderr)
        return 2
    except Refused as error:
        print(f"t3 connector: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
