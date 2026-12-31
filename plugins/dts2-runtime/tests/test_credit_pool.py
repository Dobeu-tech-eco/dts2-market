"""Credit-pool router (PR 3): disabled by default, locked reserve/settle,
RFC 3339 expiry gate, HTTP 402/429 handling, pricing and usage parsing."""
from __future__ import annotations

import json
import stat
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Final

from helpers import PLUGIN_ROOT

SCRIPTS: Final[Path] = PLUGIN_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
import credit_pool  # noqa: E402
import roster  # noqa: E402

FUTURE: Final[str] = "2999-01-31T00:00:00Z"
NOW: Final[datetime] = datetime(2026, 12, 30, tzinfo=timezone.utc)


def make_pool(tmp: Path, **overrides: Any) -> Path:
    path = tmp / "credit-pools.json"
    pool: dict[str, Any] = {
        "name": "codex", "logicalProvider": "codex", "enabled": True,
        "status": "disabled", "expires_at": FUTURE,
        "balance_micro_usd": 10_000_000, "reserved_micro_usd": 0, "reservations": {},
    }
    pool.update(overrides)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "pools": {"codex": pool}}), encoding="utf-8")
    return path


class DisabledDefaultTests(unittest.TestCase):
    def test_missing_file_is_disabled_and_routes_to_subscription(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw) / "credit-pools.json"
            status = credit_pool.pool_status(path, now=NOW)
            self.assertFalse(status["active"])
            self.assertEqual(status["route"], "subscription")
            self.assertEqual(status["agent"], "codex")
            self.assertFalse(credit_pool.reserve(path, reservation_id="r1", estimated_micro_usd=100, now=NOW)["ok"])

    def test_init_creates_disabled_file_at_0600_in_0700_dir(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw) / ".dts2" / "credit-pools.json"
            credit_pool.ensure_pool_file(path)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
            self.assertEqual(json.loads(path.read_text())["pools"], {})
            self.assertFalse(credit_pool.pool_status(path, now=NOW)["active"])

    def test_pool_file_never_stores_a_raw_key(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw) / "credit-pools.json"
            with self.assertRaises(credit_pool.CreditPoolError):
                credit_pool._write_document(path, {"pools": {"codex": {"api_key": "sk-" + "x" * 24}}})  # noqa: SLF001


class ExpiryGateTests(unittest.TestCase):
    def test_12_5_and_other_malformed_expiries_stay_disabled(self) -> None:
        for bad in ("12/5", "2027-01-31", "2027-01-31T00:00:00", "not-a-date", None, ""):
            with tempfile.TemporaryDirectory() as raw:
                path = make_pool(Path(raw), expires_at=bad)
                status = credit_pool.pool_status(path, now=NOW)
                self.assertFalse(status["active"], bad)
                self.assertEqual(status["agent"], "codex", bad)

    def test_missing_balance_stays_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            path = make_pool(Path(raw), balance_micro_usd=None)
            self.assertFalse(credit_pool.pool_status(path, now=NOW)["active"])

    def test_expired_pool_stays_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            past = (NOW - timedelta(days=1)).isoformat()
            path = make_pool(Path(raw), expires_at=past)
            self.assertFalse(credit_pool.pool_status(path, now=NOW)["active"])

    def test_valid_rfc3339_and_balance_activate(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            path = make_pool(Path(raw))
            status = credit_pool.pool_status(path, now=NOW)
            self.assertTrue(status["active"])
            self.assertEqual((status["agent"], status["route"]), ("codex-api", "api-key"))
        self.assertTrue(credit_pool.is_rfc3339(FUTURE))
        self.assertIsNone(credit_pool.parse_rfc3339("12/5"))
        self.assertIsNotNone(credit_pool.parse_rfc3339("2027-01-31T00:00:00+01:00"))


class ReserveSettleTests(unittest.TestCase):
    def test_reserve_then_settle_charges_actual_and_releases(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            path = make_pool(Path(raw))
            got = credit_pool.reserve(path, reservation_id="r1", estimated_micro_usd=2_000_000, model="gpt-6.1-sol", now=NOW)
            self.assertTrue(got["ok"])
            self.assertEqual(credit_pool.pool_status(path, now=NOW)["available_micro_usd"], 8_000_000)
            done = credit_pool.settle(path, reservation_id="r1", actual_micro_usd=1_500_000)
            self.assertTrue(done["ok"])
            status = credit_pool.pool_status(path, now=NOW)
            self.assertEqual((status["balance_micro_usd"], status["reserved_micro_usd"]), (8_500_000, 0))

    def test_crash_keeps_reservation(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            path = make_pool(Path(raw))
            credit_pool.reserve(path, reservation_id="crashed", estimated_micro_usd=3_000_000, now=NOW)
            # No settle: a fresh read (as after a crash) still holds the money.
            status = credit_pool.pool_status(path, now=NOW)
            self.assertEqual(status["reserved_micro_usd"], 3_000_000)
            self.assertEqual(status["available_micro_usd"], 7_000_000)
            with self.assertRaises(credit_pool.CreditPoolError):
                credit_pool.settle(path, reservation_id="crashed")  # no actual: never assumed zero
            self.assertEqual(credit_pool.pool_status(path, now=NOW)["reserved_micro_usd"], 3_000_000)

    def test_reserve_over_balance_falls_back_without_reserving(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            path = make_pool(Path(raw), balance_micro_usd=100)
            got = credit_pool.reserve(path, reservation_id="big", estimated_micro_usd=101, now=NOW)
            self.assertFalse(got["ok"])
            self.assertEqual(got["agent"], "codex")
            self.assertEqual(credit_pool.pool_status(path, now=NOW)["reserved_micro_usd"], 0)

    def test_concurrent_reserves_cannot_overdraw(self) -> None:
        import threading

        with tempfile.TemporaryDirectory() as raw:
            path = make_pool(Path(raw))
            results: list[bool] = []
            threads = [
                threading.Thread(target=lambda rid=rid: results.append(
                    credit_pool.reserve(path, reservation_id=rid, estimated_micro_usd=6_000_000, now=NOW)["ok"]))
                for rid in ("t1", "t2")
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual(sorted(results), [False, True])
            self.assertEqual(credit_pool.pool_status(path, now=NOW)["reserved_micro_usd"], 6_000_000)

    def test_settle_by_usage_uses_pricing(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            path = make_pool(Path(raw))
            credit_pool.reserve(path, reservation_id="u1", estimated_micro_usd=5_000_000, model="gpt-6.1-sol", now=NOW)
            done = credit_pool.settle(path, reservation_id="u1",
                                      usage={"input_tokens": 1000, "output_tokens": 100}, model="gpt-6.1-sol")
            # 1000 * 2.5 micro + 100 * 15 micro = 4000 micro-USD
            self.assertEqual(done["settled_micro_usd"], 4000)


class HttpStatusTests(unittest.TestCase):
    def test_402_closes_pool_pending_reconciliation(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            path = make_pool(Path(raw))
            credit_pool.reserve(path, reservation_id="r1", estimated_micro_usd=100, now=NOW)
            out = credit_pool.record_http_status(path, http_status=402, reservation_id="r1")
            self.assertTrue(out["closed"])
            status = credit_pool.pool_status(path, now=NOW)
            self.assertFalse(status["active"])
            self.assertEqual(status["reserved_micro_usd"], 100)  # spend unknown: held, not freed
            self.assertEqual(credit_pool.settle(path, reservation_id="r1", http_status=402)["closed"], True)

    def test_429_falls_back_for_one_call_only_and_adds_no_seat(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            path = make_pool(Path(raw))
            credit_pool.reserve(path, reservation_id="r1", estimated_micro_usd=100, now=NOW)
            out = credit_pool.record_http_status(path, http_status=429, reservation_id="r1")
            self.assertFalse(out["closed"])
            self.assertEqual(out["agent"], "codex")
            self.assertFalse(out["adds_seat"])
            status = credit_pool.pool_status(path, now=NOW)  # pool stays open for the next call
            self.assertTrue(status["active"])
            self.assertEqual(status["reserved_micro_usd"], 0)


class PricingAndUsageTests(unittest.TestCase):
    def test_unknown_pricing_falls_back_to_subscription(self) -> None:
        self.assertIsNone(credit_pool.price_for_model("no-such-model"))
        self.assertIsNone(credit_pool.estimate_cost_micro_usd("no-such-model", 1000, 100))
        with tempfile.TemporaryDirectory() as raw:
            path = make_pool(Path(raw))
            self.assertEqual(credit_pool.resolve_route(path, model="no-such-model", now=NOW)["agent"], "codex")
            self.assertEqual(credit_pool.resolve_route(path, model="gpt-6.1-sol", now=NOW)["agent"], "codex-api")

    def test_pricing_is_versioned_and_decimal_exact(self) -> None:
        pricing = credit_pool.price_for_model("gpt-6.1-sol")
        assert pricing is not None
        self.assertEqual(pricing["pricing_version"], credit_pool.PRICING_VERSION)
        self.assertEqual(credit_pool.estimate_cost_micro_usd("gpt-6.1-sol", 1_000_000, 0), 2_500_000)
        self.assertEqual(credit_pool.to_micro_usd("1.234567"), 1_234_567)

    def test_parse_codex_exec_json_usage(self) -> None:
        text = "\n".join([
            json.dumps({"type": "thread.started", "thread_id": "t"}),
            json.dumps({"type": "turn.completed", "usage": {"input_tokens": 1200, "cached_input_tokens": 200, "output_tokens": 300}}),
        ])
        usage = credit_pool.parse_codex_usage(text)
        assert usage is not None
        self.assertEqual((usage["input_tokens"], usage["cached_input_tokens"], usage["output_tokens"]), (1200, 200, 300))
        self.assertIsNone(credit_pool.parse_codex_usage("not json\n"))
        self.assertEqual(credit_pool.cost_micro_usd("gpt-6.1-sol", usage), credit_pool.estimate_cost_micro_usd("gpt-6.1-sol", 1200, 300, 200))


class LogicalProviderTests(unittest.TestCase):
    def test_codex_and_codex_api_are_one_logical_provider(self) -> None:
        self.assertEqual(roster.logical_provider("codex-api"), "codex")
        self.assertEqual(roster.logical_provider("codex"), "codex")
        self.assertEqual(roster.canonical_provider("codex-api"), "codex")
        self.assertEqual(roster.dedupe_by_logical_provider(["codex", "codex-api", "claude"]), ["codex", "claude"])

    def test_route_resolution_disabled_by_default(self) -> None:
        self.assertEqual(roster.route_resolution(pool_active=False)["agent"], "codex")
        self.assertEqual(roster.route_resolution(pool_active=True)["agent"], "codex-api")
        self.assertEqual(roster.preferred_codex_agent(pool_active=True), "codex-api")

    def test_profile_shape(self) -> None:
        profile = json.loads((PLUGIN_ROOT / "profiles" / "agents" / "codex-api.json").read_text())
        self.assertEqual(profile["logicalProvider"], "codex")
        self.assertEqual(profile["billingRoute"], "api-key")
        self.assertIs(profile["leadEligible"], False)
        self.assertEqual(profile["auth"], "api-key")
        self.assertIs(profile["keyRequired"], True)
        self.assertEqual(profile["apiKeyEnv"], "CODEX_API_KEY")
        blocked = profile["readOnlyBlockedModels"]["gpt-6.3-astra"]
        self.assertEqual(blocked["allowRoles"], ["second-opinion"])

    def test_cli_status_and_route(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw) / "credit-pools.json"
            out = subprocess.run(
                [sys.executable, "-I", str(SCRIPTS / "credit_pool.py"), "--file", str(path), "status"],
                capture_output=True, text=True, check=True)
            data = json.loads(out.stdout)
            self.assertFalse(data["active"])
            self.assertEqual(data["agent"], "codex")


if __name__ == "__main__":
    unittest.main()
