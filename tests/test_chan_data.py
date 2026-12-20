"""Offline checks for the intraday adapter. Never read live stores or call providers."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd

from winter_agents import chan_data as data


def bars(date="2025-01-02", minutes=5, n=78, symbol="MSFT"):
    times = pd.date_range(date + " 09:30", periods=n, freq=f"{minutes}min")
    return pd.DataFrame(dict(symbol=symbol, timestamp=times, open=100, high=105, low=99, close=101, volume=10))


def read(*frames, symbol="MSFT"):
    return data.from_csv(pd.concat(frames).to_csv(index=False).encode("utf-8-sig"), symbol)


class ChanDataTests(unittest.TestCase):
    def test_timezone_holiday_dst_and_half_day(self):
        full = bars("2025-07-02")
        half = bars("2025-07-03")
        closed = bars("2025-07-04")
        out = read(full, half, closed)
        self.assertEqual(len(out), 78 + 42)
        self.assertEqual(out.index[-1].strftime("%H:%M %z"), "12:55 -0400")
        self.assertEqual(str(out.index.tz), "America/New_York")
        self.assertEqual(out.attrs["sessions"], 2)
        self.assertIn("CSV", out.attrs["source"])
        self.assertTrue(out.attrs["warnings"])
        mixed = pd.concat([bars("2025-03-07"), bars("2025-03-10")], ignore_index=True)
        mixed.timestamp = mixed.timestamp.dt.tz_localize("America/New_York")
        expected = read(mixed)
        mixed.timestamp = mixed.timestamp.dt.tz_convert("UTC")
        pd.testing.assert_frame_equal(read(mixed), expected)
        self.assertEqual(len(expected), 156)
        self.assertNotEqual(expected.index[0].utcoffset(), expected.index[-1].utcoffset())

    def test_aggregate_only_complete_minutes(self):
        one = bars(minutes=1, n=390)
        one.loc[0, "open"] = 103
        one.loc[2, "high"] = 110
        one.loc[3, "low"] = 96
        one.loc[4, "close"] = 104
        frame = read(one)
        self.assertEqual(frame.iloc[0].tolist(), [103, 110, 96, 104, 50])
        self.assertEqual(len(frame), 78)
        self.assertEqual(frame.index[0].strftime("%H:%M"), "09:30")
        with self.assertRaises(ValueError):
            read(one.drop(2))
        later = bars("2025-01-03", minutes=1, n=390)
        self.assertEqual(len(read(one.drop(2), later)), 78)

    def test_longest_contiguous_block_and_recent_tie(self):
        out = read(bars("2025-01-02"), bars("2025-01-06"), bars("2025-01-07"))
        self.assertEqual(out.attrs["sessions"], 2)
        self.assertEqual(str(out.index[0].date()), "2025-01-06")
        self.assertTrue(any("未補值" in s for s in out.attrs["warnings"]))
        out = read(bars("2025-01-02"), bars("2025-01-03").drop(12), bars("2025-01-06"))
        self.assertEqual(len(out), 78)
        self.assertEqual(str(out.index[0].date()), "2025-01-06")

    def test_reject_wrong_symbol_bad_prices_times_and_frequencies(self):
        good = bars()
        self.assertEqual(data.CSV_TEMPLATE.decode().strip(), ",".join(good.columns))
        for item in (good.iloc[::-1], good.drop(columns="volume"), good.iloc[::3], bars(minutes=15, n=26),
                     good.assign(low=102), good.assign(open=0), good.assign(high=99), good.assign(volume=-1),
                     good.assign(low="NaN"), good.assign(close="inf"), good.assign(timestamp="2025-03-09T02:30"),
                     good.assign(timestamp="2025-02-31T14:30"), good.assign(symbol="AAPL"),
                     pd.concat([good, good.tail(1)]), good.assign(timestamp=good.timestamp + pd.Timedelta(seconds=1)),
                     good.assign(timestamp=good.timestamp + pd.Timedelta(minutes=5))):
            with self.subTest(shape=item.shape), self.assertRaises(ValueError):
                read(item)
        for raw in (b"", b"bad\x00csv", data.CSV_TEMPLATE + b"\n", b"\xff", b"!" * (data._LIMIT+1)):
            with self.assertRaises(ValueError):
                data.from_csv(raw, "MSFT")
        mixed = bars()
        mixed.loc[1, "symbol"] = "AAPL"
        with self.assertRaises(ValueError):
            read(mixed)

    def test_untrusted_symbols_and_snapshot(self):
        for s in ("", "00700.HK", "../ON", "US.ON.parquet", None):
            with self.assertRaises(ValueError):
                data.load(s)
        with tempfile.TemporaryDirectory() as temp, patch.object(data, "_DATA", Path(temp)):
            (Path(temp) / "manifest.json").write_bytes(b"{}")
            with self.assertRaisesRegex(ValueError, "校驗"):
                data.load("ON")

    @unittest.skipUnless((data._DATA / "intraday/kline/US_ON.parquet").is_file(), "Optional NDXBots snapshot")
    def test_native_end_label_shift_no_splicing(self):
        out = data.load("US.ON")
        self.assertIn("ON", data.catalog())
        self.assertNotIn("QQQ", data.catalog())
        self.assertEqual(len(out), 46*78)
        self.assertEqual(str(out.index[0]), "2025-01-24 09:30:00-05:00")
        self.assertEqual(str(out.index[-1]), "2025-03-31 15:55:00-04:00")

    @unittest.skipUnless((data.etf.SNAPSHOT / "manifest.json").is_file(), "Optional sector ETF snapshot")
    def test_etf_start_labels_and_zero_volume_warning(self):
        out = data.load("XLF")
        self.assertEqual(len(out), 1560)
        self.assertEqual(out.index[0].strftime("%H:%M"), "09:30")
        self.assertTrue(any("零成交量" in w for w in out.attrs["warnings"]))
