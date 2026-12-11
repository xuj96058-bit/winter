from datetime import timedelta
from unittest import TestCase
from unittest.mock import patch

from winter_agents import ndxbots_intraday_quotes as q


class IntradayQuoteCutoff(TestCase):
    def setUp(self):
        self.start = q.calendar.opens("2026-12-04")
        self.end = self.start.replace(hour=16, minute=0)

    def stream(self, minutes):
        quote = {k: [100.] * len(minutes) for k in ("open", "high", "low", "close")}
        quote["volume"] = [0] + [20] * (len(minutes) - 1)
        return dict(timestamp=[int((self.start + timedelta(minutes=i)).timestamp()) for i in minutes],
                    indicators=dict(quote=[quote]))

    def test_only_completed_regular_minutes(self):
        result = q._minute_rows(self.stream([-1, 0, 1, 2, 390]), self.start, self.end,
                                self.start + timedelta(minutes=2, seconds=59))
        self.assertEqual([row["at"] for row in result],
                         [self.start.isoformat(), (self.start + timedelta(minutes=1)).isoformat()])

    def test_duplicate_bars_and_invalid_ohlc(self):
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            q._minute_rows(self.stream([0, 0]), self.start, self.end, self.end)
        series = self.stream([0])
        series["indicators"]["quote"][0]["high"] = [90]
        with self.assertRaisesRegex(ValueError, "Invalid"):
            q._minute_rows(series, self.start, self.end, self.end)

    def test_first_minute_stays_open_until_complete(self):
        with patch.object(q, "_chart", side_effect=AssertionError):
            self.assertEqual(q.fetch_bars(["US.TSN"], "2026-12-04", now=self.start),
                             {"US.TSN": []})

    def test_previous_day_is_dated_and_split_and_dividend_pass_through(self):
        first = self.start - timedelta(days=1)
        daily = {"timestamp": [int(first.timestamp()), int(self.start.timestamp())],
                 "indicators": {"quote": [{"close": [50., 66.]}]},
                 "events": {"dividends": {"d": dict(date=int(self.start.timestamp()), amount=.35)},
                            "splits": {"s": dict(date=int(self.start.timestamp()), numerator=2, denominator=1)}}}
        with patch.object(q, "_chart", side_effect=lambda t, a, b, unit: self.stream([0, 1]) if unit == "1m" else daily):
            bars = q.fetch_bars(["US.TSN"], "2026-12-04", now=self.end)["US.TSN"]
            self.assertEqual((bars[0]["volume"], bars[0]["prev_close"], bars[0]["dividend"],
                              bars[0]["split_ratio"]), (0, 50., .35, 2.))
            self.assertEqual(q.fetch_actions(["US.TSN"], "2026-12-03", "2026-12-04")["US.TSN"],
                             {"2026-12-04": {"dividend": .35, "split_ratio": 2.}})
            daily["timestamp"].pop(0)
            daily["indicators"]["quote"][0]["close"].pop(0)
            with self.assertRaisesRegex(ValueError, "missing"):
                q.fetch_bars(["US.TSN"], "2026-12-04", now=self.end)
