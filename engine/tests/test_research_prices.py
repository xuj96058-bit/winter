"""No-lookahead and same-session checks for adjusted-price observations."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from early_winter.research_prices import evaluate_price_windows


def row(day, close, available=None):
    return {"date": day, "close": close, "available_at": available or day + "T21:00:00Z"}


def prices():
    # January 15 was a US market holiday; the provided calendar skips it.
    dates = ["2024-01-05", "2024-01-08", "2024-01-09", "2024-01-10", "2024-01-12", "2024-01-16", "2024-01-17", "2024-01-29"]
    stock = [row(d, p) for d, p in zip(dates, [90, 100, 120, 90, 105, 110, 115, 130])]
    benchmark = [row(d, p) for d, p in zip(dates, [195, 200, 204, 202, 208, 210, 212, 220])]
    sector = [row(d, p) for d, p in zip(dates, [48, 50, 52, 49, 52, 55, 56, 60])]
    return stock, benchmark, sector


class PriceWindowTests(unittest.TestCase):
    def run_window(self, series=None, **changes):
        args = {"publication_date": "2024-01-05", "as_of": "2024-02-01T00:00:00Z", "windows": (7, 21)}
        args.update(changes)
        return evaluate_price_windows(*(series or prices()), **args)

    def test_anchor_strictly_after_publication_and_calendar_from_anchor(self):
        result = self.run_window()
        self.assertEqual(result["anchor_date"], "2024-01-08")
        first = result["windows"][0]
        self.assertEqual(first["target_date"], "2024-01-15")
        self.assertEqual(first["end_date"], "2024-01-16")
        self.assertEqual(first["stock_return_pct"], 10)
        self.assertEqual(first["benchmark_return_pct"], 5)
        self.assertEqual(first["sector_return_pct"], 10)
        self.assertEqual(first["excess_benchmark_pp"], 5)
        self.assertEqual(first["excess_sector_pp"], 0)
        self.assertEqual(first["max_drawdown_pct"], -25)
        self.assertEqual(first["max_close_return_pct"], 20)
        self.assertEqual(first["min_close_return_pct"], -10)
        self.assertEqual(result["status"], "final")

    def test_weekend_target_moves_forward_to_common_session(self):
        result = self.run_window(windows=(5,))
        self.assertEqual(result["windows"][0]["target_date"], "2024-01-13")
        self.assertEqual(result["windows"][0]["end_date"], "2024-01-16")

    def test_missing_benchmark_date_never_joins_previous_close(self):
        stock, benchmark, sector = prices()
        benchmark = [r for r in benchmark if r["date"] != "2024-01-16"]
        result = self.run_window((stock, benchmark, sector), windows=(7,))
        first = result["windows"][0]
        self.assertEqual(first["end_date"], "2024-01-17")
        self.assertEqual(first["stock_return_pct"], 15)
        self.assertEqual(first["benchmark_return_pct"], 6)
        pending = self.run_window((stock, benchmark, sector), windows=(7,), as_of="2024-01-16T23:00:00Z")
        self.assertEqual(pending["windows"][0]["status"], "pending")
        self.assertIsNone(pending["windows"][0]["stock_return_pct"])

    def test_end_of_day_and_dst_floor_blocks_midday_daily_price(self):
        series = [[row("2024-03-08", p), row("2024-03-11", p + 1, "2024-03-11T00:00:00Z"),
                   row("2024-03-12", p + 2, "2024-03-12T00:00:00Z")] for p in [100, 200, 50]]
        before = self.run_window(series, publication_date="2024-03-08", windows=(1,), as_of="2024-03-12T19:59:59Z")
        self.assertEqual(before["status"], "pending")
        at_close = self.run_window(series, publication_date="2024-03-08", windows=(1,), as_of="2024-03-12T20:00:00Z")
        self.assertEqual(at_close["status"], "final")

    def test_late_availability_is_not_skipped_for_later_observation(self):
        series = prices()
        series[0][5]["available_at"] = "2024-02-10T00:00:00Z"
        result = self.run_window(series, windows=(7,))
        self.assertEqual(result["windows"][0]["end_date"], "2024-01-16")
        self.assertEqual(result["status"], "pending")

    def test_missing_interior_availability_prevents_incomplete_drawdown(self):
        series = prices()
        series[0][3]["available_at"] = "2024-02-10T00:00:00Z"
        result = self.run_window(series, windows=(7,))
        self.assertEqual(result["status"], "pending")

    def test_future_anchor_not_exposed_and_no_common_data_pending(self):
        before_anchor = self.run_window(as_of="2024-01-08T20:59:59Z")
        self.assertEqual(before_anchor["status"], "pending")
        self.assertIsNone(before_anchor["anchor"])
        empty = self.run_window(([], [], []))
        self.assertEqual(empty["status"], "pending")
        self.assertIsNone(empty["anchor_date"])

    def test_partial_windows_maturity_and_no_future_endpoint_guess(self):
        result = self.run_window(windows=(7, 21, 90, 180), as_of="2024-01-20T00:00:00Z")
        self.assertEqual(result["status"], "partial")
        self.assertEqual([r["status"] for r in result["windows"]], ["final", "pending", "pending", "pending"])
        self.assertIsNone(result["windows"][2]["end_date"])

    def test_hash_is_deterministic_and_detects_data_changes(self):
        series = prices()
        original = deepcopy(series)
        first = self.run_window(series)
        second = self.run_window(tuple(list(reversed(rows)) for rows in series))
        self.assertEqual(first["raw_data_hash"], second["raw_data_hash"])
        self.assertEqual(first["windows"][0]["used_data_hash"], second["windows"][0]["used_data_hash"])
        self.assertEqual(series, original)
        series[0][5]["close"] += 1
        third = self.run_window(series)
        self.assertNotEqual(first["raw_data_hash"], third["raw_data_hash"])
        self.assertNotEqual(first["windows"][0]["used_data_hash"], third["windows"][0]["used_data_hash"])

    def test_conflicting_duplicate_and_bad_prices_rejected(self):
        series = prices()
        series[0].append(row("2024-01-08", 999))
        with self.assertRaises(ValueError):
            self.run_window(series)
        for value in (0, -1, True, float("nan"), float("inf"), "100"):
            series = prices()
            series[0][0]["close"] = value
            with self.assertRaises(ValueError):
                self.run_window(series)

    def test_invalid_timezone_and_window_definition_rejected(self):
        with self.assertRaises(ValueError):
            self.run_window(as_of="2024-01-20T00:00:00")
        for windows in ((0,), (-1,), (True,), (7, 7), (1.5,), ()):
            with self.assertRaises(ValueError):
                self.run_window(windows=windows)
        series = prices()
        series[0][0]["date"] = "2024-01-06"
        with self.assertRaises(ValueError):
            self.run_window(series)


if __name__ == "__main__":
    unittest.main()
