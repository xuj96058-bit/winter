"""Synthetic single-symbol factor clocks, missing prices and source equivalence."""
from datetime import date
import json
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.dataset as ds

from winter_agents.alpha_lab import factor_pack, features, hub, hub_io
from winter_agents.quant_science import calibration, catalog, daily, estimators


def sample(n=280, names=("A", "B")):
    rng = np.random.default_rng(32903)
    days = pd.bdate_range("2022-01-03", periods=n)
    index = pd.MultiIndex.from_product([days, names], names=["day", "symbol"])
    moves = rng.normal(.0001, .022, size=(n, len(names)))
    close = 100 * np.exp(moves.cumsum(axis=0)).ravel()
    frame = pd.DataFrame(dict(open=close * .998, high=close * 1.02, low=close * .97,
                              close=close, volume=1_000_000., _quote=close), index=index)
    return frame


def basic(frame):
    return features.daily_block(frame, frame.index.unique("day"), frame.index.unique("symbol"), lambda: None)


def original(frame):
    # Exercise the real registered univariate formulas. Stub only unrelated
    # fitted models and the externally delegated cross-sectional paper scores.
    inputs = {key: frame[key].unstack() for key in daily.COLS}
    price = inputs["close"]
    inputs.update(amount=price * inputs["volume"], rv=price * .0001, roc4h=price * np.nan)

    def empty(*names):
        return {name: price * np.nan for name in names}

    with patch.object(estimators, "supervised", return_value=(empty("ridge", "elastic"), {})), \
         patch.object(calibration, "apply", return_value=(empty("hmm_fit", "garch_fit"), {})), \
         patch.object(daily, "existing", return_value=empty("tsmom", "bab", "statarb")):
        values, _ = daily.compute(inputs, train_last=100)
    return values


class Factors(unittest.TestCase):
    def test_catalog_and_fixed_reference_equivalence(self):
        frame = sample(178)
        regular = basic(frame)
        prior = regular.copy()
        items = factor_pack.catalog()
        self.assertEqual(len(items), 11)
        self.assertTrue(all(item["source"] in catalog.DEFS and item["name"] for item in items))
        self.assertEqual(len({item["source"] for item in items}), len(items))
        self.assertFalse(set(features.DAILY) & set(factor_pack.FEATURES))
        json.dumps(items, allow_nan=False)
        legacy = original(frame)
        ticks = []
        augmented = factor_pack.attach(regular.assign(close=frame.close), tick=lambda: ticks.append(1))
        relative = factor_pack.attach(regular)
        self.assertGreaterEqual(len(ticks), 2)
        self.assertEqual(list(augmented.columns), [item["key"] for item in items])
        pd.testing.assert_index_equal(augmented.index, frame.index)
        pd.testing.assert_frame_equal(prior, regular)
        for item in items:
            with self.subTest(name=item["source"]):
                name = item["source"]
                key = item["key"]
                expected = legacy[name].to_numpy().reshape(-1)
                self.assertTrue(np.isfinite(expected).any())
                np.testing.assert_allclose(augmented[key], expected, rtol=1e-11, atol=1e-12, equal_nan=True)
                np.testing.assert_allclose(relative[key], expected, rtol=2e-9, atol=2e-10, equal_nan=True)
                self.assertTrue(augmented[key].unstack().iloc[:catalog.DEFS[name][2] - 1].isna().all().all())

    def test_future_perturbation_and_prefix_extension(self):
        frame = sample(208)
        old = factor_pack.attach(frame)
        prefix = frame.iloc[:300].copy()
        changed = frame.copy()
        changed.iloc[300:, :] = np.nan
        extended = factor_pack.attach(changed)
        truncated = factor_pack.attach(prefix)
        pd.testing.assert_frame_equal(extended.iloc[:300], old.iloc[:300])
        pd.testing.assert_frame_equal(truncated, old.iloc[:300])
        self.assertTrue(extended.iloc[300:].isna().all().all())
        raw = basic(frame)
        alter = raw.copy()
        alter.iloc[300:, :] = 0.
        pd.testing.assert_frame_equal(factor_pack.attach(raw).iloc[:300], factor_pack.attach(alter).iloc[:300])

    def test_gaps_reset_all_states_and_minima_without_cross_symbol_effects(self):
        frame = sample(308)
        clean = factor_pack.attach(frame)
        frame.iloc[300, :] = np.nan
        altered = factor_pack.attach(frame)
        relative = factor_pack.attach(basic(frame))
        # The removed session belongs only to A.
        pd.testing.assert_frame_equal(clean.xs("B", level="symbol"), altered.xs("B", level="symbol"))
        self.assertTrue(altered.iloc[300].isna().all())
        restart = factor_pack.attach(frame.iloc[302:])
        pd.testing.assert_frame_equal(altered.iloc[302:].xs("A", level="symbol"), restart.xs("A", level="symbol"))
        np.testing.assert_allclose(altered, relative, rtol=2e-9, atol=2e-10, equal_nan=True)
        for entry in factor_pack.catalog():
            first = catalog.DEFS[entry["source"]][2] - 1
            self.assertTrue(altered.iloc[302:].xs("A", level="symbol")[entry["key"]].iloc[:first].isna().all())
        # Modifying A's history before a break cannot influence subsequent A values.
        frame.iloc[:300:2] *= np.linspace(.3, 1.8, num=150)[:, None]
        pd.testing.assert_frame_equal(altered.iloc[302:], factor_pack.attach(frame).iloc[302:])

    def test_one_symbol_does_not_depend_on_the_pool_or_adjacent_prices(self):
        frame = sample(160)
        one = frame.loc[frame.index.get_level_values("symbol") == "A"]
        only = factor_pack.attach(one)
        frame.iloc[1::2, :] = np.nan
        all_names = factor_pack.attach(frame)
        pd.testing.assert_frame_equal(only, all_names.iloc[0::2])
        self.assertTrue(all_names.iloc[1::2].isna().all().all())

    def test_degenerate_windows_are_not_filled_and_bad_layout_is_rejected(self):
        frame = sample(130)
        frame["close"] = 100.
        uniform = factor_pack.attach(frame)
        self.assertFalse(np.isinf(uniform.to_numpy()).any())
        self.assertTrue(uniform[["f_hurst", "f_adf", "f_kpss", "f_vr", "f_hmm"]].isna().all().all())
        self.assertTrue((uniform.f_ewma.dropna() == 0).all())
        self.assertTrue(factor_pack.attach(frame.iloc[:20]).isna().all().all())
        for invalid in (frame.iloc[1:], frame.iloc[::-1], frame.reset_index(), frame[["open"]]):
            with self.assertRaises(ValueError):
                factor_pack.attach(invalid)

    def test_nonfinite_price_and_missing_difference_restart_without_imputation(self):
        frame = sample(165, ("A",))
        for bad in (np.inf, 0., -1., np.nan):
            with self.subTest(bad=bad):
                corrupt = frame.copy()
                corrupt.iloc[31, corrupt.columns.get_loc("close")] = bad
                result = factor_pack.attach(corrupt)
                self.assertTrue(result.iloc[31:43].isna().all().all())
                pd.testing.assert_frame_equal(result.iloc[32:], factor_pack.attach(frame.iloc[32:]))
        raw = basic(frame)
        raw.iloc[31, raw.columns.get_loc("f_ret")] = np.nan
        out = factor_pack.attach(raw)
        self.assertTrue(out.iloc[31:43].isna().all().all())
        pd.testing.assert_frame_equal(out.iloc[32:], factor_pack.attach(raw.iloc[32:]))

    def test_hub_calculates_before_trimming_and_preserves_baseline(self):
        days = list(hub.exchange_sessions("XNYS", date(2022, 1, 3), date(2023, 1, 3)))
        source = sample(len(days))
        source.index = pd.MultiIndex.from_product([pd.DatetimeIndex(days), ("A", "B")],
                                                   names=["day", "symbol"])
        prices, members = [], []
        for (day, symbol), row in source.iterrows():
            common = dict(day=day.date(), available_on=day.date(), symbol=symbol)
            prices.append(dict(**common, aopen=row.open, ahigh=row.high, alow=row.low,
                               aclose=row.close, close=row.close, volume=row.volume, valid=True))
            members.append(dict(**common, sp500=True, ndx100=False))
        tables = {"us_history": ds.dataset(pa.Table.from_pylist(prices)),
                  "us_universe": ds.dataset(pa.Table.from_pylist(members))}

        def init(src, root, tick=lambda: None):
            src.tables = {key: dict(start=str(days[0]), end=str(days[-1])) for key in tables}
            src.tick, src.used, src.version = tick, {}, "synthetic"

        with patch.object(hub_io.Snapshot, "__init__", init), \
             patch.object(hub_io.Snapshot, "path", lambda src, name: name), \
             patch.object(ds, "dataset", lambda name, **kwargs: tables[name]):
            args = None, ["A", "B"], str(days[190]), str(days[-1])
            control, _ = hub.panel(*args)
            extended, audit = hub.panel(*args, extras=("factors",))
        pd.testing.assert_frame_equal(control, extended[control.columns])
        self.assertEqual(audit["warmup_sessions"], 180)
        self.assertEqual(audit["factor_catalog"], factor_pack.catalog())
        self.assertEqual(audit["extras"]["factors"]["rows"], len(extended))
        expected = factor_pack.attach(source.iloc[20:]).iloc[360:]
        actual = extended.set_index(["day", "symbol"])[list(factor_pack.FEATURES)]
        pd.testing.assert_frame_equal(expected, actual)
