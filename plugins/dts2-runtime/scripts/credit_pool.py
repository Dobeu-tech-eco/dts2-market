#!/usr/bin/env python3
"""Credit-pool router state: pay-as-you-go credit pools, committed disabled.

The pool file lives at ``~/.dts2/credit-pools.json`` (``DTS2_CREDIT_POOLS_FILE``
or ``$DTS2_HOME/credit-pools.json`` override it) with mode 0600 in a 0700
folder. It never stores a raw key: only a key reference label, balances and
reservations in integer micro-USD. All money maths uses ``Decimal`` and is
stored as integer micro-USD, never as a float.

A pool routes calls to the API-key agent (``codex-api``) only when it is
explicitly enabled, holds a remaining balance, and carries a valid RFC 3339
``expires_at`` timestamp with a timezone that has not passed. Anything else
-- the default committed state, a missing or malformed expiry such as
``12/5``, a missing balance, a closed pool -- falls back to the subscription
agent (``codex``) for every call.

Reserve and settle hold an exclusive file lock across the read-modify-write
and persist through ``state_io.atomic_write``. A reservation is written
before the paid call starts, so a crashed call keeps its reservation: the
reserved micro-USD stay held until an explicit settle or reconciliation,
never assumed to be zero spend.

HTTP 402 (billing / quota exhausted) closes the pool pending reconciliation.
HTTP 429 (rate limit) falls back to the subscription route for that call
only, releases that call's reservation, and neither closes the pool nor
adds a seat.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import sys
import uuid
from datetime import datetime, timezone
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Final, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parent))
import portable  # noqa: E402
import state_io  # noqa: E402

POOL_FILE_NAME: Final[str] = "credit-pools.json"
POOL_ENV_FILE: Final[str] = "DTS2_CREDIT_POOLS_FILE"
HOME_ENV: Final[str] = "DTS2_HOME"
DEFAULT_HOME_DIR: Final[str] = ".dts2"
DIR_MODE: Final[int] = 0o700
FILE_MODE: Final[int] = 0o600
SCHEMA_VERSION: Final[int] = 1
DEFAULT_POOL: Final[str] = "codex"
LOGICAL_PROVIDER: Final[str] = "codex"
API_AGENT: Final[str] = "codex-api"
SUBSCRIPTION_AGENT: Final[str] = "codex"
ROUTE_API_KEY: Final[str] = "api-key"
ROUTE_SUBSCRIPTION: Final[str] = "subscription"
STATUS_DISABLED: Final[str] = "disabled"
STATUS_ACTIVE: Final[str] = "active"
STATUS_CLOSED: Final[str] = "closed"
MICRO_PER_USD: Final[int] = 1_000_000
PRICING_VERSION: Final[str] = "2026-12-30.1"

# Versioned pricing, micro-USD per 1,000,000 tokens. An unlisted model has no
# known pricing and therefore falls back to the subscription route.
MODEL_PRICING: Final[dict[str, dict[str, int]]] = {
    "gpt-6.3-astra": {"input": 5_000_000, "cached_input": 500_000, "output": 30_000_000},
    "gpt-6.2-astra": {"input": 5_000_000, "cached_input": 500_000, "output": 30_000_000},
    "gpt-6-astra": {"input": 5_000_000, "cached_input": 500_000, "output": 30_000_000},
    "gpt-6.1-sol": {"input": 2_500_000, "cached_input": 250_000, "output": 15_000_000},
    "gpt-6-luna": {"input": 800_000, "cached_input": 80_000, "output": 4_800_000},
}
PRICING: Final[dict[str, Any]] = {"version": PRICING_VERSION, "models": MODEL_PRICING}

RFC3339_RE: Final[re.Pattern[str]] = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$"
)
SECRET_FIELD: Final[re.Pattern[str]] = re.compile(r"(?i)(api[_-]?key|secret|token|password)\s*$")
RAW_KEY: Final[re.Pattern[str]] = re.compile(r"\b(?:sk|xai)-[A-Za-z0-9_-]{20,}")


class CreditPoolError(Exception):
    """Raised for a malformed pool file or an unknown reservation."""


def pool_path(path: Path | str | None = None) -> Path:
    """The pool file: an explicit path, else the env override, else ``~/.dts2/credit-pools.json``."""
    if path is not None:
        return Path(path).expanduser()
    override = os.environ.get(POOL_ENV_FILE)
    if override:
        return Path(override).expanduser()
    home = os.environ.get(HOME_ENV)
    base = Path(home).expanduser() if home else Path.home() / DEFAULT_HOME_DIR
    return base / POOL_FILE_NAME


def default_pool_path() -> Path:
    return pool_path()


def _now(now: datetime | None = None) -> datetime:
    current = now or datetime.now(timezone.utc)
    return current if current.tzinfo is not None else current.replace(tzinfo=timezone.utc)


def parse_rfc3339(value: Any) -> datetime | None:
    """A timezone-aware datetime for a strict RFC 3339 timestamp, else None.

    ``12/5``, a bare date, a timestamp without a timezone and any malformed
    value all give None, so none of them can ever activate a pool.
    """
    if not isinstance(value, str) or not RFC3339_RE.match(value.strip()):
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def is_rfc3339(value: Any) -> bool:
    return parse_rfc3339(value) is not None


def to_micro_usd(value: Any) -> int | None:
    """Integer micro-USD from an int (already micro-USD), a Decimal or a decimal string of USD, else None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, Decimal):
        return int((value * MICRO_PER_USD).to_integral_value(rounding=ROUND_CEILING))
    if isinstance(value, str):
        try:
            return int((Decimal(value.strip()) * MICRO_PER_USD).to_integral_value(rounding=ROUND_CEILING))
        except InvalidOperation:
            return None
    return None


def micro_to_usd_text(micro: int) -> str:
    return str((Decimal(micro) / MICRO_PER_USD).normalize())


def _reject_secrets(value: Any, where: str = "pool file") -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if SECRET_FIELD.search(str(key)) or RAW_KEY.search(str(key)):
                raise CreditPoolError(f"{where} must never store a raw key (field '{key}')")
            _reject_secrets(item, where)
    elif isinstance(value, list):
        for item in value:
            _reject_secrets(item, where)
    elif isinstance(value, str) and RAW_KEY.search(value):
        raise CreditPoolError(f"{where} must never store a raw key")


def default_document() -> dict[str, Any]:
    return {"version": SCHEMA_VERSION, "pools": {}}


def default_pool(name: str = DEFAULT_POOL) -> dict[str, Any]:
    return {
        "name": name, "logicalProvider": LOGICAL_PROVIDER, "enabled": False,
        "status": STATUS_DISABLED, "expires_at": None, "balance_micro_usd": None,
        "reserved_micro_usd": 0, "reservations": {},
    }


def _ensure_parent(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(path.parent, DIR_MODE)


@contextlib.contextmanager
def _locked(path: Path) -> Iterator[None]:
    """Hold an exclusive lock on ``<pool file>.lock`` for one read-modify-write."""
    _ensure_parent(path)
    lock_path = path.with_name(path.name + ".lock")
    handle = open(lock_path, "a+", encoding="utf-8")  # noqa: SIM115 - closed below
    try:
        with contextlib.suppress(OSError):
            os.chmod(lock_path, FILE_MODE)
        portable.lock_exclusive(handle, blocking=True)
        try:
            yield
        finally:
            portable.unlock(handle)
    finally:
        handle.close()


def _read_document(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return default_document()
    except OSError as exc:
        raise CreditPoolError(f"cannot read pool file {path}: {exc}") from exc
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise CreditPoolError(f"pool file {path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("pools", {}), dict):
        raise CreditPoolError(f"pool file {path} must be an object with a 'pools' object")
    data.setdefault("version", SCHEMA_VERSION)
    data.setdefault("pools", {})
    return data


def _write_document(path: Path, document: dict[str, Any]) -> None:
    _reject_secrets(document)
    _ensure_parent(path)
    state_io.atomic_write(path, json.dumps(document, indent=2, sort_keys=True) + "\n", mode=FILE_MODE)
    with contextlib.suppress(OSError):
        os.chmod(path, FILE_MODE)


def load_pools(path: Path | str | None = None) -> dict[str, Any]:
    return _read_document(pool_path(path))


def ensure_pool_file(path: Path | str | None = None) -> Path:
    """Create the pool file (0600, parent 0700) with every pool disabled when it is missing."""
    target = pool_path(path)
    with _locked(target):
        if not target.exists():
            _write_document(target, default_document())
        else:
            with contextlib.suppress(OSError):
                os.chmod(target, FILE_MODE)
    return target


def get_pool(document: dict[str, Any], name: str = DEFAULT_POOL) -> dict[str, Any]:
    pool = document.get("pools", {}).get(name)
    return pool if isinstance(pool, dict) else default_pool(name)


def reserved_total(pool: dict[str, Any]) -> int:
    reservations = pool.get("reservations")
    if isinstance(reservations, dict):
        total = sum(
            int(item.get("micro_usd", 0)) for item in reservations.values()
            if isinstance(item, dict) and isinstance(item.get("micro_usd"), int)
        )
        return total
    stored = pool.get("reserved_micro_usd")
    return stored if isinstance(stored, int) and not isinstance(stored, bool) else 0


def available_micro_usd(pool: dict[str, Any]) -> int | None:
    balance = pool.get("balance_micro_usd")
    if not isinstance(balance, int) or isinstance(balance, bool):
        return None
    return balance - reserved_total(pool)


def pool_blocker(pool: dict[str, Any], now: datetime | None = None) -> str | None:
    """Why this pool cannot route a paid call, or None when it can. Disabled is the default."""
    if pool.get("status") == STATUS_CLOSED:
        return "credit pool is closed pending reconciliation"
    if pool.get("enabled") is not True:
        return "credit pool is disabled"
    expires = parse_rfc3339(pool.get("expires_at"))
    if expires is None:
        return "credit pool has no valid RFC 3339 expires_at with a timezone"
    if expires <= _now(now):
        return "credit pool has expired"
    balance = pool.get("balance_micro_usd")
    if not isinstance(balance, int) or isinstance(balance, bool):
        return "credit pool has no remaining balance supplied"
    if balance - reserved_total(pool) <= 0:
        return "credit pool has no remaining balance"
    return None


def pool_active(pool: dict[str, Any], now: datetime | None = None) -> bool:
    return pool_blocker(pool, now) is None


def is_active(path: Path | str | None = None, name: str = DEFAULT_POOL, now: datetime | None = None) -> bool:
    target = pool_path(path)
    if not target.exists():
        return False
    return pool_active(get_pool(_read_document(target), name), now)


def pool_status(path: Path | str | None = None, name: str = DEFAULT_POOL, now: datetime | None = None) -> dict[str, Any]:
    target = pool_path(path)
    pool = get_pool(_read_document(target), name) if target.exists() else default_pool(name)
    blocker = pool_blocker(pool, now)
    active = blocker is None
    return {
        "ok": True, "pool": name, "path": str(target), "active": active,
        "enabled": pool.get("enabled") is True, "status": STATUS_ACTIVE if active else str(pool.get("status") or STATUS_DISABLED),
        "route": ROUTE_API_KEY if active else ROUTE_SUBSCRIPTION,
        "agent": API_AGENT if active else SUBSCRIPTION_AGENT,
        "logicalProvider": LOGICAL_PROVIDER, "reason": blocker or "credit pool is active",
        "expires_at": pool.get("expires_at"), "balance_micro_usd": pool.get("balance_micro_usd"),
        "reserved_micro_usd": reserved_total(pool), "available_micro_usd": available_micro_usd(pool),
        "pricing_version": PRICING_VERSION,
    }


def configure_pool(
    path: Path | str | None = None, name: str = DEFAULT_POOL, *, enabled: bool = False,
    expires_at: str | None = None, balance_micro_usd: int | None = None, balance_usd: Any = None,
) -> dict[str, Any]:
    """Record pool settings without ever storing a key. A pool stays disabled
    unless a valid RFC 3339 expiry and a balance are both supplied."""
    target = pool_path(path)
    balance = balance_micro_usd if balance_micro_usd is not None else to_micro_usd(balance_usd)
    with _locked(target):
        document = _read_document(target) if target.exists() else default_document()
        pool = get_pool(document, name)
        pool.update({"name": name, "logicalProvider": LOGICAL_PROVIDER, "enabled": bool(enabled),
                     "expires_at": expires_at, "balance_micro_usd": balance})
        if pool.get("status") == STATUS_CLOSED and enabled:
            pool["status"] = STATUS_DISABLED
        elif pool.get("status") not in (STATUS_CLOSED,):
            pool["status"] = STATUS_DISABLED
        pool["reservations"] = pool.get("reservations") if isinstance(pool.get("reservations"), dict) else {}
        pool["reserved_micro_usd"] = reserved_total(pool)
        document["pools"][name] = pool
        _write_document(target, document)
    return pool_status(target, name)


# Backwards-friendly alias for callers that speak of updating rather than configuring.
update_pool = configure_pool
set_pool = configure_pool


def price_for_model(model: str | None, pricing_version: str | None = None) -> dict[str, Any] | None:
    """Versioned pricing for one model, or None when its pricing is unknown."""
    if pricing_version not in (None, PRICING_VERSION) or not model:
        return None
    rates = MODEL_PRICING.get(model)
    if rates is None:
        return None
    return {"model": model, "pricing_version": PRICING_VERSION, **rates}


def pricing_for_model(model: str | None) -> dict[str, Any] | None:
    return price_for_model(model)


def estimate_cost_micro_usd(model: str | None, input_tokens: int = 0, output_tokens: int = 0,
                            cached_input_tokens: int = 0) -> int | None:
    """Micro-USD for a token count under the versioned pricing, or None for an unknown model."""
    rates = price_for_model(model)
    if rates is None:
        return None
    cached = min(max(int(cached_input_tokens), 0), max(int(input_tokens), 0))
    fresh = max(int(input_tokens), 0) - cached
    total = (
        Decimal(fresh) * Decimal(rates["input"])
        + Decimal(cached) * Decimal(rates["cached_input"])
        + Decimal(max(int(output_tokens), 0)) * Decimal(rates["output"])
    ) / Decimal(MICRO_PER_USD)
    return int(total.to_integral_value(rounding=ROUND_CEILING))


def cost_micro_usd(model: str | None, usage: dict[str, Any]) -> int | None:
    return estimate_cost_micro_usd(
        model, int(usage.get("input_tokens", 0) or 0), int(usage.get("output_tokens", 0) or 0),
        int(usage.get("cached_input_tokens", 0) or 0))


def parse_codex_usage(text: str) -> dict[str, Any] | None:
    """Token usage from ``codex exec --json`` output (JSON lines or one JSON object).

    Reads a ``turn.completed`` event's ``usage`` (or a top-level ``usage``)
    and returns input, cached input and output token counts, else None.
    """
    usage: dict[str, Any] | None = None
    for line in str(text).splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        try:
            event = json.loads(stripped)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        candidate = event.get("usage") if isinstance(event.get("usage"), dict) else None
        if event.get("type") == "turn.completed" and isinstance(event.get("usage"), dict):
            candidate = event["usage"]
        item = event.get("item")
        if isinstance(item, dict) and isinstance(item.get("usage"), dict):
            candidate = item["usage"]
        if isinstance(candidate, dict):
            usage = candidate
    if usage is None:
        try:
            whole = json.loads(str(text))
        except ValueError:
            return None
        if isinstance(whole, dict) and isinstance(whole.get("usage"), dict):
            usage = whole["usage"]
    if usage is None:
        return None

    def count(*keys: str) -> int:
        for key in keys:
            value = usage.get(key)  # type: ignore[union-attr]
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                return value
        return 0

    result = {
        "input_tokens": count("input_tokens", "inputTokens", "prompt_tokens"),
        "cached_input_tokens": count("cached_input_tokens", "cachedInputTokens", "cache_read_input_tokens"),
        "output_tokens": count("output_tokens", "outputTokens", "completion_tokens"),
    }
    result["total_tokens"] = result["input_tokens"] + result["output_tokens"]
    return result


# Alias matching the CLI wording.
parse_codex_exec_json = parse_codex_usage
parse_usage = parse_codex_usage


def resolve_route(path: Path | str | None = None, name: str = DEFAULT_POOL, model: str | None = None,
                  now: datetime | None = None) -> dict[str, Any]:
    """The route for one call: ``codex-api`` only when an active pool permits
    and the model's pricing is known, else the subscription ``codex``."""
    status = pool_status(path, name, now)
    if not status["active"]:
        return {**status, "route": ROUTE_SUBSCRIPTION, "agent": SUBSCRIPTION_AGENT}
    if model is not None and price_for_model(model) is None:
        return {**status, "active": True, "route": ROUTE_SUBSCRIPTION, "agent": SUBSCRIPTION_AGENT,
                "reason": f"no known pricing for model '{model}'; subscription fallback"}
    return status


def route_for_call(path: Path | str | None = None, name: str = DEFAULT_POOL, model: str | None = None,
                   now: datetime | None = None) -> dict[str, Any]:
    return resolve_route(path, name, model, now)


def reserve(path: Path | str | None = None, name: str = DEFAULT_POOL, reservation_id: str | None = None,
            estimated_micro_usd: int = 0, model: str | None = None, now: datetime | None = None) -> dict[str, Any]:
    """Reserve estimated micro-USD under the lock before a paid call.

    When the pool cannot pay, no reservation is written and the caller falls
    back to the subscription route. The reservation survives a crash of the
    caller because it is already persisted when this returns.
    """
    target = pool_path(path)
    rid = reservation_id or uuid.uuid4().hex
    estimate = max(int(estimated_micro_usd), 0)
    with _locked(target):
        document = _read_document(target) if target.exists() else default_document()
        pool = get_pool(document, name)
        blocker = pool_blocker(pool, now)
        if blocker is not None:
            return {"ok": False, "route": ROUTE_SUBSCRIPTION, "agent": SUBSCRIPTION_AGENT,
                    "pool": name, "reservation_id": None, "reason": blocker}
        if model is not None and price_for_model(model) is None:
            return {"ok": False, "route": ROUTE_SUBSCRIPTION, "agent": SUBSCRIPTION_AGENT,
                    "pool": name, "reservation_id": None,
                    "reason": f"no known pricing for model '{model}'; subscription fallback"}
        available = available_micro_usd(pool) or 0
        if estimate > available:
            return {"ok": False, "route": ROUTE_SUBSCRIPTION, "agent": SUBSCRIPTION_AGENT,
                    "pool": name, "reservation_id": None, "reason": "credit pool balance is too low for this reservation"}
        reservations = pool.get("reservations") if isinstance(pool.get("reservations"), dict) else {}
        if rid in reservations:
            raise CreditPoolError(f"reservation '{rid}' already exists")
        reservations[rid] = {"micro_usd": estimate, "model": model, "state": "reserved",
                             "created_at": _now(now).isoformat()}
        pool["reservations"] = reservations
        pool["reserved_micro_usd"] = reserved_total(pool)
        document["pools"][name] = pool
        _write_document(target, document)
    return {"ok": True, "route": ROUTE_API_KEY, "agent": API_AGENT, "pool": name,
            "reservation_id": rid, "reserved_micro_usd": estimate, "reason": "reserved against the credit pool"}


def settle(path: Path | str | None = None, name: str = DEFAULT_POOL, reservation_id: str | None = None,
           actual_micro_usd: int | None = None, http_status: int | None = None,
           usage: dict[str, Any] | None = None, model: str | None = None) -> dict[str, Any]:
    """Settle one reservation under the lock.

    With an actual cost (or usage plus a priced model) the balance is charged
    that amount and the reservation is released. HTTP 402 closes the pool
    pending reconciliation and keeps the reservation held, because the real
    spend is unknown. HTTP 429 releases the reservation, charges nothing and
    leaves the pool open: that one call falls back to the subscription route.
    A settle with no actual cost and no HTTP status keeps the reservation.
    """
    if http_status == 402:
        return record_http_status(path, name, 402, reservation_id)
    if http_status == 429:
        return record_http_status(path, name, 429, reservation_id)
    target = pool_path(path)
    with _locked(target):
        document = _read_document(target) if target.exists() else default_document()
        pool = get_pool(document, name)
        reservations = pool.get("reservations") if isinstance(pool.get("reservations"), dict) else {}
        if reservation_id is None or reservation_id not in reservations:
            raise CreditPoolError(f"unknown reservation '{reservation_id}'")
        actual = actual_micro_usd
        if actual is None and usage is not None:
            actual = cost_micro_usd(model or (reservations[reservation_id] or {}).get("model"), usage)
        if actual is None:
            raise CreditPoolError("no actual cost supplied; reservation kept")
        actual = max(int(actual), 0)
        balance = pool.get("balance_micro_usd")
        if isinstance(balance, int) and not isinstance(balance, bool):
            pool["balance_micro_usd"] = balance - actual
        del reservations[reservation_id]
        pool["reservations"] = reservations
        pool["reserved_micro_usd"] = reserved_total(pool)
        document["pools"][name] = pool
        _write_document(target, document)
    return {"ok": True, "pool": name, "reservation_id": reservation_id, "settled_micro_usd": actual,
            "route": ROUTE_API_KEY, "agent": API_AGENT, "reason": "settled against the credit pool"}


def record_http_status(path: Path | str | None = None, name: str = DEFAULT_POOL, http_status: int = 0,
                       reservation_id: str | None = None) -> dict[str, Any]:
    """Apply an HTTP outcome: 402 closes the pool, 429 is a one-call fallback."""
    target = pool_path(path)
    if http_status == 402:
        with _locked(target):
            document = _read_document(target) if target.exists() else default_document()
            pool = get_pool(document, name)
            pool["status"] = STATUS_CLOSED
            pool["enabled"] = False
            pool["reserved_micro_usd"] = reserved_total(pool)
            document["pools"][name] = pool
            _write_document(target, document)
        return {"ok": False, "pool": name, "closed": True, "route": ROUTE_SUBSCRIPTION,
                "agent": SUBSCRIPTION_AGENT, "reservation_id": reservation_id,
                "reason": "HTTP 402: credit pool closed pending reconciliation"}
    if http_status == 429:
        with _locked(target):
            document = _read_document(target) if target.exists() else default_document()
            pool = get_pool(document, name)
            reservations = pool.get("reservations") if isinstance(pool.get("reservations"), dict) else {}
            if reservation_id is not None and reservation_id in reservations:
                del reservations[reservation_id]
                pool["reservations"] = reservations
                pool["reserved_micro_usd"] = reserved_total(pool)
                document["pools"][name] = pool
                _write_document(target, document)
        return {"ok": False, "pool": name, "closed": False, "route": ROUTE_SUBSCRIPTION,
                "agent": SUBSCRIPTION_AGENT, "reservation_id": reservation_id, "adds_seat": False,
                "reason": "HTTP 429: subscription fallback for this call only"}
    return {"ok": True, "pool": name, "closed": False, "route": ROUTE_API_KEY, "agent": API_AGENT,
            "reason": f"HTTP {http_status}: no pool change"}


# Aliases with the wording the acceptance criteria use.
handle_http_status = record_http_status
apply_http_status = record_http_status


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", default=None, help="pool file (default ~/.dts2/credit-pools.json)")
    sub = parser.add_subparsers(dest="cmd", required=True)
    status_cmd = sub.add_parser("status", help="show one pool, disabled by default")
    status_cmd.add_argument("--pool", default=DEFAULT_POOL)
    init_cmd = sub.add_parser("init", help="create the pool file disabled, mode 0600")
    init_cmd.add_argument("--pool", default=DEFAULT_POOL)
    configure_cmd = sub.add_parser("configure", help="record expiry and balance; no key is ever stored")
    configure_cmd.add_argument("--pool", default=DEFAULT_POOL)
    configure_cmd.add_argument("--enable", action="store_true")
    configure_cmd.add_argument("--expires-at", default=None)
    configure_cmd.add_argument("--balance-micro-usd", type=int, default=None)
    configure_cmd.add_argument("--balance-usd", default=None)
    reserve_cmd = sub.add_parser("reserve", help="reserve estimated micro-USD before a paid call")
    reserve_cmd.add_argument("--pool", default=DEFAULT_POOL)
    reserve_cmd.add_argument("--reservation-id", default=None)
    reserve_cmd.add_argument("--estimated-micro-usd", type=int, default=0)
    reserve_cmd.add_argument("--model", default=None)
    settle_cmd = sub.add_parser("settle", help="settle a reservation with its actual micro-USD")
    settle_cmd.add_argument("--pool", default=DEFAULT_POOL)
    settle_cmd.add_argument("--reservation-id", required=True)
    settle_cmd.add_argument("--actual-micro-usd", type=int, default=None)
    settle_cmd.add_argument("--http-status", type=int, default=None)
    route_cmd = sub.add_parser("route", help="which agent one call takes")
    route_cmd.add_argument("--pool", default=DEFAULT_POOL)
    route_cmd.add_argument("--model", default=None)
    usage_cmd = sub.add_parser("parse-usage", help="token usage from codex exec --json on stdin")
    usage_cmd.add_argument("--model", default=None)
    price_cmd = sub.add_parser("price", help="versioned pricing for one model")
    price_cmd.add_argument("--model", required=True)
    args = parser.parse_args(argv)
    target = pool_path(args.file)
    try:
        if args.cmd == "status":
            result: dict[str, Any] = pool_status(target, args.pool)
        elif args.cmd == "init":
            ensure_pool_file(target)
            result = pool_status(target, args.pool)
        elif args.cmd == "configure":
            result = configure_pool(target, args.pool, enabled=args.enable, expires_at=args.expires_at,
                                    balance_micro_usd=args.balance_micro_usd, balance_usd=args.balance_usd)
        elif args.cmd == "reserve":
            result = reserve(target, args.pool, args.reservation_id, args.estimated_micro_usd, args.model)
        elif args.cmd == "settle":
            result = settle(target, args.pool, args.reservation_id, args.actual_micro_usd, args.http_status)
        elif args.cmd == "route":
            result = resolve_route(target, args.pool, args.model)
        elif args.cmd == "parse-usage":
            usage = parse_codex_usage(sys.stdin.read())
            result = {"ok": usage is not None, "usage": usage,
                      "cost_micro_usd": cost_micro_usd(args.model, usage) if usage and args.model else None}
        elif args.cmd == "price":
            pricing = price_for_model(args.model)
            result = {"ok": pricing is not None, "pricing": pricing,
                      "reason": None if pricing else "unknown pricing; subscription fallback"}
        else:  # pragma: no cover - argparse restricts the choices
            result = {"ok": False, "reason": f"unknown command {args.cmd}"}
    except CreditPoolError as error:
        print(f"credit-pool error: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
