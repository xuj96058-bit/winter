"""Fixed synthetic paths exercise timing and price rules, not historical performance."""
from unittest import TestCase

import numpy as np
import pandas as pd

from winter_agents.chan_structure import _half_hours, features


def _index(day, count=78):
    return pd.date_range(day + " 09:30", periods=count, freq="5min", tz="America/New_York")


_DAYS = ("2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07", "2025-01-08",
         "2025-01-10", "2025-01-13", "2025-01-14")
_INDEX = _index(_DAYS[0]).append([_index(d) for d in _DAYS[1:]])
_BREAKOUT = [110, 100, 104, 108, 112, 116, 113, 110, 107, 104, 106, 108, 110, 112,
             110, 108, 106, 105, 108, 111, 114, 117, 120, 118, 117, 116, 115, 117]


def _bars(values, index=None):
    mid = np.asarray(values, dtype=float)
    return pd.DataFrame(dict(open=mid, high=mid + .1, low=mid - .1, close=mid, volume=50.),
                        index=_INDEX[:len(mid)] if index is None else index)


def _decline():
    pivots = [120, 130, 114, 122, 101, 117, 99, 111, 103, 114]
    return np.r_[np.linspace(100, 119, 35), np.interp(np.arange(46), np.arange(10) * 5, pivots)]


def _hits(series):
    return np.flatnonzero(series.to_numpy()).tolist()


class ChanStructureTests(TestCase):
    def test_aggregate_ohlcv_at_the_sixth_open_timestamp(self):
        bars = _bars([102, 105, 93, 99, 103, 101, 109])
        ends, values = _half_hours(bars.index, np.arange(7) * 5, bars.to_numpy())
        self.assertEqual(ends.tolist(), [5])
        np.testing.assert_allclose(values, [[102, 105.1, 92.9, 101, 300]])

    def test_higher_timeframe_requires_all_six_bars_and_exact_clock_alignment(self):
        bars = _bars([100.] * 19)
        self.assertEqual(_hits(features(bars).ready30), [5, 11, 17])
        incomplete = bars.drop(bars.index[8])
        self.assertEqual(_hits(features(incomplete).ready30), [5, 16])
        self.assertEqual(_hits(features(bars.iloc[2:]).ready30), [9, 15])
        self.assertFalse(features(_bars([])).ready30.any())

    def test_daily_filter_is_frozen_and_respects_holidays_and_short_sessions(self):
        # The Friday after Thanksgiving ends at 13:00 America/New_York.
        index = _index("2025-11-26").append([_index("2025-11-28", 42), _index("2025-12-01"), _index("2025-12-02")])
        bars = _bars(np.repeat([100, 103, 87, 111], [78, 42, 78, 78]), index)
        out = features(bars)
        self.assertEqual(int(out.ready30.sum()), 13 + 7 + 13 + 13)
        self.assertEqual(_hits(out.daily_up), list(range(120, 198)))
        self.assertEqual(_hits(out.daily_down), list(range(198, 276)))
        incomplete = features(bars.drop(index[110]))
        self.assertFalse(incomplete.daily_up.any() or incomplete.daily_down.any())
        with self.assertRaises(ValueError):
            features(_bars([100] * 43, _index("2025-11-28", 43)))

    def test_contained_range_never_supplies_the_right_fractal_confirmation(self):
        bars = _bars(np.repeat([99, 100, 101, 101, 100, 99], 6))
        bars.iloc[18:24, 1] = 101.05
        bars.iloc[18:24, 2] = 100.95
        # The inside fourth range merges into the third. The first eligible
        # confirmation is the close of the fifth half hour, at 12:00.
        self.assertEqual(_hits(features(bars).top30), [29])
        self.assertFalse(features(bars.iloc[:29]).top30.any())

    def test_first_and_second_entries_and_mirror_exit_are_single_pulses(self):
        values = np.repeat(_decline(), 6)
        out = features(_bars(values))
        first, second = 66 * 6 + 5, 76 * 6 + 5
        self.assertEqual(_hits(out.buy1), [first])
        self.assertEqual(_hits(out.buy2), [second])
        self.assertEqual((_hits(out.stop1.notna()), _hits(out.stop2.notna())), ([first], [second]))
        self.assertAlmostEqual(out.stop1.iloc[first], 98.9)
        self.assertAlmostEqual(out.stop2.iloc[second], 98.9)
        self.assertGreater(out.center_low.iloc[first], out.stop1.iloc[first])
        self.assertEqual((out.stroke30.iloc[first], out.div30.iloc[first], out.segment30.iloc[first]), (-1, 1, -1))
        self.assertTrue(out.bottom30.iloc[first] and out.bottom30.iloc[second])
        self.assertFalse(out.bull5.any())  # daily/5m filters belong to the caller
        mirror = features(_bars(225 - values))
        self.assertEqual(_hits(mirror["exit"]), [first])
        self.assertTrue(mirror.top30.iloc[first])
        self.assertEqual(mirror.div30.iloc[first], -1)
        broken = _bars(values)
        broken.iloc[first + 1, 2] = 98.
        self.assertFalse(features(broken).buy2.any())

    def test_breakout_alone_never_enters_and_third_entry_uses_the_prior_center(self):
        bars = _bars(np.repeat(_BREAKOUT, 6))
        out = features(bars)
        self.assertEqual(_hits(out.breakout30), [125])
        self.assertEqual(_hits(out.buy3), [167])
        self.assertEqual(_hits(out.buy3_close), [167])
        self.assertAlmostEqual(out.center_high.iloc[125], 112.1)
        self.assertAlmostEqual(out.stop3.iloc[167], out.center_high.iloc[125])
        self.assertTrue(out.bottom30.iloc[167])
        self.assertFalse(features(bars.iloc[:-1]).buy3.any())
        self.assertFalse(features(bars, min_stroke=8).buy3.any())
        bars.iloc[26 * 6, 2] = 111.5  # wick below the frozen edge, close still above
        wick = features(bars)
        self.assertFalse(wick.buy3.any())
        self.assertEqual(_hits(wick.buy3_close), [167])
        self.assertEqual(wick.stop3_close.iloc[167], 112.1)
        bars.iloc[26 * 6 + 5, [2, 3]] = [111.4, 111.5]
        self.assertFalse(features(bars).buy3_close.any())

    def test_missing_observation_between_breakout_and_retest_cancels_setup(self):
        bars = _bars(np.repeat(_BREAKOUT, 6))
        for gap in (bars.index[142:143], bars.index[132:138]):
            unavailable = features(bars.drop(gap))
            self.assertEqual(_hits(unavailable.breakout30), [125])
            self.assertFalse(unavailable.buy3.any() or unavailable.buy3_close.any())
            self.assertTrue(unavailable.ready30.iloc[-1])
            self.assertTrue(np.isnan(unavailable.center_high.iloc[-1]))

    def test_lower_timeframe_divergence_only_after_confirmation_and_expires(self):
        for series, key in ((_decline(), "bull5"), (225 - _decline(), "bear5")):
            out = features(_bars(series))
            self.assertEqual(_hits(out[key + "_event"]), [66])
            self.assertEqual(_hits(out[key]), list(range(66, 72)))
        late = features(_bars(np.r_[np.linspace(90, 99, 10), _decline()]))
        self.assertEqual(_hits(late.bull5), [76, 77])

    def test_prefix_invariance_at_aggregation_boundaries_pivots_and_entries(self):
        for values in (np.repeat(_decline(), 6), np.repeat(_BREAKOUT, 6),
                       100 + np.random.default_rng(7).normal(size=600).cumsum()):
            bars = _bars(values)
            before = bars.copy()
            full = features(bars)
            for n in (0, 1, 5, 6, 11, 12, 66, 67, 77, 78, 79, 125, 126, 167, 168, 401, 402, 410, 461, 462):
                if n <= len(bars):
                    pd.testing.assert_frame_equal(full.iloc[:n], features(bars.iloc[:n]), check_exact=True)
            pd.testing.assert_frame_equal(bars, before)

    def test_bad_bars_fail_instead_of_creating_false_pivots(self):
        bars = _bars([100, 101, 102, 103])
        for malformed in (bars.iloc[::-1], bars.tz_localize(None), bars.iloc[[0, 1, 1]],
                          bars.assign(close=999), bars.assign(low=np.nan), bars.assign(volume=-1),
                          bars.shift(freq="1min"), bars.drop(columns="high")):
            with self.assertRaises(ValueError):
                features(malformed)
        with self.assertRaises(ValueError):
            features(bars, min_stroke=1)
