"""Step 6 tests: PIT universe adds/drops/halts, revised FINRA filtering, 1x/2x/3x bootstrap, immutable forward ledger."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from unittest.mock import patch
from pathlib import Path
import sys
import tempfile
import unittest

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine/scripts"))

import step6_rebuild_pit_inputs as pit
import step6_compare_v04_bootstrap as boot
import step6_forward_ledger as ledger


class TestStep6BacktestAndForwardLedger(unittest.TestCase):
    def test_pit_universe_handles_addition_removal_halt_and_missing_price(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            mem = t / "sp500_membership.csv"
            mem.write_text(
                "code,start,end\n"
                "US.OLD,2026-01-01,2026-01-03\n"
                "US.NEW,2026-01-04,\n",
                encoding="utf-8",
            )
            halts = t / "halts.csv"
            halts.write_text("code,date\nUS.NEW,2026-01-05\n", encoding="utf-8")
            prices = pd.DataFrame([
                {"date": "2026-01-02", "code": "US.OLD", "close": 100.0},
                {"date": "2026-01-03", "code": "US.OLD", "close": 101.0},
                {"date": "2026-01-04", "code": "US.NEW", "close": 50.0},
                {"date": "2026-01-05", "code": "US.NEW", "close": 51.0},
                {"date": "2026-01-06", "code": "US.NEW", "close": 52.0},
            ])
            uni, stats = pit.build_daily_eligible_universe([mem], prices, halts_csv=halts)
            removed = pit.spot_check_member(uni, "US.OLD")
            added = pit.spot_check_member(uni, "US.NEW")
            self.assertEqual((removed["first_date"], removed["last_date"]), ("2026-01-02", "2026-01-03"))
            self.assertEqual((added["first_date"], added["last_date"]), ("2026-01-04", "2026-01-06"))
            # Halted on 2026-01-05 -> 2 eligible days out of 3
            self.assertEqual(added["eligible_days"], 2)
            self.assertEqual(stats["trading_days"], 5)

    def test_revised_finra_disabled_and_first_available_required(self):
        sig = pd.DataFrame({"date": ["2026-01-02"], "first_available_at": ["2026-01-02T14:00:00Z"],
                            "finra_margin_debt": [1.2], "finra_short_pit": [0.3], "momentum": [0.5]})
        cleaned, dropped = pit.filter_first_available_signals(sig, disable_revised_finra=True)
        self.assertEqual(dropped, ["finra_margin_debt"])
        self.assertNotIn("finra_margin_debt", cleaned.columns)
        self.assertIn("finra_short_pit", cleaned.columns)
        with self.assertRaises(ValueError):
            pit.filter_first_available_signals(pd.DataFrame({"date": ["2026-01-02"]}))

    def test_fair_comparison_1x_2x_3x_costs_and_paired_block_bootstrap(self):
        dates = pd.date_range("2025-01-02", periods=60, freq="B").strftime("%Y-%m-%d")
        rng = np.random.default_rng(7)
        base = rng.normal(0.001, 0.01, size=len(dates))
        v04 = pd.DataFrame({"date": dates, "gross_ret": base + 0.0005, "turnover": 0.10})
        half = pd.DataFrame({"date": dates, "gross_ret": 0.5 * base, "turnover": 0.02})
        report = boot.compare_cost_scenarios(v04, half, n_boot=200, seed=42)
        self.assertEqual(report["aligned_sessions"], 60)
        for mult in ("cost_1x", "cost_2x", "cost_3x"):
            scen = report["scenarios"][mult]
            self.assertEqual(scen["cost_meta"]["borrow_data_assumption"], "long_only_zero_borrow_assumed")
            self.assertEqual(set(scen["paired_bootstrap"]), {"block_5d", "block_10d", "block_20d"})
            self.assertIn("max_underwater_sessions", scen["v04_metrics"])

    @patch.object(ledger, "_now", return_value=datetime(2026, 12, 11, 20, tzinfo=timezone.utc))
    def test_freeze_immutability_and_append_only_corrections(self, clock):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            fp = ledger.freeze_strategy_version(
                t, version_id="v0.4-pit", strategy_spec={"name": "v0.4"},
                benchmark_spec={"name": "fixed_half"}, cost_spec={"bps": 10},
                eval_criteria={"min_months": 6}, git_commit="abc1234",
            )
            self.assertTrue(fp.is_file())
            with self.assertRaises(FileExistsError):
                ledger.freeze_strategy_version(
                    t, version_id="v0.4-pit", strategy_spec={}, benchmark_spec={},
                    cost_spec={}, eval_criteria={}, git_commit="abc1234",
                )
            log = t / "forward.jsonl"
            r1 = ledger.append_forward_decision(
                log, version_id="v0.4-pit", trading_date="2026-12-11",
                input_sha256="0" * 64, signal={"target_exposure": 0.5}, no_trade_reason="within_band",
            )
            r2 = ledger.append_forward_decision(
                log, version_id="v0.4-pit", trading_date="2026-12-11",
                input_sha256="1" * 64, signal={"target_exposure": 0.6},
                simulated_fills=[{"code": "US.QQQ", "qty": 10}], supersedes_record_id=r1["record_id"],
            )
            rows = ledger.read_forward_ledger(log)
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["record_id"], r1["record_id"])
            self.assertEqual(rows[1]["supersedes_record_id"], r1["record_id"])


if __name__ == "__main__":
    unittest.main()
