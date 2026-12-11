"""Regression tests for market-date boundaries, replay and yield measurements."""
from datetime import date, datetime, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from early_winter import weekly_market_data as market


SPX, UST = (next(i for i in market.INSTRUMENTS if i.key == key) for key in ("SPX", "DGS2"))
FRIDAY = date(2025, 1, 17)


class WeeklyMarketDataTest(unittest.TestCase):
    def test_completed_week_waits_for_friday_close(self):
        self.assertEqual(market.latest_completed_week(datetime(2025, 1, 17, 23, 55, tzinfo=timezone.utc)), "2025-01-10")
        self.assertEqual(market.latest_completed_week(datetime(2025, 1, 18, 0, 5, tzinfo=timezone.utc)), "2025-01-17")
        with self.assertRaises(ValueError):
            market.collect_week("2025-01-16", allow_network=False)

    def test_dated_endpoints_and_unrecognised_missing_sessions(self):
        levels = {date(2025, 1, 10): 100, date(2025, 1, 16): 106, date(2025, 1, 20): 140}
        self.assertIsNone(market._observation(SPX, levels, FRIDAY, None, "archive"))
        levels[FRIDAY] = 105
        row = market._observation(SPX, levels, FRIDAY, None, "archive")
        self.assertEqual((row["change"], row["change_unit"]), (5, "%"))
        self.assertEqual(row["history"][-1], {"date": "2025-01-17", "value": 105})
        self.assertEqual(row["daily_levels"], [{"date": "2025-01-10", "value": 100},
                                               {"date": "2025-01-16", "value": 106},
                                               {"date": "2025-01-17", "value": 105}])
        good_friday = {date(2025, 4, 11): 100, date(2025, 4, 17): 105}
        row = market._observation(SPX, good_friday, date(2025, 4, 18), None, "archive")
        self.assertEqual(row["end_date"], "2025-04-17")

    def test_interest_rate_change_is_in_basis_points_even_across_zero(self):
        xml = b'<feed xmlns="x" xmlns:m="y" xmlns:d="z"><m:properties><d:NEW_DATE>2025-01-10T00:00:00</d:NEW_DATE><d:BC_2YEAR>-0.10</d:BC_2YEAR></m:properties><m:properties><d:NEW_DATE>2025-01-17T00:00:00</d:NEW_DATE><d:BC_2YEAR>0.25</d:BC_2YEAR></m:properties></feed>'
        levels = market._treasury_series(xml, UST.symbol)
        row = market._observation(UST, levels, FRIDAY, None, "archive")
        self.assertEqual((row["previous"], row["value"], row["change"], row["change_unit"]), (-.1, .25, 35, "bp"))
        self.assertIn("treasury.gov", row["source_url"])
        self.assertEqual(market._fred_series(b'observation_date,TEST\n2025-01-10,.\n2025-01-17,3.4\n', "TEST"),
                         {FRIDAY: 3.4})

    def test_yahoo_exchange_calendar_dates_and_instrument_identity(self):
        instrument = next(i for i in market.INSTRUMENTS if i.key == "HSI")
        stamp = int(datetime(2025, 1, 16, 20, tzinfo=timezone.utc).timestamp())
        block = {"meta": {"symbol": "^HSI", "exchangeTimezoneName": "Asia/Hong_Kong"},
                 "timestamp": [stamp], "indicators": {"quote": [{"close": [42]}]}}
        payload = {"chart": {"result": [block]}}
        self.assertEqual(market._yahoo_series(payload, instrument), {FRIDAY: 42})
        with self.assertRaises(ValueError):
            market._yahoo_series(payload, SPX)

    def test_real_yield_uses_real_curve_and_dated_benchmark_context(self):
        from early_winter.weekly_editor import _request
        from early_winter.weekly_research import build_weekly_report

        real = next(i for i in market.INSTRUMENTS if i.symbol == "DFII10")
        sector = next(i for i in market.INSTRUMENTS if i.symbol == "XLE")
        xml = b"""<feed><properties><NEW_DATE>2025-01-10</NEW_DATE><TC_10YEAR>2.63</TC_10YEAR></properties>
        <properties><NEW_DATE>2025-01-14</NEW_DATE><TC_10YEAR>2.78</TC_10YEAR></properties>
        <properties><NEW_DATE>2025-01-17</NEW_DATE><TC_10YEAR>2.91</TC_10YEAR></properties></feed>"""
        with patch.object(market, "_read_public", return_value=xml) as fetch:
            levels = market._fetch(real, FRIDAY, 2)
        self.assertIn("daily_treasury_real_yield_curve&", fetch.call_args.args[0])
        row = market._observation(real, levels, FRIDAY, None, "public_download")
        self.assertEqual((row["unit"], row["change_unit"], row["change"]), ("%", "bp", 28))
        row["daily_levels"].extend([{"date": "2025-01-20", "value": 999},
                                    {"date": "2025-01-11", "value": 999}])
        other = market._observation(sector, levels, FRIDAY, None, "local_archive")
        report = build_weekly_report({"week_end": FRIDAY.isoformat(), "observations": [row, other]})
        packet = json.loads(_request(report, "")[0][1]["content"])
        sent = {item["symbol"]: item for item in packet["evidence"]}
        self.assertEqual([p["date"] for p in sent["DFII10"]["daily_levels"]],
                         ["2025-01-10", "2025-01-14", "2025-01-17"])
        self.assertNotIn("daily_levels", sent["XLE"])

    def test_acquisition_fallback_cache_replay_and_explicit_gaps(self):
        levels = {date(2025, 1, 10): 100, FRIDAY: 103, date(2025, 1, 24): 130}
        with tempfile.TemporaryDirectory() as tmp, patch.object(market, "INSTRUMENTS", (SPX, UST)):
            options = {"archive_dir": Path(tmp)/"archive", "cache_dir": Path(tmp)/"cache"}

            def fetch(instrument, friday, timeout):
                if instrument == UST:
                    raise TimeoutError()
                return levels

            options["archive_dir"].mkdir()
            (options["archive_dir"] / "^GSPC.json").write_text("invalid json", encoding="utf-8")
            with patch.object(market, "_fetch", side_effect=fetch):
                first = market.collect_week(FRIDAY.isoformat(), **options)
            self.assertEqual(first["coverage"]["observed"], 1)
            self.assertIn("DGS2", first["gaps"][0])
            cache_file = options["cache_dir"] / FRIDAY.isoformat() / "SPX.json"
            self.assertNotIn("2025-01-24", json.loads(cache_file.read_text(encoding="utf-8"))["levels"])
            with patch.object(market, "_fetch", side_effect=AssertionError("offline replay issued network call")):
                replay = market.collect_week(FRIDAY.isoformat(), allow_network=False, **options)
            self.assertEqual(replay["observations"][0]["history"], first["observations"][0]["history"])
            self.assertEqual(replay["observations"][0]["acquisition"], "weekly_cache")
            self.assertFalse(replay["point_in_time_verified"])

    def test_friday_intraday_legacy_file_cannot_supply_a_final_close(self):
        levels = {date(2025, 1, 10): 100, FRIDAY: 103}
        with tempfile.TemporaryDirectory() as tmp, patch.object(market, "INSTRUMENTS", (SPX,)), \
                patch.object(market, "_legacy_series", return_value=(levels, "2025-01-17T16:30:00+00:00")):
            result = market.collect_week(FRIDAY.isoformat(), cache_dir=tmp, archive_dir=tmp, allow_network=False)
        self.assertFalse(result["observations"])
        self.assertEqual(len(result["gaps"]), 1)


if __name__ == "__main__":
    unittest.main()
