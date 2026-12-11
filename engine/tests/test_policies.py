import unittest
import numpy as np
import pandas as pd
from early_winter.policies import FixedPolicy, RuleConfig, RulePolicy, market_observations


class PolicyTests(unittest.TestCase):
    def test_fixed_actions_and_reject_invalid(self):
        for multiplier in (0, 0.5, 1):
            self.assertEqual(FixedPolicy(multiplier)({})["multiplier"], multiplier)
        for bad in (0.25, True, float("nan")):
            with self.assertRaises(ValueError):
                FixedPolicy(bad)

    def test_stops_reductions_recovery_and_missing(self):
        dates = pd.date_range("2024-01-01", periods=6)
        frame = pd.DataFrame({"benchmark_close": [101, 90, 101, 101, 101, np.nan],
                              "benchmark_ma60": 100,
                              "benchmark_vol20": [0.2, 0.2, 0.4, 0.2, 0.2, 0.2],
                              "benchmark_drawdown63": [0, -0.03, -0.03, -0.15, 0, 0]}, index=dates)
        policy = RulePolicy(frame)
        got = [policy({"date": day, "nav": 1000})["multiplier"] for day in dates]
        self.assertEqual(got, [1, 0.5, 0, 0, 1, 0])
        self.assertEqual(policy({"date": "2000-01-01"})["multiplier"], 0)

    def test_features_and_decisions_do_not_change_when_future_prices_change(self):
        dates = pd.bdate_range("2023-01-01", periods=120)
        panel = pd.DataFrame({"date": dates, "code": "US.QQQ", "close": 100 + np.arange(120)})
        original = market_observations(panel)
        changed = panel.copy()
        changed.loc[90:, "close"] *= 7
        changed_features = market_observations(changed)
        pd.testing.assert_frame_equal(original.iloc[:90], changed_features.iloc[:90])
        first, second = RulePolicy(original), RulePolicy(changed_features)
        self.assertEqual([first({"date": d}) for d in dates[:90]],
                         [second({"date": d}) for d in dates[:90]])

    def test_invalid_threshold_order(self):
        with self.assertRaises(ValueError):
            RuleConfig(reduce_volatility=0.4, stop_volatility=0.3)
        with self.assertRaises(ValueError):
            RuleConfig(stop_drawdown=-0.01)


if __name__ == "__main__":
    unittest.main()
