from copy import deepcopy
from pathlib import Path
import sys
import unittest

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from memory_training.candlestick_strategy import (compute_signals, describe_strategy,
                                                 strategy_schema, strategy_signature,
                                                 validate_bars, validate_strategy)


def spec():
    return {"pattern": {"name": "hammer", "body_max_ratio": .35,
                        "lower_shadow_min_body": 2., "upper_shadow_max_body": .5},
            "trend": {"lookback": 5, "max_return": 0., "required": True},
            "confirmation": "none", "filters": {"volume_ratio_min": 0., "atr_pct_max": 0.},
            "exit": {"max_holding_sessions": 5, "stop_loss_pct": .05,
                     "take_profit_pct": .15, "bearish_engulfing": False},
            "position_fraction": .5}


def bars(count=120):
    close = 100 - np.arange(count) * .05
    return pd.DataFrame({"open": close + .1, "high": close + .3, "low": close - .3,
                         "close": close, "volume": 1000.}, index=pd.bdate_range("2020-01-01", periods=count)).rename_axis("date")


def candle(frame, index, o, h, low, close):
    frame.loc[frame.index[index], ["open", "high", "low", "close"]] = [o, h, low, close]


class CandlestickStrategyTests(unittest.TestCase):
    def test_strict_schema_rejects_executable_unknown_and_nonfinite_values(self):
        validate_strategy(spec())
        self.assertFalse(strategy_schema()["additionalProperties"])
        for key, value in (("code", "__import__('os')"), ("position_fraction", True), ("confirmation", "future_close")):
            changed = spec(); changed[key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_strategy(changed)
        for value in (float("nan"), float("inf"), True, -1, 999):
            changed = spec(); changed["pattern"]["body_max_ratio"] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_strategy(changed)
        changed = spec(); changed["pattern"]["name"] = "hanging_man"
        with self.assertRaises(ValueError):
            validate_strategy(changed)

    def test_pattern_confirmation_is_delayed_and_prior_trend_is_causal(self):
        frame = bars(); candle(frame, 70, 94, 94.6, 92.5, 94.5)
        direct = compute_signals(frame, spec())
        self.assertTrue(direct.iloc[70].entry_signal)
        self.assertAlmostEqual(direct.iloc[70].trend_return, frame.close.iloc[69] / frame.close.iloc[64] - 1)
        confirmed = spec(); confirmed["confirmation"] = "next_close_above_high"
        candle(frame, 71, 95, 96, 94.9, 95.5)
        delayed = compute_signals(frame, confirmed)
        self.assertFalse(delayed.iloc[70].entry_signal)
        self.assertTrue(delayed.iloc[71].entry_signal)

    def test_future_suffix_cannot_change_past_features_or_signals(self):
        frame = bars(); candle(frame, 70, 94, 94.6, 92.5, 94.5)
        old = compute_signals(frame, spec())
        changed = frame.copy()
        changed.loc[changed.index[86]:, ["open", "high", "low", "close"]] *= 3
        changed.loc[changed.index[86]:, "volume"] *= 5
        new = compute_signals(changed, spec())
        pd.testing.assert_frame_equal(old.iloc[:86], new.iloc[:86])
        prefix = compute_signals(frame.iloc[:86], spec())
        pd.testing.assert_frame_equal(old.iloc[:86], prefix)

    def test_engulfing_and_morning_star_do_not_look_past_completion(self):
        frame = bars(); candle(frame, 70, 96, 96.3, 94.8, 95); candle(frame, 71, 94.9, 96.5, 94.6, 96.2)
        engulf = spec(); engulf["pattern"] = {"name": "bullish_engulfing", "min_body_ratio": 1.}
        values = compute_signals(frame, engulf)
        self.assertTrue(values.iloc[71].pattern)
        self.assertAlmostEqual(values.iloc[71].trend_return, frame.close.iloc[69] / frame.close.iloc[64] - 1)
        star = spec(); star["pattern"] = {"name": "morning_star", "star_body_max_ratio": .3, "recovery_min_fraction": .5}
        candle(frame, 70, 97, 97.2, 94.8, 95); candle(frame, 71, 94.9, 95.3, 94.5, 95)
        candle(frame, 72, 95.1, 96.5, 95, 96.2)
        self.assertTrue(compute_signals(frame, star).iloc[72].pattern)
        self.assertFalse(compute_signals(frame, star).iloc[71].pattern)

    def test_zero_range_or_doji_is_not_a_hammer_and_warmup_is_enforced(self):
        frame = bars(); candle(frame, 70, 94, 94, 94, 94); candle(frame, 10, 94, 94.6, 92.5, 94.5)
        result = compute_signals(frame, spec())
        self.assertFalse(result.iloc[70].pattern)
        self.assertTrue(result.iloc[10].pattern)
        self.assertFalse(result.iloc[10].entry_signal)

    def test_filters_use_preceding_volume_average_and_available_atr(self):
        frame = bars(); candle(frame, 70, 94, 94.6, 92.5, 94.5)
        frame.loc[frame.index[70], "volume"] = 2000
        chosen = spec(); chosen["filters"]["volume_ratio_min"] = 1.5
        result = compute_signals(frame, chosen)
        self.assertEqual(result.iloc[70].volume_ratio, 2.)
        self.assertTrue(result.iloc[70].entry_signal)
        chosen["filters"]["atr_pct_max"] = .001
        self.assertFalse(compute_signals(frame, chosen).iloc[70].entry_signal)

    def test_invalid_ohlcv_and_session_gaps_are_not_filled(self):
        frame = bars()
        for column, value in (("volume", 0), ("open", float("nan")), ("low", 999), ("close", -1)):
            changed = frame.copy(); changed.loc[changed.index[70], column] = value
            with self.subTest(column=column), self.assertRaises(ValueError):
                validate_bars(changed)
        with self.assertRaisesRegex(ValueError, "sessions"):
            validate_bars(frame.drop(frame.index[70]), expected_dates=frame.index)
        with self.assertRaisesRegex(ValueError, "gap"):
            validate_bars(frame.drop(frame.index[65:80]))
        with self.assertRaises(ValueError):
            validate_bars(pd.concat([frame, frame.iloc[-1:]]))

    def test_signature_and_human_descriptions_reflect_actual_rules(self):
        selected = spec()
        changed = deepcopy(selected); changed["exit"]["stop_loss_pct"] = .1
        self.assertNotEqual(strategy_signature(selected), strategy_signature(changed))
        factors = {factor["id"]: factor for factor in describe_strategy(selected)}
        self.assertEqual(factors["exit"]["parameters"], selected["exit"])
        self.assertEqual(factors["position"]["parameters"]["fraction"], .5)
        self.assertIn("下一交易日", factors["exit"]["definition"])


if __name__ == "__main__":
    unittest.main()
