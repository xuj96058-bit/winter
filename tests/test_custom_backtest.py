import unittest
from datetime import date, timedelta
from unittest.mock import patch

from winter_agents import a1
from winter_agents.custom_backtest import run_custom_backtest


def sma(fast, slow, direction):
    return {"kind": "sma_cross", "fast": fast, "slow": slow, "direction": direction}


def macd(pivot, direction):
    return {"kind": "macd_divergence", "fast": 2, "slow": 4, "signal": 2, "pivot": pivot, "direction": direction}


def relative(op, threshold):
    return {"kind": "relative_return", "lookback": 1, "benchmark": "SPY", "op": op, "threshold_pp": threshold}


def spec(entry, exit_rule, **kwargs):
    return {"symbol": "XLK", "entry": entry, "exit": exit_rule, "target_pct": 50, "commission_bps": 10,
            "slippage_bps": 20, "frequency": "daily", **kwargs}


def market_days(count):
    days = []
    day = date(2025, 2, 3)
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day.isoformat())
        day += timedelta(days=1)
    return days


def replay(rules, closes, *, reference=None, cutoff=None, **source):
    days = market_days(len(closes))
    symbol = rules["symbol"]
    def history(ticker, as_of, language):
        prices = closes if ticker == symbol else (reference or [100] * len(days))
        bars = {day: {"date": day, "close": prices[i], "open": prices[max(0, i - 1)] + .25}
                for i, day in enumerate(days) if day <= as_of}
        return bars, {"symbol": ticker, "sha256": "fixture"}
    with patch("winter_agents.custom_backtest.a3._history", side_effect=history), \
            patch("winter_agents.strategy_rules.available_symbols", return_value=["XLK", "SPY"]):
        return run_custom_backtest(rules, as_of=cutoff or days[-1], draft_job_id="J-confirmed",
                                   output_language="en", **source)


def signal_dates(result):
    return [(signal["side"], signal["date"]) for signal in result["full"]["signals"]]


def fill_dates(result):
    return [(fill["side"], fill["executed_at"][:10]) for fill in result["full"]["fills"]]


class CustomBacktestTests(unittest.TestCase):
    sma_closes = [10, 10, 10, 12, 14, 13, 11, 9, 11, 13, 14, 12, 10, 9, 11, 15]
    macd_closes = [100, 101, 102, 101, 98, 90, 95, 96, 94, 92, 90, 89, 92, 96, 102,
                   110, 107, 105, 106, 108, 110, 111, 107, 104, 102, 101, 103, 104, 109, 111, 112]

    def test_sma_crosses_fill_next_open_with_confirmed_costs_and_pending_final_buy(self):
        days = market_days(len(self.sma_closes))
        rules = spec(sma(2, 3, "above"), sma(2, 3, "below"))
        result = replay(rules, self.sma_closes)
        expected = [("buy", 3), ("sell", 6), ("buy", 9), ("sell", 12), ("buy", 15)]
        self.assertEqual(signal_dates(result), [(side, days[i]) for side, i in expected])
        self.assertEqual(fill_dates(result), [(side, days[i + 1]) for side, i in expected[:-1]])
        self.assertEqual(result["full"]["pending_orders"][0]["cycle_id"], result["full"]["signals"][-1]["cycle_id"])
        self.assertEqual(result["full"]["holdings"], {})
        first = result["full"]["fills"][0]
        self.assertEqual(first["ticker"], "XLK")
        self.assertEqual(first["open"], 12.25)
        self.assertAlmostEqual(first["execution_price"], 12.25 * 1.002)
        self.assertAlmostEqual(first["commission"], first["gross"] * .001)
        self.assertAlmostEqual(first["cash_after"], 100000 - first["gross"] - first["commission"])
        exit_fill = result["full"]["fills"][1]
        self.assertAlmostEqual(exit_fill["execution_price"], exit_fill["open"] * .998)
        self.assertEqual(exit_fill["shares"], first["shares"])
        self.assertEqual(result["rule_hash"], a1._digest(rules))
        self.assertEqual(result["draft_job_id"], "J-confirmed")
        rules["entry"]["fast"] = 1
        self.assertEqual(result["rule_spec"]["entry"]["fast"], 2)
        changed = replay(spec(sma(2, 5, "above"), sma(2, 5, "below")), self.sma_closes)
        self.assertEqual(signal_dates(changed), [("buy", days[9]), ("sell", days[12]), ("buy", days[15])])
        self.assertNotEqual(changed["rule_hash"], result["rule_hash"])

    def test_report_revision_is_linked_to_result_independently_of_rule_hash(self):
        rules = spec(sma(2, 3, "above"), sma(2, 3, "below"))
        source = {"job_id": "research-3", "report_id": "report-2", "revision_id": "rev-1",
                  "as_of": market_days(len(self.sma_closes))[-1], "title": "XLK research"}
        direct = replay(rules, self.sma_closes)
        source["ideas"] = [{"instrument": "XLK"}]
        linked = replay(rules, self.sma_closes, source_report=source, report_basis="price_trend", report_idea=1)
        self.assertEqual((linked["report_job_id"], linked["report_id"], linked["report_revision_id"]),
                         ("research-3", "report-2", "rev-1"))
        self.assertEqual(linked["report_context"], source)
        self.assertEqual(linked["rule_hash"], direct["rule_hash"])
        self.assertEqual((linked["report_basis"], linked["report_idea"]), ("price_trend", 1))
        self.assertIn("price-trend proxy", linked["markdown"])
        self.assertEqual(linked["full"]["fills"], direct["full"]["fills"])
        self.assertNotEqual(linked["id"], direct["id"])
        self.assertNotIn("report_context", direct)
        source["revision_id"] = "later"
        self.assertEqual(linked["report_context"]["revision_id"], "rev-1")

    def test_macd_compares_histograms_at_price_pivots_and_waits_for_confirmation(self):
        days = market_days(len(self.macd_closes))
        rules = spec(macd(1, "bullish"), macd(1, "bearish"))
        result = replay(rules, self.macd_closes)
        self.assertEqual(signal_dates(result), [("buy", days[12]), ("sell", days[22]), ("buy", days[26])])
        self.assertEqual(fill_dates(result), [("buy", days[13]), ("sell", days[23]), ("buy", days[27])])
        first, second = [s["details"] for s in result["full"]["signals"][:2]]
        self.assertEqual((first["previous_pivot_date"], first["pivot_date"]), (days[5], days[11]))
        self.assertEqual((first["previous_pivot_close"], first["pivot_close"]), (90, 89))
        self.assertAlmostEqual(first["previous_histogram"], -.8575308642)
        self.assertAlmostEqual(first["histogram"], -.0475546590)
        self.assertEqual((second["previous_pivot_date"], second["pivot_date"]), (days[15], days[21]))
        self.assertEqual((second["previous_pivot_close"], second["pivot_close"]), (110, 111))
        self.assertLess(second["histogram"], second["previous_histogram"])
        self.assertEqual(result["full"]["holdings"]["XLK"]["last_price"], self.macd_closes[-1])
        self.assertAlmostEqual(result["full"]["cash"] + result["full"]["holdings"]["XLK"]["market_value"],
                               result["full"]["metrics"]["final_nav"])
        later = replay(spec(macd(2, "bullish"), macd(2, "bearish")), self.macd_closes)
        self.assertEqual(signal_dates(later), [("buy", days[13]), ("sell", days[23]), ("buy", days[27])])
        self.assertEqual(fill_dates(later), [("buy", days[14]), ("sell", days[24]), ("buy", days[28])])
        self.assertEqual(signal_dates(replay(rules, self.macd_closes, cutoff=days[11])), [])
        confirmed = replay(rules, self.macd_closes, cutoff=days[12])
        self.assertEqual(signal_dates(confirmed), [("buy", days[12])])
        self.assertEqual(fill_dates(confirmed), [])
        self.assertEqual(len(confirmed["full"]["pending_orders"]), 1)

    def test_price_minus_spy_in_percentage_points_and_strict_boundary(self):
        prices = [100, 100, 105, 110.25, 100, 107, 100, 108, 99, 100, 100, 110, 105]
        days = market_days(len(prices))
        strict = replay(spec(relative("gt", 5), relative("lte", 0)), prices)
        inclusive = replay(spec(relative("gte", 5), relative("lte", 0)), prices)
        any_outperformance = replay(spec(relative("gt", 0), relative("lte", 0)), prices)
        self.assertEqual(signal_dates(strict), [(side, days[i]) for side, i in
                         (("buy", 5), ("sell", 6), ("buy", 7), ("sell", 8), ("buy", 11), ("sell", 12))])
        self.assertEqual(fill_dates(strict)[0], ("buy", days[6]))
        self.assertEqual(signal_dates(inclusive)[0], ("buy", days[2]))
        self.assertEqual(inclusive["full"]["signals"][0]["details"]["excess_pp"], 5)
        self.assertIn(("buy", days[9]), signal_dates(any_outperformance))
        self.assertNotIn(("buy", days[9]), signal_dates(strict))
        all_cash = replay(spec(relative("gt", 30), relative("lte", 0)), prices)
        self.assertEqual(fill_dates(all_cash), [])
        self.assertEqual(all_cash["full"]["metrics"]["return_pct"], 0)
        tracks_spy = replay(spec(relative("gt", 0), relative("lte", 0)), prices, reference=prices)
        self.assertEqual(fill_dates(tracks_spy), [])

    def test_weekly_observes_only_completed_week_and_never_replays_midweek_cross(self):
        days = market_days(len(self.sma_closes))
        rules = spec(sma(2, 3, "above"), sma(2, 3, "below"), frequency="weekly")
        result = replay(rules, self.sma_closes)
        # Index 3 is Thursday, index 9 is the second Friday.
        self.assertEqual(signal_dates(result), [("buy", days[9])])
        self.assertEqual(fill_dates(result), [("buy", days[10])])
        self.assertEqual(result["full"]["signals"][0]["decision_at"][:10], "2025-02-15")
        self.assertEqual(signal_dates(replay(rules, self.sma_closes, cutoff=days[9])), [])

    def test_mixed_entry_and_exit_rules_can_be_changed_independently(self):
        days = market_days(len(self.sma_closes))
        entry = sma(2, 3, "above")
        active_exit = replay(spec(entry, relative("lte", -10)), self.sma_closes)
        self.assertEqual(signal_dates(active_exit), [(side, days[i]) for side, i in
                         (("buy", 3), ("sell", 6), ("buy", 9), ("sell", 11), ("buy", 15))])
        no_exit = replay(spec(entry, relative("lte", -50)), self.sma_closes)
        self.assertEqual(signal_dates(no_exit), [("buy", days[3])])
        self.assertEqual(fill_dates(no_exit), [("buy", days[4])])
        self.assertTrue(no_exit["full"]["holdings"]["XLK"]["shares"] > 0)

    def test_date_window_uses_prior_close_history_and_spy_is_tradable_itself(self):
        days = market_days(len(self.sma_closes))
        rules = spec(sma(2, 3, "above"), sma(2, 3, "below"), symbol="SPY", start_date=days[9], end_date=days[11])
        result = replay(rules, self.sma_closes)
        self.assertEqual((result["full"]["start"], result["full"]["end"]), (days[9], days[11]))
        self.assertEqual(fill_dates(result), [("buy", days[10])])
        self.assertEqual(set(result["full"]["holdings"]), {"SPY"})
        self.assertEqual(len(result["history_sources"]), 1)
        self.assertEqual(result["holdout"]["metrics"]["initial_cash"], 100000)

    def test_unsupported_field_or_inadequate_warmup_produces_no_result(self):
        invalid = spec(sma(2, 3, "above"), sma(2, 3, "below"), short_allowed=True)
        with self.assertRaises(ValueError):
            replay(invalid, self.sma_closes)
        with self.assertRaises(ValueError):
            replay(spec(sma(5, 20, "above"), sma(5, 20, "below")), self.sma_closes)


if __name__ == "__main__":
    unittest.main()
