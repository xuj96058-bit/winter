import json
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from winter_agents import a1, a3
from winter_agents.custom_backtest import run_custom_backtest
from winter_agents.rule_expression import (canonical_expression, describe_expression,
                                           evaluate_expression, expression_family_key, required_fields)


class ExpressionTests(unittest.TestCase):
    def setUp(self):
        self.days = [(date(2026, 1, 5) + timedelta(days=i)).isoformat() for i in range(5)]
        self.prices = {"close": [10, 11, 13, 12, 17], "open": [10, 10, 12, 13, 16],
                       "high": [11, 12, 14, 13, 17], "low": [9, 10, 12, 12, 15],
                       "volume": [10, 20, 80, 20, 200], "spy_close": [100] * 5}
        self.breakout = "close > lag(highest(high, 2), 1) and volume > 1.5 * lag(sma(volume, 2), 1)"

    def test_price_volume_breakout_includes_only_prior_window(self):
        warmup, hits = evaluate_expression(self.breakout, self.days, self.prices)
        self.assertEqual(warmup, 2)
        self.assertEqual(list(hits), [self.days[2], self.days[4]])
        evidence = hits[self.days[2]]
        self.assertEqual(evidence["operands"]["lag(highest(high, 2), 1)"], 12)
        self.assertEqual(evidence["operands"]["1.5 * lag(sma(volume, 2), 1)"], 22.5)
        self.assertIs(evidence["checks"][self.breakout], True)
        for n in range(1, 6):
            _, early = evaluate_expression(self.breakout, self.days[:n], {k: v[:n] for k, v in self.prices.items()})
            self.assertEqual(early, {d: v for d, v in hits.items() if d in self.days[:n]})
        _, raised = evaluate_expression(self.breakout.replace("1.5", "4"), self.days, self.prices)
        self.assertEqual(list(raised), [self.days[2]])

    def test_cross_weekday_previous_values_and_all_true(self):
        market = {**self.prices, "close": [10, 11, 11, 9, 13]}
        rule = "cross_above(close, 10) and weekday == 5"
        _, hits = evaluate_expression(rule, self.days, market)
        self.assertEqual(list(hits), self.days[4:])
        self.assertEqual(hits[self.days[-1]]["previous_operands"]["close"], 9)
        self.assertEqual(hits[self.days[-1]]["previous_date"], self.days[-2])
        repeat = "all_true(close >= 10 and not (open < 10), 2) or lag(cross_below(close, 10), 1)"
        _, hits = evaluate_expression(repeat, self.days, market)
        self.assertEqual(list(hits), [self.days[2], self.days[4]])
        self.assertIn("連續 2 個交易日", describe_expression(repeat))
        self.assertIn("consecutive", describe_expression(repeat, "en"))
        self.assertEqual(required_fields(rule), {"close", "weekday"})

    def test_typed_contract_rejects_new_fields_syntax_and_future_observations(self):
        for text in ("close", "1 < 2", "sector > 1", "next(close, 1) > 0", "lag(close, -1) > 0",
                     "highest(close, 0) > 10", "sma(close, close) > low", "close and low",
                     "sma(close < open, 4) > 0", "all_true(close, 3)", "volume ** 2 > 5",
                     "close.__class__ == 1", "1 < close < 14", "close > " + "8" * 500,
                     "close.__lt__(1)", "lag(close, 2, 1) > 1", "sma(close, 253) > low"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                canonical_expression(text)
        self.assertEqual(canonical_expression(" (close   > lag( high , 2 )) "), "close > lag(high, 2)")
        self.assertEqual(expression_family_key("close > lag(high, 2)"), expression_family_key("close > lag(high, 12)"))
        self.assertNotEqual(expression_family_key("close > lag(high, 2)"), expression_family_key("close < lag(high, 2)"))

    def test_invalid_bars_or_divisor_never_produce_spurious_results(self):
        for data in ({}, {"close": [3]}, {"close": [4] * 4 + [float("nan")]}):
            with self.assertRaises(ValueError):
                evaluate_expression("close > 1", self.days, data)
        with self.assertRaisesRegex(ValueError, self.days[0]):
            evaluate_expression("close / (open - open) > 0", self.days, self.prices)

    def test_near_high_guard_exact_boundary_and_previous_low_exit(self):
        columns = {"high": [100, 110, 110, 110, 110], "low": [100, 100, 100, 99, 98],
                   "close": [100, 109, 108.99, 100, 98.99]}
        ratio = "(high - close) / (high - low)"
        _, hits = evaluate_expression(f"high != low and {ratio} <= 0.1", self.days, columns)
        self.assertEqual(list(hits), [self.days[1]])
        _, exits = evaluate_expression("close < lag(low, 1)", self.days, columns)
        self.assertEqual(list(exits), [self.days[4]])
        _, guarded = evaluate_expression(f"high == low or not ({ratio} > 0.1)", self.days, columns)
        self.assertEqual(list(guarded), self.days[:2])
        self.assertNotIn(ratio, guarded[self.days[0]]["operands"])
        with self.assertRaisesRegex(ValueError, self.days[0]):
            evaluate_expression(f"high == low and {ratio} <= 0.1", self.days, columns)
        with self.assertRaisesRegex(ValueError, self.days[0]):
            evaluate_expression(f"{ratio} <= 0.1 or lag(close, 3) > 0", self.days, columns)

    def test_guarded_window_fault_surfaces_if_a_later_rule_needs_it(self):
        columns = {"high": [105, 100, 110, 110, 110], "low": [100, 100, 100, 100, 100],
                   "close": [104, 100, 109, 109, 109]}
        ratio = "(high - close) / (high - low)"
        guarded = f"high != low and lag(high, 1) != lag(low, 1) and sma({ratio}, 2) <= 0.1"
        _, hits = evaluate_expression(guarded, self.days, columns)
        self.assertEqual(list(hits), self.days[3:])
        with self.assertRaisesRegex(ValueError, self.days[1]):
            evaluate_expression(f"high != low and sma({ratio}, 2) <= 0.1", self.days, columns)

    def test_price_loader_accepts_extra_fields_only_when_requested(self):
        with TemporaryDirectory() as folder, patch.object(a1, "PRIVATE", Path(folder)):
            cache = Path(folder, "sector_price_cache")
            cache.mkdir()
            path = cache / "XLE.json"
            quotes = {k: v[:] for k, v in self.prices.items() if k != "spy_close"}
            chart = {"meta": {"symbol": "XLE", "dataGranularity": "1d"}, "indicators": {"quote": [quotes]},
                     "timestamp": [int(datetime.fromisoformat(d + "T16:00:00-05:00").timestamp()) for d in self.days]}
            path.write_text(json.dumps({"chart": {"result": [chart]}}), encoding="utf-8")
            original, meta = a3._history("XLE", self.days[-1])
            bars, same = a3._history("XLE", self.days[-1], extra_fields=("high", "low", "volume"))
            self.assertEqual(meta, same)
            self.assertNotIn("high", original[self.days[0]])
            self.assertEqual(bars[self.days[-1]]["volume"], 200)
            quotes["volume"][2] = None
            path.write_text(json.dumps({"chart": {"result": [chart]}}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, self.days[2]):
                a3._history("XLE", self.days[-1], extra_fields=("volume",))
            self.assertEqual(a3._history("XLE", self.days[-1])[0], original)

    def test_confirmed_expression_pair_and_mixed_exit_fill_on_next_open(self):
        calls = []
        def history(ticker, cutoff, language, *, extra_fields=()):
            calls.append((ticker, tuple(extra_fields)))
            series = self.prices if ticker == "XLE" else {"open": [100] * 5, "close": [100] * 5}
            return {d: {"date": d, **{k: series[k][i] for k in ("open", "close", *extra_fields)}}
                    for i, d in enumerate(self.days)}, {"symbol": ticker}
        def replay(exit_rule):
            spec = {"symbol": "XLE", "entry": {"kind": "expression", "expr": self.breakout},
                    "exit": exit_rule, "frequency": "daily", "target_pct": 20,
                    "commission_bps": 5, "slippage_bps": 5}
            with patch.object(a3, "_history", side_effect=history), \
                    patch("winter_agents.strategy_rules.available_symbols", return_value=["XLE", "SPY"]):
                return run_custom_backtest(spec, as_of=self.days[-1], draft_job_id="test-draft")["full"]
        for exit_rule in ({"kind": "expression", "expr": "low < lag(close, 1)"},
                          {"kind": "relative_return", "benchmark": "SPY", "lookback": 1, "op": "lt", "threshold_pp": 0}):
            full = replay(exit_rule)
            self.assertEqual([(s["date"], s["side"]) for s in full["signals"]],
                             [(self.days[2], "buy"), (self.days[3], "sell"), (self.days[4], "buy")])
            self.assertEqual([(s["executed_at"][:10], s["side"]) for s in full["fills"]],
                             [(self.days[3], "buy"), (self.days[4], "sell")])
            self.assertEqual(len(full["pending_orders"]), 1)
        self.assertEqual(calls, [("XLE", ("high", "low", "volume")), ("SPY", ()),
                                 ("XLE", ("high", "volume")), ("SPY", ())])
