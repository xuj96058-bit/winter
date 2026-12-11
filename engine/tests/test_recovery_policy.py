"""Causal recovery, confirmation, and execution-stage regression checks."""
import unittest

import numpy as np
import pandas as pd

from early_winter.policies import market_observations
from early_winter.recovery_policy import RecoveryConfig, RecoveryPolicy
from early_winter.training import BootstrapThenPolicy


def observations(dates):
    return pd.DataFrame({
        "benchmark_close": 101., "benchmark_ma60": 100.,
        "benchmark_vol20": .10, "benchmark_drawdown63": -.01,
    }, index=pd.DatetimeIndex(dates))


def state(day, previous=0., actual=0., budget=0., review=None):
    day = pd.Timestamp(day)
    return {"date": day, "previous_multiplier": previous,
            "actual_gross": actual, "effective_gross_budget": budget,
            "scheduled_review": day.weekday() in (1, 4) if review is None else review,
            "drawdown": -.4}


class RecoveryPolicyTests(unittest.TestCase):
    def test_recovery_config_rejects_invalid_protocol_values(self):
        for change in ({"recovery_margin": -1}, {"recovery_margin": 1},
                       {"recovery_margin": float("nan")}, {"recovery_margin": True},
                       {"recovery_mode": "unknown"}, {"confirmation_sessions": 0},
                       {"confirmation_sessions": True}, {"confirmation_sessions": 1.5},
                       {"reduce_volatility": .5}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                RecoveryConfig(**change)

    def test_risk_reduction_is_immediate_even_without_review_or_confirmation(self):
        dates = pd.bdate_range("2026-01-05", periods=2)
        obs = observations(dates)
        obs.loc[dates[0], "benchmark_vol20"] = .26
        obs.loc[dates[1], "benchmark_drawdown63"] = -.13
        policy = RecoveryPolicy(obs)
        self.assertEqual(policy(state(dates[0], 1, .8, .8, False))["multiplier"], .5)
        self.assertEqual(policy(state(dates[1], .5, .4, .4, False))["multiplier"], 0.)

    def test_direct_recovery_waits_for_review_and_ignores_account_drawdown(self):
        dates = pd.bdate_range("2026-01-05", periods=2)
        policy = RecoveryPolicy(observations(dates), RecoveryConfig(recovery_mode="direct", confirmation_sessions=1))
        monday = policy(state(dates[0]))
        self.assertEqual(monday["multiplier"], 0.)
        self.assertIn("scheduled_review", monday["reason"])
        self.assertEqual(policy(state(dates[1]))["multiplier"], 1.)

    def test_staged_recovery_cannot_skip_unfilled_half_stage(self):
        dates = pd.bdate_range("2026-01-06", periods=8)
        policy = RecoveryPolicy(observations(dates), RecoveryConfig(confirmation_sessions=1))
        self.assertEqual(policy(state(dates[0]))["multiplier"], .5)
        self.assertEqual(policy(state(dates[1], .5))["multiplier"], .5)
        self.assertEqual(policy(state(dates[2], .5))["multiplier"], .5)
        friday = policy(state(dates[3], .5))
        self.assertIn("actual_half_stage", friday["reason"])
        self.assertEqual(friday["multiplier"], .5)
        self.assertEqual(policy(state(dates[4], .5, .2, .4))["multiplier"], .5)
        self.assertEqual(policy(state(dates[5], .5, .2, .4))["multiplier"], 1.)

    def test_confirmation_counts_sessions_but_only_increases_on_review(self):
        dates = pd.bdate_range("2026-01-05", periods=5)
        policy = RecoveryPolicy(observations(dates), RecoveryConfig(recovery_mode="direct", confirmation_sessions=3))
        result = [policy(state(day)) for day in dates]
        self.assertEqual([row["multiplier"] for row in result], [0., 0., 0., 0., 1.])
        self.assertIn("confirmed_5_sessions", result[-1]["reason"])

    def test_hysteresis_requires_more_recovery_than_merely_clearing_stop(self):
        dates = pd.bdate_range("2026-01-06", periods=2)
        obs = observations(dates)
        obs.loc[dates[0], "benchmark_vol20"] = .31  # below .35 but above .35*.85
        obs.loc[dates[1], "benchmark_vol20"] = .29
        policy = RecoveryPolicy(obs, RecoveryConfig(recovery_mode="direct", confirmation_sessions=1))
        self.assertEqual(policy(state(dates[0], review=True))["multiplier"], 0.)
        self.assertEqual(policy(state(dates[1], review=True))["multiplier"], .5)

    def test_missing_or_nonfinite_observation_resets_confirmation(self):
        dates = pd.bdate_range("2026-01-05", periods=5)
        for missing in ("row", "value"):
            obs = observations(dates)
            if missing == "row":
                obs = obs.drop(dates[2])
            else:
                obs.loc[dates[2], "benchmark_vol20"] = np.nan
            policy = RecoveryPolicy(obs, RecoveryConfig(recovery_mode="direct", confirmation_sessions=3))
            results = [policy(state(day, review=True))["multiplier"] for day in dates]
            self.assertEqual(results, [0., 0., 0., 0., 0.])

    def test_skipping_an_observed_session_resets_confirmation(self):
        dates = pd.bdate_range("2026-01-05", periods=5)
        policy = RecoveryPolicy(observations(dates), RecoveryConfig(recovery_mode="direct", confirmation_sessions=3))
        for day in (dates[0], dates[1], dates[3], dates[4]):
            self.assertEqual(policy(state(day, review=True))["multiplier"], 0.)

    def test_future_market_changes_cannot_change_prefix_decisions(self):
        dates = pd.bdate_range("2025-01-01", periods=100)
        panel = pd.DataFrame({"date": dates, "code": "US.QQQ", "close": np.linspace(100, 125, len(dates))})
        changed = panel.copy()
        changed.loc[80:, "close"] *= np.linspace(1, .2, 20)
        full = RecoveryPolicy(market_observations(changed), RecoveryConfig(confirmation_sessions=1))
        prefix = RecoveryPolicy(market_observations(panel.iloc[:80]), RecoveryConfig(confirmation_sessions=1))
        current = 0.
        for day in dates[:80]:
            item = state(day, current, actual=.3 if current else 0., budget=current)
            a, b = full(item), prefix(item)
            self.assertEqual(a, b)
            current = a["multiplier"]

    def test_new_fold_starts_fresh_confirmation_and_respects_bootstrap(self):
        dates = pd.bdate_range("2026-01-05", periods=5)
        policy = RecoveryPolicy(observations(dates), RecoveryConfig(recovery_mode="direct", confirmation_sessions=3))
        wrapped = BootstrapThenPolicy(dates[1], policy)
        self.assertEqual(wrapped(state(dates[0]))["multiplier"], 1.)
        self.assertEqual(wrapped(state(dates[1]))["multiplier"], 1.)
        # The new policy has no confirmation credit from the bootstrap history.
        self.assertEqual(wrapped(state(dates[2], review=True))["multiplier"], 0.)
        self.assertEqual(wrapped(state(dates[3], review=True))["multiplier"], 0.)
        self.assertEqual(wrapped(state(dates[4], review=True))["multiplier"], 1.)

    def test_no_repeated_or_backward_state_calls(self):
        dates = pd.bdate_range("2026-01-05", periods=2)
        policy = RecoveryPolicy(observations(dates))
        policy(state(dates[1]))
        for day in (dates[1], dates[0]):
            with self.assertRaises(ValueError):
                policy(state(day))

    def test_zero_budget_is_not_evidence_of_completed_half_stage(self):
        dates = pd.bdate_range("2026-01-06", periods=1)
        policy = RecoveryPolicy(observations(dates), RecoveryConfig(confirmation_sessions=1))
        self.assertEqual(policy(state(dates[0], .5, actual=.2, budget=0.))["multiplier"], .5)


if __name__ == "__main__":
    unittest.main()
