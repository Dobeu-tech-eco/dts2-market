#!/usr/bin/env python3
"""Shadow model scores: a private, gitignored record of how each model actually did, keyed by provider, model, role
and task class.

`record` writes one score to `.harness/model-scores.json`; `show` reads the rows back, with filters. Only the head
writes: with `DTS2_SON` set every write is refused, so a son can neither score nor overwrite the head's record.

`seat` answers a seating question and always returns the seat order unchanged, because `seat_preference` defaults to
`shadow` (the `model_scores:` block of .harness/config.yaml may set it): the scores never change who votes, votes stay
unweighted, and a tie stays REJECT. The file stays on the machine: `.gitignore` excludes it and PRIVACY.md names it."""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Final

sys.path.insert(0, str(Path(__file__).resolve().parent))
import miniyaml  # noqa: E402
import state_io  # noqa: E402

ENCODING: Final[str] = "utf-8"
EXIT_OK: Final[int] = 0
EXIT_REFUSED: Final[int] = 2
SHADOW: Final[str] = "shadow"
SEAT_PREFERENCE_BLOCK: Final[str] = "model_scores"
SEAT_PREFERENCE_KEY: Final[str] = "seat_preference"
SCORE_MIN: Final[int] = 0
SCORE_MAX: Final[int] = 100
SON_MARKER: Final[str] = "DTS2_SON"
SON_BRANCH_PREFIX_VAR: Final[str] = "DTS2_SON_BRANCH_PREFIX"
KEY_FIELDS: Final[tuple[str, ...]] = ("provider", "model", "role", "task_class")


def emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload))


def inside_son() -> bool:
    return bool(os.environ.get(SON_MARKER) or os.environ.get(SON_BRANCH_PREFIX_VAR))


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def score_key(provider: str, model: str, role: str, task_class: str) -> tuple[str, str, str, str]:
    """The one key a score is stored under: provider, model, role and task class."""
    return (provider.strip(), model.strip(), role.strip(), task_class.strip())


def seat_preference(root: Path) -> str:
    """`shadow` unless the `model_scores:` block of .harness/config.yaml sets `seat_preference`."""
    try:
        text: str = (root / state_io.CONFIG_REL).read_text(encoding=ENCODING)
    except OSError:
        return SHADOW
    block: Any = miniyaml.parse(text).get(SEAT_PREFERENCE_BLOCK)
    value: Any = block.get(SEAT_PREFERENCE_KEY) if isinstance(block, dict) else None
    return value.strip().lower() if isinstance(value, str) and value.strip() else SHADOW


def read_scores(root: Path) -> dict[str, Any]:
    path: Path = root / state_io.MODEL_SCORES_REL
    if not path.is_file():
        return {"scores": []}
    try:
        data: Any = json.loads(path.read_text(encoding=ENCODING))
    except ValueError:
        return {"scores": []}
    rows: Any = data.get("scores") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return {"scores": []}
    return {"scores": [row for row in rows if isinstance(row, dict)
                       and all(isinstance(row.get(f), str) and row[f].strip() for f in KEY_FIELDS)]}


def write_scores(root: Path, data: dict[str, Any]) -> Path:
    return state_io.atomic_write(root / state_io.MODEL_SCORES_REL, json.dumps(data, indent=2, sort_keys=True) + "\n")


def record_score(root: Path, provider: str, model: str, role: str, task_class: str, score: int,
                 note: str | None) -> dict[str, Any]:
    """Replace the score stored under one (provider, model, role, task class) key, or add the key's first score.
    Head-only: a son's write is refused before anything changes on disk."""
    if inside_son():
        return {"ok": False, "refused": True, "error": "model scores are the head's alone; a son never records a score"}
    key: tuple[str, str, str, str] = score_key(provider, model, role, task_class)
    if not all(key) or not SCORE_MIN <= score <= SCORE_MAX:
        return {"ok": False, "error": "provider, model, role and task class are required; score is an integer 0-100"}
    data: dict[str, Any] = read_scores(root)
    row: dict[str, Any] = dict(zip(KEY_FIELDS, key))
    row.update({"score": score, "note": (note or "").strip() or None, "updated_at": now()})
    rows: list[dict[str, Any]] = data["scores"]
    kept: int = sum(1 for other in rows if score_key(other["provider"], other["model"], other["role"],
                                                    other["task_class"]) == key)
    data["scores"] = [other for other in rows
                      if score_key(other["provider"], other["model"], other["role"], other["task_class"]) != key]
    data["scores"].append(row)
    target: Path = write_scores(root, data)
    return {"ok": True, "path": str(target), "key": list(key), "replaced": kept > 0, "row": row}


def seat_order(preference: str, seats: list[str]) -> dict[str, Any]:
    """Shadow never changes who votes: the seat order comes back exactly as given, votes stay unweighted, and a tie
    stays REJECT. No score, however high, seats or unseats a voter."""
    return {"ok": True, "seat_preference": preference, "seats": list(seats), "unchanged": True,
            "weighted_votes": False, "tie": "REJECT"}


def cmd_record(args: argparse.Namespace) -> int:
    result: dict[str, Any] = record_score(Path(args.root), args.provider, args.model, args.role, args.task_class,
                                           args.score, args.note)
    emit(result)
    return EXIT_OK if result["ok"] else EXIT_REFUSED


def cmd_show(args: argparse.Namespace) -> int:
    rows: list[dict[str, Any]] = read_scores(Path(args.root))["scores"]
    wanted: dict[str, str] = {field: value.strip().lower() for field, value in (
        ("provider", args.provider), ("model", args.model), ("role", args.role), ("task_class", args.task_class)
    ) if value}
    picked: list[dict[str, Any]] = [row for row in rows
                                    if all(row.get(field, "").strip().lower() == value for field, value in wanted.items())]
    emit({"ok": True, "rows": picked, "count": len(picked)})
    return EXIT_OK


def cmd_seat(args: argparse.Namespace) -> int:
    seats: list[str] = [seat.strip() for seat in args.seats.split(",") if seat.strip()]
    if not seats:
        emit({"ok": False, "error": "--seats must name at least one seat"})
        return EXIT_REFUSED
    emit(seat_order(seat_preference(Path(args.root)), seats))
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    rec = sub.add_parser("record", help="write one score (the head only)")
    for flag in ("--provider", "--model", "--role", "--task-class"):
        rec.add_argument(flag, required=True)
    rec.add_argument("--score", type=int, required=True)
    rec.add_argument("--note", default=None)
    rec.add_argument("--root", default=".")
    show = sub.add_parser("show", help="read the rows back")
    for flag in ("--provider", "--model", "--role", "--task-class"):
        show.add_argument(flag, default=None)
    show.add_argument("--root", default=".")
    seat = sub.add_parser("seat", help="the seat order for a vote: never changed by a score")
    seat.add_argument("--seats", required=True)
    seat.add_argument("--root", default=".")
    return parser


def main(argv: list[str] | None = None) -> int:
    args: argparse.Namespace = build_parser().parse_args(argv)
    if args.cmd == "record":
        return cmd_record(args)
    if args.cmd == "show":
        return cmd_show(args)
    return cmd_seat(args)


if __name__ == "__main__":
    sys.exit(main())
