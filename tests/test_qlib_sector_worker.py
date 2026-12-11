"""Run with the Qlib worker interpreter; the normal Winter venv is independent."""
from datetime import date, timedelta
from importlib.util import find_spec
import unittest


@unittest.skipUnless(find_spec("qlib"), "requires the isolated Qlib environment")
class SectorWorkerTests(unittest.TestCase):
    def test_weekend_signals_open_prices_costs_and_dividend_entitlement(self):
        from winter_agents.qlib_portfolio_worker import SECTORS, run

        day = date(2025, 1, 6)
        dates = []
        while day <= date(2025, 2, 19):
            if day.weekday() < 5 and day != date(2025, 2, 17):
                dates.append(day.isoformat())
            day += timedelta(days=1)
        bars = {symbol: [{"date": d, "open": 100.0, "close": 100.0, "dividend": 0.0} for d in dates]
                for symbol in SECTORS}
        # First eligible decision is the Feb 7 close. The Feb 10 move cannot
        # affect that ranking, but must affect the next week's trade.
        for row in bars["XLY"]:
            if row["date"] >= "2025-02-10":
                row["close"] = 150.0
            if row["date"] > "2025-02-10":
                row["open"] = 150.0
        for row in bars["XLB"]:
            if row["date"] in {"2025-02-10", "2025-02-11"}:
                row["dividend"] = 1.50
        report = run({"bars": bars, "initial_cash": 100000, "commission_bps": 5, "slippage_bps": 5})
        first, second = report["rankings"]
        self.assertEqual((first["signal_date"], first["trade_date"]), ("2025-02-07", "2025-02-10"))
        self.assertEqual((second["signal_date"], second["trade_date"]), ("2025-02-14", "2025-02-18"))
        self.assertEqual(first["selected"], ["XLB", "XLC", "XLE"])
        self.assertEqual(second["selected"], ["XLY", "XLB", "XLC"])
        ranked = report["strategies"]["ranked_top3"]
        first_fill = ranked["fills"][0]
        expected_quantity = 100000 / (3 * 100 * 1.0005**2)
        self.assertAlmostEqual(first_fill["shares"], expected_quantity, places=8)
        self.assertAlmostEqual(first_fill["price"], 100.05)
        self.assertAlmostEqual(first_fill["commission"], expected_quantity * 100.05 * .0005)
        self.assertEqual(len(ranked["dividends"]), 1)
        self.assertEqual(ranked["dividends"][0]["date"], "2025-02-11")
        self.assertAlmostEqual(ranked["metrics"]["dividend_income"], expected_quantity * 1.5)
        hold = report["strategies"]["equal_hold"]
        self.assertEqual(len(hold["fills"]), 11)
        shares = 100000 / (11 * 100 * 1.0005**2)
        self.assertAlmostEqual(hold["metrics"]["ending_nav"], shares * (100 * 10 + 150 + 1.5))
        self.assertEqual(report["strategies"]["equal_weekly"]["metrics"]["rebalance_count"], 2)
