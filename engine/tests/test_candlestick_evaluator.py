from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from memory_training import candlestick_evaluator as module
from test_candlestick_strategy import bars, candle, spec


class CandlestickEvaluatorTests(unittest.TestCase):
    def test_next_open_gap_price_fees_and_account_conservation(self):
        frame = bars(); candle(frame, 70, 94, 94.6, 92.5, 94.5)
        candle(frame, 71, 100, 101, 99, 100)
        candle(frame, 72, 99, 100, 79, 80)
        candle(frame, 73, 78, 81, 77, 80)
        run = module.run_backtest(frame, spec(), frame.index[65], frame.index[100])
        buy, sell = run["fills"].iloc[0], run["fills"].iloc[1]
        self.assertEqual(buy.signal_date, frame.index[70])
        self.assertEqual(buy.date, frame.index[71])
        self.assertEqual(buy.price, 100)
        self.assertEqual(sell.price, 78)
        self.assertEqual(sell.reason, "close_stop_loss")
        self.assertEqual(sell.signal_date, frame.index[72])
        self.assertEqual(sell.date, frame.index[73])
        quantity = 10000 / 100.1
        self.assertAlmostEqual(buy.quantity, quantity)
        self.assertAlmostEqual(buy.cost, quantity * 100 * .001)
        self.assertAlmostEqual(run["trades"].iloc[0].pnl, quantity * (78 - 100) - quantity * (100 + 78) * .001)
        self.assertAlmostEqual(run["curve"].iloc[-1].equity, 20000 + run["trades"].pnl.sum())
        self.assertTrue((run["curve"].cash >= -1e-7).all())

    def test_confirmation_cannot_fill_at_confirmation_close(self):
        frame = bars(); candle(frame, 70, 94, 94.6, 92.5, 94.5)
        candle(frame, 71, 95, 96, 94.8, 95.5); candle(frame, 72, 99, 100, 98, 99.5)
        chosen = spec(); chosen["confirmation"] = "next_close_above_high"
        run = module.run_backtest(frame, chosen, frame.index[65], frame.index[100])
        buy = run["fills"].iloc[0]
        self.assertEqual(buy.signal_date, frame.index[71])
        self.assertEqual(buy.date, frame.index[72])
        self.assertEqual(buy.price, 99)

    def test_last_close_signal_is_pending_and_not_an_invented_fill(self):
        frame = bars(); candle(frame, 100, 94, 94.6, 92.5, 94.5)
        run = module.run_backtest(frame, spec(), frame.index[65], frame.index[100])
        self.assertEqual(len(run["fills"]), 0)
        self.assertEqual(run["metrics"]["terminal_pending_orders"], 1)
        self.assertEqual(run["metrics"]["ending_equity"], 20000)

    def test_prefix_account_and_fills_are_unchanged_by_future_prices(self):
        frame = bars(); candle(frame, 70, 94, 94.6, 92.5, 94.5)
        changed = frame.copy(); changed.loc[changed.index[90]:, ["open", "high", "low", "close"]] *= 1.5
        run_a = module.run_backtest(frame, spec(), frame.index[65], frame.index[119])
        run_b = module.run_backtest(changed, spec(), changed.index[65], changed.index[119])
        for name in ("curve", "fills", "signals"):
            a = run_a[name].loc[run_a[name].date < frame.index[90]].reset_index(drop=True)
            b = run_b[name].loc[run_b[name].date < frame.index[90]].reset_index(drop=True)
            pd.testing.assert_frame_equal(a, b)

    def test_baseline_uses_same_start_open_cost_and_preserves_terminal_holding(self):
        frame = bars()
        run = module.run_backtest(frame, spec(), frame.index[65], frame.index[100], mode="buy_and_hold", fraction=1.)
        self.assertEqual(run["fills"].iloc[0].date, frame.index[65])
        self.assertEqual(run["fills"].iloc[0].signal_date, frame.index[64])
        expected = 20000 / (frame.open.iloc[65] * 1.001) * frame.close.iloc[100]
        self.assertAlmostEqual(run["metrics"]["ending_equity"], expected)
        self.assertTrue(run["metrics"]["open_position"])
        self.assertEqual(run["metrics"]["closed_trades"], 0)
        cash = module.run_backtest(frame, spec(), frame.index[65], frame.index[100], mode="cash")
        self.assertEqual(cash["metrics"]["total_return"], 0)
        self.assertEqual(cash["metrics"]["sharpe"], 0)

    def test_warmup_bad_boundaries_and_invalid_cost_reject(self):
        frame = bars()
        for start, end, kwargs in ((frame.index[20], frame.index[100], {}),
                                    (frame.index[65], "2021-01-01", {}),
                                    (frame.index[65], frame.index[100], {"cost_bps": float("nan")})):
            with self.subTest(start=start, end=end), self.assertRaises(ValueError):
                module.run_backtest(frame, spec(), start, end, **kwargs)

    def fixture_evaluator(self, location):
        evaluator = module.CandlestickEvaluator(ROOT, location)
        evaluator.bars = bars()
        candle(evaluator.bars, 70, 94, 94.6, 92.5, 94.5)
        evaluator.start = str(evaluator.bars.index[65].date())
        evaluator.split = str(evaluator.bars.index[90].date())
        evaluator.end = str(evaluator.bars.index[119].date())
        evaluator.periods = {"development": (evaluator.start, str(evaluator.bars.index[89].date())),
                             "later_history": (evaluator.split, evaluator.end)}
        evaluator.protocol = {"version": module.VERSION, "fixture": True}
        evaluator.hashes = {}
        evaluator._prepared = True
        return evaluator

    def test_artifacts_baselines_ablation_cache_and_temporal_split(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as folder:
            evaluator = self.fixture_evaluator(Path(folder))
            result = evaluator.evaluate_strategy(spec(), "first")
            directory = Path(result["artifact_dir"])
            self.assertTrue((directory / "primary/curve.csv").is_file())
            self.assertTrue((directory / "primary/fills.csv").is_file())
            self.assertIn("matched_fraction_buy_and_hold", result["baselines"])
            self.assertEqual(result["periods"]["later_history"]["initial_cash"], 20000)
            self.assertEqual(result["periods"]["later_history"]["entry_count"], 0)
            self.assertEqual(result["diagnostics"]["ablations"][0]["id"], "without_trend")
            with patch.object(evaluator, "_run", side_effect=AssertionError("must use sealed cache")):
                cached = evaluator.evaluate_strategy(spec(), "first")
                self.assertTrue(cached["cache_hit"])
                self.assertEqual(cached["metrics"], result["metrics"])
            changed = spec(); changed["position_fraction"] = 1.
            with self.assertRaisesRegex(ValueError, "identity"):
                evaluator.evaluate_strategy(changed, "first")
            (directory / "primary/fills.csv").write_text("tampered", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "artifact changed"):
                evaluator.evaluate_strategy(spec(), "first")

    def test_unsafe_output_candidate_and_changed_inputs_reject(self):
        with self.assertRaises(ValueError):
            module.CandlestickEvaluator(ROOT, ROOT / "data/new")
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as folder:
            evaluator = self.fixture_evaluator(Path(folder))
            for candidate in ("../escape", "CON", "a/b", ""):
                with self.subTest(candidate=candidate), self.assertRaises(ValueError):
                    evaluator.evaluate_strategy(spec(), candidate)
            tracked = Path(folder) / "data.txt"; tracked.write_text("first")
            evaluator.hashes[str(tracked)] = module._sha(tracked)
            tracked.write_text("changed")
            with self.assertRaisesRegex(ValueError, "changed"):
                evaluator.evaluate_strategy(spec(), "changed-input")

    def test_preflight_is_read_only_copies_provenance_and_checks_resumed_inputs(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as folder:
            output = Path(folder) / "not-created"
            evaluator = self.fixture_evaluator(output)
            checked = evaluator.preflight()
            self.assertFalse(output.exists())
            self.assertEqual(checked["fingerprint"], module._digest(evaluator.protocol))
            checked["protocol"]["fixture"] = False
            self.assertTrue(evaluator.protocol["fixture"])
            tracked = Path(folder) / "source.txt"; tracked.write_text("frozen")
            evaluator.hashes[str(tracked)] = module._sha(tracked)
            tracked.unlink()
            with self.assertRaisesRegex(ValueError, "changed"):
                evaluator.preflight()
            self.assertFalse(output.exists())

    def test_missing_data_preflight_rejects_before_a_model_can_run(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as folder:
            workspace = Path(folder)
            evaluator = module.CandlestickEvaluator(workspace, workspace / "experiments")
            requested = []
            def workflow():
                evaluator.preflight()
                requested.append("paid-model-request")
            with self.assertRaisesRegex(ValueError, "Missing frozen"):
                workflow()
            self.assertEqual(requested, [])
            self.assertFalse((workspace / "experiments").exists())


if __name__ == "__main__":
    unittest.main()
