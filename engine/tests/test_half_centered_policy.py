from dataclasses import replace
import unittest

import numpy as np
import pandas as pd

from early_winter.half_centered_policy import (HalfCenteredConfig, HalfCenteredPolicy,
                                               SHADOW_FEATURES, build_shadow_observations)


def observations(n=90):
    dates = pd.bdate_range("2024-01-01", periods=n)
    return pd.DataFrame({"benchmark_close": 100., "benchmark_ma60": 95.,
                         "benchmark_vol20": .15, "benchmark_drawdown63": -.01,
                         "shadow_return20": .02, "shadow_volatility21": .20,
                         "shadow_drawdown63": -.01}, index=dates)


def state(day, previous=.5, review=True, actual=.5, budget=.5):
    return {"date": day, "previous_multiplier": previous, "scheduled_review": review,
            "actual_gross": actual, "effective_gross_budget": budget, "drawdown": -.9}


class HalfCenteredTests(unittest.TestCase):
    def test_shadow_features_causal_and_need_complete_windows(self):
        obs = observations()
        curve = pd.DataFrame({"date": obs.index, "equity": 100. * 1.001 ** np.arange(len(obs))})
        features = build_shadow_observations(obs, curve)
        self.assertTrue(features.shadow_drawdown63.iloc[:62].isna().all())
        self.assertTrue(features.shadow_volatility21.iloc[:21].isna().all())
        self.assertAlmostEqual(features.shadow_return20.iloc[20], 1.001 ** 20 - 1)
        changed = curve.copy()
        changed.loc[70:, "equity"] *= 100
        altered = build_shadow_observations(obs, changed)
        pd.testing.assert_frame_equal(features.iloc[:70], altered.iloc[:70])
        pd.testing.assert_frame_equal(obs, observations())

    def test_shadow_dates_duplicates_and_bad_nav_are_rejected(self):
        obs = observations(3)
        for dates, equity in (([obs.index[0]]*3, [1, 2, 3]), (obs.index, [1, 0, 3])):
            with self.assertRaises(ValueError):
                build_shadow_observations(obs, pd.DataFrame({"date": dates, "equity": equity}))

    def test_missing_shadow_is_half_default_missing_market_is_flat(self):
        obs = observations(3)
        obs.loc[obs.index[:2], list(SHADOW_FEATURES)] = np.nan
        obs.loc[obs.index[2], "benchmark_close"] = np.nan
        p = HalfCenteredPolicy(obs, HalfCenteredConfig(confirmation_sessions=1))
        self.assertEqual(p(state(obs.index[0], previous=1))["multiplier"], .5)
        self.assertEqual(p(state(obs.index[1]))["multiplier"], .5)
        self.assertEqual(p(state(obs.index[2]))["multiplier"], 0)

    def test_cash_recovers_in_stages_without_account_drawdown_recovery(self):
        obs = observations(4)
        p = HalfCenteredPolicy(obs, HalfCenteredConfig(confirmation_sessions=1))
        self.assertEqual(p(state(obs.index[0], previous=0, review=False, actual=0, budget=0))["multiplier"], 0)
        self.assertEqual(p(state(obs.index[1], previous=0, actual=0, budget=0))["multiplier"], .5)
        self.assertEqual(p(state(obs.index[2], previous=.5, actual=0))["multiplier"], .5)
        self.assertEqual(p(state(obs.index[3], previous=.5, actual=.2))["multiplier"], 1.)

    def test_boost_confirmation_and_review_constraint(self):
        obs = observations(5)
        p = HalfCenteredPolicy(obs, HalfCenteredConfig(confirmation_sessions=3))
        actions = [p(state(day, review=(i == 4)))["multiplier"] for i, day in enumerate(obs.index)]
        self.assertEqual(actions, [.5, .5, .5, .5, 1.])

    def test_eligibility_interruption_resets_confirmation(self):
        obs = observations(4)
        obs.loc[obs.index[1], "shadow_return20"] = -.01
        p = HalfCenteredPolicy(obs, HalfCenteredConfig(confirmation_sessions=2))
        self.assertEqual([p(state(day))["multiplier"] for day in obs.index], [.5, .5, .5, 1.])

    def test_emergency_cuts_are_immediate_and_independent_of_review(self):
        for field, value in (("benchmark_vol20", .41), ("benchmark_drawdown63", -.13), ("shadow_drawdown63", -.09)):
            obs = observations(1)
            obs[field] = value
            p = HalfCenteredPolicy(obs)
            self.assertEqual(p(state(obs.index[0], previous=1, review=False))["multiplier"], 0)

    def test_five_observed_sessions_of_cooldown_before_boost(self):
        obs = observations(9)
        obs.loc[obs.index[0], "shadow_return20"] = -.01
        p = HalfCenteredPolicy(obs, HalfCenteredConfig(confirmation_sessions=1, cooldown_sessions=5))
        # An unhealthy full allowance is cut to half, then cannot immediately rebound.
        self.assertEqual(p(state(obs.index[0], previous=1))["multiplier"], .5)
        for day in obs.index[1:6]:
            result = p(state(day))
            self.assertEqual(result["multiplier"], .5)
            self.assertEqual(result["reason"], "half_cooldown")
        self.assertEqual(p(state(obs.index[6]))["multiplier"], 1.)
        obs2 = observations(2)
        obs2.loc[obs2.index[0], "shadow_return20"] = -.01
        obs2.loc[obs2.index[1], "shadow_drawdown63"] = -.2
        p2 = HalfCenteredPolicy(obs2)
        p2(state(obs2.index[0], previous=1))
        self.assertEqual(p2(state(obs2.index[1], previous=.5))["multiplier"], 0)

    def test_fresh_fold_preserves_healthy_inherited_full(self):
        obs = observations(2)
        p = HalfCenteredPolicy(obs, HalfCenteredConfig(confirmation_sessions=3))
        self.assertEqual(p(state(obs.index[0], previous=1, review=False))["multiplier"], 1.)
        self.assertEqual(p(state(obs.index[1], previous=1, review=False))["multiplier"], 1.)

    def test_risk_only_never_boosts_and_missing_shadow_can_restore_half(self):
        obs = observations(3)
        obs.loc[obs.index[0], list(SHADOW_FEATURES)] = np.nan
        p = HalfCenteredPolicy(obs, HalfCenteredConfig(enable_boost=False, confirmation_sessions=1))
        self.assertEqual(p(state(obs.index[0], previous=0, actual=0, budget=0))["multiplier"], .5)
        self.assertEqual(p(state(obs.index[1]))["multiplier"], .5)
        self.assertEqual(p(state(obs.index[2]))["multiplier"], .5)

    def test_future_changes_cannot_change_past_actions(self):
        obs = observations(10)
        changed = obs.copy()
        changed.loc[changed.index[5]:, ["shadow_drawdown63", "benchmark_drawdown63"]] = -.9
        a, b = HalfCenteredPolicy(obs), HalfCenteredPolicy(changed)
        current = .5
        for day in obs.index[:5]:
            first, second = a(state(day, previous=current)), b(state(day, previous=current))
            self.assertEqual(first, second)
            current = first["multiplier"]

    def test_repeated_or_backward_calls_and_invalid_configuration_fail(self):
        obs = observations(3)
        p = HalfCenteredPolicy(obs)
        p(state(obs.index[1]))
        for day in (obs.index[1], obs.index[0]):
            with self.assertRaises(ValueError): p(state(day))
        for changes in ({"enable_boost": 1}, {"shadow_vol_limit": 0}, {"shadow_stop_drawdown": -.01},
                        {"confirmation_sessions": 0}, {"cooldown_sessions": -1}):
            with self.assertRaises(ValueError): HalfCenteredConfig(**changes)

    def test_skipped_observation_resets_confirmation(self):
        obs = observations(4)
        p = HalfCenteredPolicy(obs, HalfCenteredConfig(confirmation_sessions=2))
        self.assertEqual(p(state(obs.index[0]))["multiplier"], .5)
        self.assertEqual(p(state(obs.index[2]))["multiplier"], .5)
        self.assertEqual(p(state(obs.index[3]))["multiplier"], 1.)


if __name__ == "__main__":
    unittest.main()
