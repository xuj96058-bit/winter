"""Execution invariants: timing, capital, corporate actions, and prefix replay."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from early_winter.sector_backtest import BacktestConfig, simulate_portfolio, buy_and_hold_benchmark


ZERO = BacktestConfig(commission_bps=0, slippage_bps=0)


def bar(date, price=100, **kw):
    return {"date": date, "open": price, "close": price,
            "open_at": date + "T14:30:00Z", "close_at": date + "T21:00:00Z",
            **kw}


def decision(date, direction="overweight", ticker="XLK", ident=None, **kw):
    return {"cycle_id": ident or date + direction + ticker,
            "as_of": date + "T21:01:00Z", "status": "completed",
            "candidates": [{"proxy": ticker, "direction": direction}], **kw}


class SectorBacktestTests(unittest.TestCase):
    def test_after_close_order_uses_next_open_not_same_close(self):
        prices = {"XLK": [bar("2025-01-02", 100), bar("2025-01-03", 200, close=500)]}
        result = simulate_portfolio(prices, [decision("2025-01-02")], config=ZERO)
        self.assertEqual(result["trades"][0]["executed_at"], "2025-01-03T14:30:00+00:00")
        self.assertEqual(result["trades"][0]["shares"], 100)
        self.assertEqual(result["orders"][0]["target_dollars"], 20000)
        self.assertEqual(result["nav"], 130000)

    def test_decision_at_open_cannot_fill_that_open(self):
        prices = {"XLK": [bar("2025-01-02"), bar("2025-01-03")]}
        result = simulate_portfolio(prices, [decision("2025-01-02", as_of="2025-01-02T14:30:00Z")], config=ZERO)
        self.assertEqual(result["trades"][0]["executed_at"], "2025-01-03T14:30:00+00:00")

    def test_future_prices_do_not_change_snapshot_or_prior_orders(self):
        prices = {"XLK": [bar("2025-01-02"), bar("2025-01-03", 110), bar("2025-01-06", 120)]}
        changed = deepcopy(prices)
        changed["XLK"][-1].update(open=999999, close=1, dividend=999, split=100)
        cycles = [decision("2025-01-02"), decision("2025-01-03")]
        one = simulate_portfolio(prices, cycles, config=ZERO, as_of="2025-01-03T22:00:00Z")
        two = simulate_portfolio(changed, cycles, config=ZERO, as_of="2025-01-03T22:00:00Z")
        self.assertEqual(one, two)
        self.assertEqual(one["orders"][-1]["target_dollars"], 20000)

    def test_simultaneous_buys_proportional_and_no_negative_cash(self):
        tickers = ["XLK", "XLF", "XLV", "XLI", "XLE", "XLB"]
        prices = {t: [bar("2025-01-02"), bar("2025-01-03")] for t in tickers}
        cycle = decision("2025-01-02", candidates=[{"proxy": t, "direction": "overweight"} for t in tickers])
        result = simulate_portfolio(prices, [cycle])
        self.assertAlmostEqual(result["cash"], 0, places=7)
        self.assertEqual(len(result["trades"]), 6)
        self.assertEqual(len(set(round(t["shares"], 6) for t in result["trades"])), 1)
        self.assertAlmostEqual(result["nav"] + result["metrics"]["commission"] + result["metrics"]["slippage_cost"], 100000)

    def test_dividend_entitlement_precedes_fills_and_is_unspendable(self):
        prices = {"XLK": [bar("2025-01-02"), bar("2025-01-03", dividend=1),
                           bar("2025-01-06", 99, dividend=1)]}
        result = simulate_portfolio(prices, [decision("2025-01-02")], config=ZERO)
        self.assertEqual(result["dividends"][0]["amount"], 0)
        self.assertEqual(result["dividends"][1]["amount"], 200)
        self.assertEqual(result["cash"], 80000)
        self.assertEqual(result["dividend_receivable"], 200)
        self.assertEqual(result["nav"], 100000)

    def test_verified_pay_date_credits_cash_only_at_payment(self):
        prices = {"XLK": [bar("2025-01-02"), bar("2025-01-03"),
                           bar("2025-01-06", 99, dividend=1, pay_date="2025-01-08"),
                           bar("2025-01-08", 99)]}
        cycles = [decision("2025-01-02")]
        early = simulate_portfolio(prices, cycles, config=ZERO, as_of="2025-01-06T22:00:00Z")
        final = simulate_portfolio(prices, cycles, config=ZERO)
        self.assertEqual(early["cash"], 80000)
        self.assertEqual(final["cash"], 80200)
        self.assertEqual(final["dividend_receivable"], 0)

    def test_split_changes_shares_without_profit(self):
        prices = {"XLK": [bar("2025-01-02"), bar("2025-01-03"), bar("2025-01-06", 50, split=2)]}
        result = simulate_portfolio(prices, [decision("2025-01-02")], config=ZERO)
        self.assertEqual(result["holdings"]["XLK"]["shares"], 400)
        self.assertEqual(result["nav"], 100000)
        intraday = simulate_portfolio(prices, [decision("2025-01-02")], config=ZERO, as_of="2025-01-06T15:00:00Z")
        self.assertEqual(intraday["nav"], 100000)

    def test_observe_holds_underweight_closes_no_short(self):
        prices = {"XLK": [bar(d) for d in ("2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07")]}
        cycles = [decision("2025-01-02"), decision("2025-01-03", "observe"), decision("2025-01-06", "underweight")]
        result = simulate_portfolio(prices, cycles, config=ZERO)
        self.assertEqual([t["side"] for t in result["trades"]], ["buy", "sell"])
        self.assertEqual(result["holdings"], {})
        self.assertEqual(result["cash"], 100000)

    def test_observe_cancels_pending_order_and_conflicts_do_not_trade(self):
        prices = {"XLK": [bar("2025-01-02"), bar("2025-01-03")]}
        cycles = [decision("2025-01-02"), decision("2025-01-02", "observe", as_of="2025-01-02T22:00:00Z")]
        result = simulate_portfolio(prices, cycles, config=ZERO)
        self.assertEqual(result["orders"][0]["status"], "superseded")
        self.assertEqual(result["trades"], [])
        conflict = decision("2025-01-02", candidates=[{"proxy": "XLK", "direction": d} for d in ("overweight", "underweight")])
        self.assertEqual(simulate_portfolio(prices, [conflict], config=ZERO)["trades"], [])

    def test_duplicates_are_idempotent_but_changed_duplicate_rejected(self):
        prices = {"XLK": [bar("2025-01-02"), bar("2025-01-03")]}
        cycle = decision("2025-01-02")
        one = simulate_portfolio(prices, [cycle], config=ZERO)
        two = simulate_portfolio(prices, [cycle, {**cycle, "reused": True}], config=ZERO)
        self.assertEqual(one, two)
        bad = deepcopy(cycle)
        bad["candidates"][0]["direction"] = "underweight"
        with self.assertRaises(ValueError):
            simulate_portfolio(prices, [cycle, bad], config=ZERO)

    def test_max_drawdown_includes_initial_cash_and_costs(self):
        prices = {"SPY": [bar("2025-01-02", 100), bar("2025-01-03", 90)]}
        result = buy_and_hold_benchmark(prices)
        self.assertGreater(result["metrics"]["max_drawdown_pct"], 10)
        self.assertLess(result["nav"], 90000)

    def test_sells_execute_before_cash_constrained_buys(self):
        prices = {t: [bar(d) for d in ("2025-01-02", "2025-01-03", "2025-01-06")] for t in ("XLK", "XLF")}
        cfg = BacktestConfig(target_weight=1, commission_bps=0, slippage_bps=0)
        cycle = decision("2025-01-03", candidates=[{"proxy": "XLK", "direction": "underweight"}, {"proxy": "XLF", "direction": "overweight"}])
        result = simulate_portfolio(prices, [decision("2025-01-02"), cycle], config=cfg)
        self.assertEqual([t["side"] for t in result["trades"]], ["buy", "sell", "buy"])
        self.assertEqual(result["holdings"]["XLF"]["shares"], 1000)


if __name__ == "__main__":
    unittest.main()
