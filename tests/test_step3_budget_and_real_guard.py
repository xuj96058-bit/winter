"""Step 3 acceptance tests: default unpaid, concurrent daily $5 cap, crash/midnight recovery, WINTER_ALLOW_REAL."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock

import pandas as pd

import runtime
runtime.configure(preserve_test_env=True)

from winter_agents import research_budget
from winter_agents.coordinator import Coordinator
from ndxbots.order import FutuOrderClient, OrderError, OrderRequest


class TestStep3BudgetAndRealGuard(unittest.TestCase):
    def test_allow_paid_defaults_false_and_unpaid_submit_makes_zero_paid_calls(self):
        self.assertFalse(research_budget.is_paid_allowed(None))
        self.assertFalse(research_budget.is_paid_allowed({}))
        self.assertFalse(research_budget.is_paid_allowed({"allow_paid": "true"}))
        self.assertTrue(research_budget.is_paid_allowed({"allow_paid": True}))

        paid_classifier = Mock(side_effect=AssertionError("Paid classifier must not be called when allow_paid is omitted"))
        with tempfile.TemporaryDirectory() as tmp:
            coord = Coordinator(Path(tmp), start_worker=False, intent_classifier=paid_classifier)
            try:
                cid = coord.create_conversation("unpaid-check")["id"]
                job = coord.submit(cid, "現在適合買美股科技股嗎？", research_api_key="sk-test-unused")
                self.assertNotEqual(job["routing"].get("source"), "pending")
                self.assertEqual(paid_classifier.call_count, 0)
            finally:
                coord.close()

    def test_two_concurrent_jobs_competing_for_last_budget_only_one_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "budget.sqlite3"
            t0 = datetime(2026, 12, 11, 2, 0, tzinfo=timezone.utc)  # HK 10:00
            first = research_budget.reserve_paid_call(
                db, job_id="job-0", stage="a1", requested_usd=4.0, job_limit_usd=5.0, now=t0
            )
            self.assertIsNotNone(first)
            research_budget.mark_call_in_flight(db, first["reservation_id"], now=t0)
            research_budget.settle_paid_call(db, first["reservation_id"], actual_usd=4.0, now=t0)

            def try_reserve(idx: int):
                return research_budget.reserve_paid_call(
                    db, job_id=f"job-{idx}", stage="a1", requested_usd=0.8, job_limit_usd=3.0, now=t0
                )

            with ThreadPoolExecutor(max_workers=2) as pool:
                r1, r2 = list(pool.map(try_reserve, [1, 2]))
            winners = [r for r in (r1, r2) if r is not None]
            self.assertEqual(len(winners), 1)

    def test_crash_unsubmitted_releases_inflight_counts_and_hk_midnight_resets(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "budget.sqlite3"
            t_night = datetime(2026, 12, 11, 15, 50, tzinfo=timezone.utc)  # HK 23:50
            r_unsub = research_budget.reserve_paid_call(
                db, job_id="j1", stage="a1", requested_usd=2.0, job_limit_usd=3.0, lease_seconds=60, now=t_night
            )
            r_flight = research_budget.reserve_paid_call(
                db, job_id="j2", stage="a1", requested_usd=2.5, job_limit_usd=3.0, lease_seconds=60, now=t_night
            )
            self.assertIsNotNone(r_unsub)
            self.assertIsNotNone(r_flight)
            research_budget.mark_call_in_flight(db, r_flight["reservation_id"], now=t_night)

            t_expired = t_night + timedelta(minutes=2)
            with closing(sqlite3.connect(db)) as con:
                with con:
                    research_budget.sweep_expired_leases(con, now=t_expired)
                    stat = research_budget.daily_budget_status(con, now=t_expired)
            self.assertAlmostEqual(stat["settled_usd"], 2.5)
            self.assertAlmostEqual(stat["conservative_estimated_usd"], 2.5)
            self.assertAlmostEqual(stat["available_usd"], 2.5)

            t_next_day = datetime(2026, 12, 11, 16, 5, tzinfo=timezone.utc)  # HK 2026-12-12 00:05
            with closing(sqlite3.connect(db)) as con:
                stat_next = research_budget.daily_budget_status(con, now=t_next_day)
            self.assertEqual(stat_next["hk_date"], "2026-12-12")
            self.assertAlmostEqual(stat_next["available_usd"], 5.0)

    def test_retry_attempt_accumulates_under_same_job_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "budget.sqlite3"
            t0 = datetime(2026, 12, 11, 2, 0, tzinfo=timezone.utc)
            r1 = research_budget.reserve_paid_call(
                db, job_id="job-retry", stage="a1", requested_usd=1.0, job_limit_usd=1.5, now=t0
            )
            research_budget.mark_call_in_flight(db, r1["reservation_id"], now=t0)
            research_budget.settle_paid_call(db, r1["reservation_id"], actual_usd=None, conservative_estimate=True, now=t0)
            # Second attempt for 1.0 exceeds job_limit_usd=1.5 (1.0 already conservatively counted)
            r2 = research_budget.reserve_paid_call(
                db, job_id="job-retry", stage="a1", requested_usd=1.0, job_limit_usd=1.5, now=t0
            )
            self.assertIsNone(r2)
            # Smaller retry within remaining 0.5 succeeds and increments attempt counter
            r3 = research_budget.reserve_paid_call(
                db, job_id="job-retry", stage="a1", requested_usd=0.4, job_limit_usd=1.5, now=t0
            )
            self.assertIsNotNone(r3)
            self.assertEqual(r3["attempt"], 2)

    def test_real_broker_blocked_with_zero_sdk_calls_while_simulate_still_works(self):
        fake_api = MagicMock()
        old = os.environ.pop("WINTER_ALLOW_REAL", None)
        try:
            real_client = FutuOrderClient(
                SimpleNamespace(futu_host="127.0.0.1", futu_port=11111), env="REAL", acc_id=202, api=fake_api
            )
            req = OrderRequest(code="US.AAPL", side="BUY", qty=1, order_type="LIMIT", price=200.0)
            with self.assertRaises(OrderError):
                real_client.place_order(req, submit=True, confirm_real=True)
            with self.assertRaises(OrderError):
                real_client.cancel_order("987654321", submit=True, confirm_real=True)
            with self.assertRaises(OrderError):
                real_client.accounts()
            self.assertEqual(fake_api.OpenSecTradeContext.call_count, 0)

            # SIMULATE paper trading still passes normally
            sim_rows = pd.DataFrame([{
                "acc_id": 101, "trd_env": "SIMULATE", "trdmarket_auth": ["US"],
                "acc_status": "ACTIVE", "sim_acc_type": "STOCK_AND_OPTION",
            }])
            res_df = pd.DataFrame([{"order_id": "12345", "order_status": "SUBMITTING"}])
            ctx = SimpleNamespace(
                get_acc_list=Mock(return_value=(0, sim_rows)),
                place_order=Mock(return_value=(0, res_df)),
                close=Mock(),
            )
            sim_api = SimpleNamespace(
                RET_OK=0, OpenSecTradeContext=Mock(return_value=ctx),
                SecurityFirm=SimpleNamespace(FUTUSECURITIES="FUTUSECURITIES"),
                TrdEnv=SimpleNamespace(SIMULATE="SIMULATE", REAL="REAL"),
                TrdMarket=SimpleNamespace(US="US"), TrdSide=SimpleNamespace(BUY="BUY"),
                OrderType=SimpleNamespace(NORMAL="NORMAL", MARKET="MARKET"),
                TimeInForce=SimpleNamespace(DAY="DAY"), Session=SimpleNamespace(RTH="RTH"),
            )
            sim_client = FutuOrderClient(
                SimpleNamespace(futu_host="127.0.0.1", futu_port=11111), env="SIMULATE", acc_id=101, api=sim_api
            )
            out = sim_client.place_order(req, submit=True)
            self.assertEqual(out.order_id.tolist(), ["12345"])
            self.assertEqual(sim_api.OpenSecTradeContext.call_count, 1)
        finally:
            if old is not None:
                os.environ["WINTER_ALLOW_REAL"] = old


if __name__ == "__main__":
    unittest.main()
