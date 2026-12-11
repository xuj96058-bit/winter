"""Causal behavior and bounded-program validation for factor research."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from memory_training import factor_strategy as factors
from memory_training.research_client import _check_schema, _matches


def observations(n=160):
    dates = pd.bdate_range("2024-01-01", periods=n)
    t = np.arange(n, dtype=float)
    return pd.DataFrame({"benchmark_close": 100 + t,
                         "benchmark_ma60": 90 + t * .9,
                         "benchmark_vol20": .15, "benchmark_drawdown63": -.01,
                         "shadow_return20": .02 + np.sin(t / 9) * .01,
                         "shadow_volatility21": .15 + np.cos(t / 8) * .01,
                         "shadow_drawdown63": -.01}, index=dates)


def strategy(expression=None, **changes):
    return {"factors": [{"name": "trend", "expression": expression or [
            {"op": "feature", "name": "benchmark_close"}], "weight": 1}],
            "lower_threshold": -.5, "upper_threshold": .5, "confirmation_sessions": 2, **changes}


def state(day, previous=.5, review=True, actual=.5, budget=.5):
    return {"date": day, "previous_multiplier": previous, "scheduled_review": review,
            "actual_gross": actual, "effective_gross_budget": budget}


class FactorProgramTests(unittest.TestCase):
    def test_schema_works_with_research_client_and_describes_current_program(self):
        schema = factors.strategy_schema()
        _check_schema(schema)
        self.assertTrue(_matches(strategy(), schema))
        self.assertIn("63", factors.strategy_description()["normalization"])
        altered = strategy()
        altered["factors"][0]["expression"][0]["op"] = "eval"
        self.assertFalse(_matches(altered, schema))

    def test_causal_mean_lag_ratio_and_normalization_have_exact_warmup(self):
        obs = observations()
        program = [{"op": "feature", "name": "benchmark_close"},
                   {"op": "mean", "input": 0, "window": 5},
                   {"op": "lag", "input": 1, "window": 10},
                   {"op": "div", "left": 1, "right": 2}]
        out = factors.compute_factors(obs, strategy(program))
        expected = obs.benchmark_close.rolling(5, min_periods=5).mean()
        expected = expected / expected.shift(10)
        pd.testing.assert_series_equal(out["raw:trend"], expected.rename("raw:trend").rename_axis("date"))
        self.assertTrue(out["factor:trend"].iloc[:76].isna().all())
        self.assertTrue(np.isfinite(out["factor:trend"].iloc[76:]).all())
        trailing = expected.iloc[14:77]
        self.assertAlmostEqual(out["factor:trend"].iloc[76], (trailing.iloc[-1] - trailing.mean()) / trailing.std(ddof=1))

    def test_raw_arithmetic_operators_are_not_code_execution(self):
        obs = observations()
        programs = {
            "add": ([{"op": "feature", "name": "benchmark_close"}, {"op": "constant", "value": 2},
                     {"op": "add", "left": 0, "right": 1}], obs.benchmark_close + 2),
            "sub": ([{"op": "feature", "name": "benchmark_close"}, {"op": "constant", "value": 2},
                     {"op": "sub", "left": 0, "right": 1}], obs.benchmark_close - 2),
            "mul": ([{"op": "feature", "name": "benchmark_close"}, {"op": "constant", "value": -2},
                     {"op": "mul", "left": 0, "right": 1}], obs.benchmark_close * -2),
            "neg": ([{"op": "feature", "name": "benchmark_close"}, {"op": "neg", "input": 0}], -obs.benchmark_close),
            "abs": ([{"op": "feature", "name": "shadow_drawdown63"}, {"op": "abs", "input": 0}], obs.shadow_drawdown63.abs()),
            "std": ([{"op": "feature", "name": "benchmark_close"}, {"op": "std", "input": 0, "window": 5}],
                    obs.benchmark_close.rolling(5, min_periods=5).std(ddof=1)),
        }
        for label, (program, expected) in programs.items():
            with self.subTest(label=label):
                out = factors.compute_factors(obs, strategy(program))
                pd.testing.assert_series_equal(out["raw:trend"], expected.rename("raw:trend").rename_axis("date"))

    def test_future_suffix_cannot_change_past_factors_and_prefix_is_identical(self):
        obs = observations()
        spec = strategy([{"op": "feature", "name": "shadow_return20"},
                         {"op": "std", "input": 0, "window": 20},
                         {"op": "div", "left": 0, "right": 1}])
        original = factors.compute_factors(obs, spec)
        changed = obs.copy()
        changed.iloc[115:] = changed.iloc[115:] * 1000
        altered = factors.compute_factors(changed, spec)
        prefix = factors.compute_factors(obs.iloc[:115], spec)
        pd.testing.assert_frame_equal(original.iloc[:115], altered.iloc[:115])
        pd.testing.assert_frame_equal(original.iloc[:115], prefix)

    def test_zero_divisor_constant_and_nonfinite_inputs_stay_missing(self):
        obs = observations()
        spec = strategy([{"op": "feature", "name": "benchmark_close"},
                         {"op": "constant", "value": 0}, {"op": "div", "left": 0, "right": 1}])
        self.assertTrue(factors.compute_factors(obs, spec).isna().all().all())
        self.assertTrue(factors.compute_factors(obs, strategy([{"op": "feature", "name": "benchmark_vol20"}]))["combination_score"].isna().all())
        obs.loc[obs.index[80], "benchmark_close"] = np.inf
        out = factors.compute_factors(obs, strategy())
        self.assertTrue(out["factor:trend"].iloc[80:143].isna().all())
        self.assertTrue(np.isfinite(out["factor:trend"].iloc[143]))

    def test_weighted_combination_requires_all_factors_and_clips_outliers(self):
        obs = observations()
        spec = strategy()
        spec["factors"].append({"name": "shadow", "expression": [{"op": "feature", "name": "shadow_return20"}], "weight": -.5})
        obs.loc[obs.index[-1], "benchmark_close"] = 1e6
        out = factors.compute_factors(obs, spec)
        expected = (out["factor:trend"] - .5 * out["factor:shadow"]) / 1.5
        pd.testing.assert_series_equal(out.combination_score, expected.rename("combination_score"))
        self.assertEqual(out["factor:trend"].iloc[-1], 3)
        obs.loc[obs.index[90], "shadow_return20"] = np.nan
        changed = factors.compute_factors(obs, spec)
        self.assertTrue(changed.combination_score.iloc[90:153].isna().all())
        self.assertTrue(changed["factor:trend"].iloc[90:153].notna().all())

    def test_signature_ignores_cosmetic_names_and_topological_order(self):
        a = strategy([{"op": "feature", "name": "benchmark_close"}, {"op": "constant", "value": 2},
                      {"op": "add", "left": 0, "right": 1}])
        b = strategy([{"op": "constant", "value": 2.0}, {"op": "feature", "name": "benchmark_close"},
                      {"op": "add", "left": 0, "right": 1}])
        b["factors"][0]["name"] = "renamed"
        self.assertEqual(factors.strategy_signature(a), factors.strategy_signature(b))
        b["upper_threshold"] = 1
        self.assertNotEqual(factors.strategy_signature(a), factors.strategy_signature(b))

    def test_duplicate_expression_is_rejected_despite_changed_name(self):
        spec = strategy()
        spec["factors"].append({**deepcopy(spec["factors"][0]), "name": "renamed", "weight": -1})
        with self.assertRaisesRegex(ValueError, "Duplicate factor"):
            factors.validate_strategy(spec)

    def test_proportional_weights_and_factor_order_have_identical_scores_and_identity(self):
        spec = strategy()
        spec["factors"].extend([
            {"name": "shadow", "expression": [{"op": "feature", "name": "shadow_return20"}], "weight": -.5},
            {"name": "risk", "expression": [{"op": "feature", "name": "shadow_volatility21"}], "weight": .5}])
        changed = deepcopy(spec)
        changed["factors"].reverse()
        for factor in changed["factors"]:
            factor["weight"] *= 2
        self.assertEqual(factors.strategy_signature(spec), factors.strategy_signature(changed))
        original = factors.compute_factors(observations(), spec).combination_score
        reordered = factors.compute_factors(observations(), changed).combination_score
        pd.testing.assert_series_equal(original, reordered, check_exact=True)

    def test_invalid_programs_rejected_before_computation(self):
        programs = [[], [{"op": "constant", "value": 1}], [{"op": "feature", "name": "future_return"}],
                    [{"op": "feature", "name": "benchmark_close", "code": "import os"}],
                    [{"op": "eval", "input": "__import__('os')"}],
                    [{"op": "feature", "name": "benchmark_close"}, {"op": "lag", "input": 0, "window": -1}],
                    [{"op": "feature", "name": "benchmark_close"}, {"op": "lag", "input": 1, "window": 1}],
                    [{"op": "feature", "name": "benchmark_close"}, {"op": "neg", "input": True}],
                    [{"op": "feature", "name": "benchmark_close"}, {"op": "std", "input": 0, "window": 1}],
                    [{"op": "constant", "value": 2}, {"op": "feature", "name": "benchmark_close"}],
                    [{"op": "feature", "name": "benchmark_close"}] * 13]
        for program in programs:
            with self.subTest(program=program), self.assertRaises(ValueError):
                spec = strategy()
                spec["factors"][0]["expression"] = program
                factors.compute_factors(observations(), spec)

    def test_invalid_weights_thresholds_constants_and_extra_fields(self):
        specs = [strategy(lower_threshold=.5), strategy(upper_threshold=float("nan")),
                 strategy(lower_threshold=True), strategy(confirmation_sessions=True),
                 strategy(confirmation_sessions=0), strategy(extra="bad")]
        for weight in (0, True, 3, float("inf")):
            spec = strategy()
            spec["factors"][0]["weight"] = weight
            specs.append(spec)
        for constant in (11, True, float("nan")):
            specs.append(strategy([{"op": "feature", "name": "benchmark_close"},
                                   {"op": "constant", "value": constant}, {"op": "mul", "left": 0, "right": 1}]))
        for name in ("", "a" * 41, "x:y", "../x", "中文"):
            spec = strategy()
            spec["factors"][0]["name"] = name
            specs.append(spec)
        for spec in specs:
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                factors.validate_strategy(spec)

    def test_date_order_duplicates_missing_columns_and_input_mutation(self):
        obs, spec = observations(), strategy()
        original, original_spec = obs.copy(deep=True), deepcopy(spec)
        factors.compute_factors(obs, spec)
        pd.testing.assert_frame_equal(obs, original)
        self.assertEqual(spec, original_spec)
        for altered in (obs.iloc[::-1], pd.concat([obs, obs]), obs.drop(columns="benchmark_close"),
                        obs.set_axis(obs.index.tz_localize("UTC"))):
            with self.assertRaises(ValueError):
                factors.compute_factors(altered, spec)

    def test_diagnostics_are_finite_json_and_count_warmup(self):
        spec = strategy()
        out = factors.compute_factors(observations(100), spec)
        diagnostics = factors.factor_diagnostics(out, spec)
        self.assertEqual(diagnostics["combination_score"]["finite_rows"], 38)
        self.assertEqual(diagnostics["factors"]["trend"]["raw"]["finite_rows"], 100)
        json.dumps(diagnostics, allow_nan=False)


class FactorPolicyTests(unittest.TestCase):
    def test_increases_require_confirmation_review_and_actual_half_stage(self):
        obs = observations()
        policy = factors.FactorStrategyPolicy(obs, strategy())
        days = obs.index[70:76]
        self.assertEqual(policy(state(days[0], previous=0, actual=0, budget=0))["multiplier"], 0)
        self.assertEqual(policy(state(days[1], previous=0, review=False, actual=0, budget=0))["multiplier"], 0)
        self.assertEqual(policy(state(days[2], previous=0, actual=0, budget=0))["multiplier"], .5)
        self.assertEqual(policy(state(days[3], actual=0))["multiplier"], .5)
        self.assertEqual(policy(state(days[4]))["multiplier"], .5)
        self.assertEqual(policy(state(days[5]))["multiplier"], 1)

    def test_reductions_and_market_emergencies_are_immediate(self):
        obs = observations()
        obs.loc[obs.index[80], "benchmark_close"] = 1
        policy = factors.FactorStrategyPolicy(obs, strategy())
        self.assertEqual(policy(state(obs.index[79], previous=1))["multiplier"], 1)
        self.assertEqual(policy(state(obs.index[80], previous=1, review=False))["multiplier"], 0)
        for field, value in (("benchmark_vol20", .40), ("benchmark_drawdown63", -.12)):
            altered = observations()
            altered.loc[altered.index[80], field] = value
            decision = factors.FactorStrategyPolicy(altered, strategy())(state(altered.index[80], previous=1, review=False))
            self.assertEqual(decision, {"multiplier": 0., "reason": "factor_market_emergency"})

    def test_neutral_score_reduces_to_half_and_missing_or_warmup_goes_flat(self):
        obs = observations()
        policy = factors.FactorStrategyPolicy(obs, strategy(lower_threshold=1, upper_threshold=2))
        self.assertEqual(policy(state(obs.index[70], previous=1, review=False))["multiplier"], .5)
        self.assertEqual(factors.FactorStrategyPolicy(obs, strategy())(state(obs.index[10], previous=1))["multiplier"], 0)
        missing = factors.FactorStrategyPolicy(obs, strategy())
        self.assertEqual(missing(state(obs.index[-1] + pd.Timedelta(days=2), previous=1))["multiplier"], 0)
        obs.loc[obs.index[80], "benchmark_vol20"] = np.nan
        self.assertEqual(factors.FactorStrategyPolicy(obs, strategy())(state(obs.index[80], previous=1))["multiplier"], 0)

    def test_gaps_reset_confirmation_and_duplicate_calls_reject(self):
        obs = observations()
        policy = factors.FactorStrategyPolicy(obs, strategy())
        self.assertEqual(policy(state(obs.index[70]))["multiplier"], .5)
        self.assertEqual(policy(state(obs.index[72]))["multiplier"], .5)
        self.assertEqual(policy(state(obs.index[73]))["multiplier"], 1)
        for day in (obs.index[73], obs.index[71]):
            with self.assertRaisesRegex(ValueError, "increasing"):
                policy(state(day))

    def test_future_changes_do_not_change_past_policy_actions(self):
        obs = observations()
        altered = obs.copy()
        altered.iloc[100:] *= 20
        a, b = factors.FactorStrategyPolicy(obs, strategy()), factors.FactorStrategyPolicy(altered, strategy())
        previous = 1
        for day in obs.index[:100]:
            first, second = a(state(day, previous=previous)), b(state(day, previous=previous))
            self.assertEqual(first, second)
            previous = first["multiplier"]

    def test_invalid_account_state_rejects_before_decisions(self):
        obs = observations()
        changes = [{"previous_multiplier": True}, {"previous_multiplier": .7}, {"scheduled_review": 1},
                   {"actual_gross": -.1}, {"actual_gross": float("inf")}, {"effective_gross_budget": True},
                   {"date": "2024-05-01T12:00:00"}, {"date": "2024-05-01T00:00:00Z"}]
        for changed in changes:
            policy = factors.FactorStrategyPolicy(obs, strategy())
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                policy({**state(obs.index[70]), **changed})


if __name__ == "__main__":
    unittest.main()
