"""Single-symbol risk exits operate on executable fills, independently in each window."""
import unittest
from unittest.mock import patch

from tests.test_custom_backtest import market_days, relative, spec
from winter_agents.assistant_research import risk_review
from winter_agents.custom_backtest import run_custom_backtest
from winter_agents.strategy_rules import describe_condition, validate_spec


def formula(expr):
    return {"kind": "expression", "expr": expr}


def rules(**settings):
    values = dict(commission_bps=0, slippage_bps=0, target_pct=100, stop_loss_pct=5)
    values.update(settings)
    return spec(values.pop("entry", formula("close > 0")), values.pop("exit", {"kind": "risk_only"}), **values)


def bar(opened=100., high=None, low=None, close=None, **extra):
    close = opened if close is None else close
    return dict(open=opened, high=max(opened, close) if high is None else high,
                low=min(opened, close) if low is None else low, close=close, **extra)


class CustomRiskExits(unittest.TestCase):
    def setUp(self):
        self.days = market_days(12)
        self.bars = {key: {day: dict(date=day, **bar()) for day in self.days} for key in ("XLK", "SPY", "QQQ")}
        self.calls = []
        self.adjusted = set()
        self.enterContext(patch("winter_agents.strategy_rules.available_symbols", return_value=list(self.bars)))
        self.enterContext(patch("winter_agents.strategy_market.history", side_effect=self.history))

    def history(self, symbol, cutoff, language, *, extra_fields=(), start=None):
        self.calls.append((symbol, sorted(extra_fields)))
        rows = self.bars[symbol]
        return ({day: row for day, row in rows.items() if day <= cutoff},
                {"symbol": symbol, "sha256": "test", "adjusted": symbol in self.adjusted,
                 "available_through": max(rows)})

    def set_bar(self, index, *args, symbol="XLK", **kwargs):
        day = self.days[index]
        self.bars[symbol][day] = dict(date=day, **bar(*args, **kwargs))

    def replay(self, strategy=None, *, cutoff=None, **kwargs):
        return run_custom_backtest(strategy or rules(), as_of=cutoff or self.days[-1], draft_job_id="risk",
                                   **kwargs)

    def test_same_bar_priority_after_buy_slippage_and_accounting(self):
        self.set_bar(1, 100, 120, 90, 105)
        result = self.replay(rules(initial_cash=15000, commission_bps=10, slippage_bps=50, take_profit_pct=10))
        full = result["full"]
        buy, sell = full["fills"][:2]
        self.assertEqual(self.calls, [("XLK", ["high", "low"]), ("SPY", [])])
        self.assertAlmostEqual(buy["execution_price"], 100.5)
        self.assertEqual(sell["exit_reason"], "stop_loss")
        self.assertEqual(sell["time_precision"], "session")
        self.assertAlmostEqual(sell["reference_price"], 100.5 * .95)
        self.assertAlmostEqual(sell["execution_price"], 100.5 * .95 * .995)
        self.assertAlmostEqual(sell["slippage_cost"], sell["shares"] * sell["reference_price"] * .005)
        self.assertAlmostEqual(sell["commission"], sell["gross"] * .001)
        self.assertEqual(sell["shares"], buy["shares"])
        self.assertAlmostEqual(full["nav"][1]["strategy"], sell["gross"] - sell["commission"])
        self.assertEqual(risk_review(result, "en")["status"], "consistent")
        self.assertIn("止蝕 1", result["markdown"])
        self.assertIn("15,000", result["markdown"])
        for window in ("train", "holdout", "full"):
            self.assertEqual(result[window]["metrics"]["initial_cash"], 15000)
        for field in ("commission", "slippage_cost"):
            self.assertAlmostEqual(full["metrics"][field], sum(fill[field] for fill in full["fills"]))

    def test_gaps_are_decided_before_intraday_range_and_use_open(self):
        for opened, expected in ((80, "stop_loss"), (117, "take_profit")):
            with self.subTest(opened=opened):
                self.set_bar(2, opened, 130, 60, 90)
                fill = self.replay(rules(take_profit_pct=10))["full"]["fills"][1]
                self.assertTrue(fill["gap"])
                self.assertEqual(fill["exit_reason"], expected)
                self.assertEqual(fill["time_precision"], "open")
                self.assertEqual(fill["execution_price"], opened)

    def test_profit_at_exact_touch_rearms_only_after_next_entry(self):
        self.set_bar(1, high=110, low=96, close=102)
        self.set_bar(2, 105, high=116, low=105, close=106)
        result = self.replay(rules(take_profit_pct=10), output_language="en")
        fills = result["full"]["fills"]
        self.assertEqual([row["execution_price"] for row in fills[:4]], [100, 110, 105, 115.5])
        self.assertEqual(result["full"]["exit_reasons"], {"take_profit": 2})
        self.assertIn("Take profit 2", result["markdown"])
        self.assertEqual([order["cycle_id"] for order in result["full"]["orders"]],
                         [signal["cycle_id"] for signal in result["full"]["signals"]])

    def test_trailing_stop_uses_prior_completed_peak_and_tighter_floor(self):
        self.set_bar(1, 100, 120, 99, 118)
        self.set_bar(2, 116, 150, 105, 130)
        ruleset = rules(stop_loss_pct=10, trailing_stop_pct=10)
        fill = self.replay(ruleset)["full"]["fills"][1]
        self.assertEqual(fill["executed_at"][:10], self.days[2])
        self.assertEqual((fill["exit_reason"], fill["prior_high"], fill["execution_price"]),
                         ("trailing_stop", 120, 108))
        self.assertEqual(fill["armed_at"][:10], self.days[1])
        # Future bars never influence booked fills.
        self.set_bar(3, 1000)
        self.assertEqual(self.replay(ruleset, cutoff=self.days[2])["full"]["fills"][1], fill)

    def test_regular_exit_at_next_open_precedes_a_later_stop_touch(self):
        self.set_bar(1, 100, 104, 99, 103)
        self.set_bar(2, 101, 105, 80, 94)
        full = self.replay(rules(exit=formula("close > 102")))["full"]
        self.assertEqual(full["fills"][1]["exit_reason"], "signal")
        self.assertEqual(full["fills"][1]["execution_price"], 101)
        self.assertEqual(full["exit_reasons"], {"signal": 1})

    def test_holding_days_count_from_fill_even_on_a_weekly_strategy(self):
        self.set_bar(6, 101, 108, 99, 105)
        strategy = rules(frequency="weekly", max_holding_days=2)
        del strategy["stop_loss_pct"]
        full = self.replay(strategy)["full"]
        buy, sell = full["fills"][:2]
        self.assertEqual(buy["executed_at"][:10], self.days[5])
        self.assertEqual(sell["executed_at"][:10], self.days[6])
        self.assertEqual((sell["time_precision"], sell["execution_price"]), ("close", 105))
        self.assertEqual(sell["exit_reason"], "max_holding_days")
        self.assertEqual(sell["holding_days"], 2)
        self.assertEqual(self.calls[0], ("XLK", []))
        self.assertFalse(full["holdings"])

    def test_protective_exit_precedes_time_limit_preserves_dividends(self):
        self.set_bar(2, 90, 100, 85, 98, dividend=1.5)
        full = self.replay(rules(max_holding_days=2))["full"]
        self.assertEqual(full["fills"][1]["exit_reason"], "stop_loss")
        self.assertEqual(full["dividend_receivable"], full["fills"][0]["shares"] * 1.5)
        self.assertAlmostEqual(full["nav"][2]["strategy"], 91500.)

    def test_benchmark_selection_is_independent_of_spy_signal_and_adjusted_bars_labelled(self):
        self.set_bar(-1, 100, close=123, symbol="QQQ")
        self.adjusted.add("QQQ")
        result = self.replay(rules(benchmark="QQQ", split_date=self.days[4]))
        self.assertEqual([key for key, fields in self.calls], ["XLK", "QQQ"])
        self.assertAlmostEqual(result["full"]["benchmark_return_pct"], 23)
        self.assertEqual(result["full"]["protocol"]["price_basis"]["QQQ"], "adjusted")
        self.assertIn("不重複計入股息", result["markdown"])
        self.assertIn("QQQ 買入持有", result["markdown"])
        self.assertEqual(result["holdout"]["start"], self.days[4])
        self.assertEqual(result["train"]["end"], self.days[3])
        self.assertEqual(result["holdout"]["fills"][0]["executed_at"][:10], self.days[5])
        self.calls.clear()
        self.set_bar(1, close=103)
        self.set_bar(1, close=110, symbol="QQQ")
        result = self.replay(rules(benchmark="QQQ", entry=relative("gt", 1)))
        self.assertEqual([key for key, fields in self.calls], ["XLK", "QQQ", "SPY"])
        self.assertEqual(result["full"]["signals"][0]["date"], self.days[1])

    def test_reject_incomplete_ranges_and_missing_market_sessions(self):
        for args in ({"start_date": "2020-01-01"}, {"end_date": "2026-01-01"},
                     {"split_date": self.days[0]}, {"split_date": "2025-02-08"},
                     {"start_date": self.days[1], "entry": formula("close > sma(close, 4)")}):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.replay(rules(**args))
        with self.assertRaisesRegex(ValueError, "QQQ"):
            del self.bars["QQQ"][self.days[-1]]
            self.replay(rules(benchmark="QQQ", end_date=self.days[-1]))
        del self.bars["SPY"][self.days[3]]
        with self.assertRaisesRegex(ValueError, "SPY"):
            self.replay()

    def test_input_validation_and_configured_cash_override(self):
        for args in ({"initial_cash": 0}, {"initial_cash": float("inf")}, {"max_holding_days": True},
                     {"max_holding_days": 1.5}, {"stop_loss_pct": 100}, {"take_profit_pct": float("nan")},
                     {"trailing_stop_pct": -1}, {"benchmark": "NOTPRICED"}, {"split_date": "2025-02-30"},
                     {"entry": {"kind": "risk_only"}}):
            with self.subTest(args=args), self.assertRaises(ValueError):
                validate_spec(rules(**args))
        no_exit = rules()
        del no_exit["stop_loss_pct"]
        with self.assertRaises(ValueError):
            validate_spec(no_exit)
        self.assertIn("風控", describe_condition(no_exit["exit"]))
        full = self.replay(rules(initial_cash=1000), initial_cash=5000, full_only=True)["full"]
        self.assertEqual(full["metrics"]["initial_cash"], 5000)


if __name__ == "__main__":
    unittest.main()
