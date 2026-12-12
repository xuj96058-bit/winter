"""Verify the K5 supplementation rules with distinct prices in each archive."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pandas as pd

from engine.scripts.step6_supplement_intraday import supplement


class IntradayArchiveTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.source, self.extra, self.raw, self.target = (root / p for p in ("base", "extra", "raw", "result"))
        (self.source / "kline").mkdir(parents=True)
        self.extra.mkdir()
        self.raw.mkdir()
        self.days = pd.bdate_range("2025-05-06", periods=4)
        pd.DataFrame({"date": self.days[:3], "close_minute": 960}).to_parquet(self.source / "calendar.parquet")
        self.base = self.source / "kline/US_TEST.parquet"
        self.added = self.extra / "US_TEST_5m.parquet"
        self.bars(0, 1, 10).rename(columns={"ts": "bar_end"}).to_parquet(self.base)
        self.bars(0, 2, 20).to_parquet(self.added)
        self.bars(1, 4, 30).to_parquet(self.raw / "US_TEST.parquet")

    def bars(self, first, end, price):
        times = self.days[first:end].tz_localize("America/New_York") + pd.Timedelta("9h35min")
        return pd.DataFrame(dict(code="US.TEST", ts=times, open=price, high=price + 1,
                                 low=price - 1, close=price, volume=10, turnover=10 * price))

    def test_preserve_original_sessions_and_calendar(self):
        original = self.base.read_bytes()
        report = supplement(self.source, self.extra, self.target, additional=self.raw)
        result = pd.read_parquet(self.target / "kline/US_TEST.parquet")
        self.assertEqual(result.close.tolist(), [10, 20, 30])
        self.assertEqual(report["symbols"]["US.TEST"]["added"], 2)
        self.assertEqual(original, self.base.read_bytes())
        with self.assertRaises(FileExistsError):
            supplement(self.source, self.extra, self.target)
        with self.assertRaises(ValueError):
            supplement(self.source, self.extra, self.extra / "out")

    def test_reject_duplicate_wrong_ticker_or_ambiguous_time(self):
        valid = self.bars(0, 2, 20)
        for i, invalid in enumerate((pd.concat([valid, valid]), valid.assign(code="US.DIFFERENT"),
                                     valid.assign(ts=valid.ts.dt.tz_localize(None)),
                                     valid.assign(time_key=valid.ts - pd.Timedelta(minutes=5)))):
            with self.subTest(case=i):
                invalid.to_parquet(self.added)
                dest = self.target / str(i)
                with self.assertRaises(ValueError):
                    supplement(self.source, self.extra, dest)
                self.assertFalse((dest / "sources.json").exists())
