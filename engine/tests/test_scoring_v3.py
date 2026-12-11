"""Independent arithmetic and cohort-boundary tests for v0.3 scoring."""
from copy import deepcopy
import math
import unittest

import numpy as np
import pandas as pd

from early_winter.scoring_v3 import (
    DEFAULT_SCORING_PROTOCOL, score_curve_v3, score_group_v3, validate_scoring_protocol,
)


def curve_from_returns(returns, initial=100.0):
    values = np.asarray(returns, dtype=float)
    return pd.DataFrame({"date": pd.bdate_range("2024-01-02", periods=len(values)),
                         "equity": initial * np.cumprod(1.0 + values)})


def metric_row(sharpe=1., drawdown=.1, underwater=10, total_return=.2,
               positive_ratio=.5, volatility=.2, nonpositive=2):
    return {"sessions": 252, "sharpe": sharpe, "drawdown_magnitude": drawdown,
            "max_underwater_sessions": underwater, "total_return": total_return,
            "positive_period_ratio": positive_ratio, "net_return_volatility": volatility,
            "longest_nonpositive_periods": nonpositive, "stability_complete_periods": 12}


class RawMetricTests(unittest.TestCase):
    def test_protocol_has_approved_weights_and_no_fixed_performance_bounds(self):
        spec = validate_scoring_protocol()
        self.assertEqual(spec["weights"], {"sharpe": .35, "drawdown": .25, "return": .25, "stability": .15})
        self.assertEqual(spec["period_sessions"], 21)
        self.assertNotIn("cagr_bounds", spec)
        self.assertNotIn("stability_max_drawdown", spec)
        spec["drawdown_components"].clear()
        self.assertEqual(len(DEFAULT_SCORING_PROTOCOL["drawdown_components"]), 2)
        for mutation in ({"annualization": True}, {"period_sessions": 0},
                         {"sharpe_volatility_floor": -1}, {"new_field": 1},
                         {"weights": {"sharpe": 1}}, {"normalization": "fixed_bounds"}):
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                validate_scoring_protocol({**deepcopy(DEFAULT_SCORING_PROTOCOL), **mutation})

    def test_raw_excess_sharpe_and_net_volatility_are_different_statistics(self):
        curve = curve_from_returns([.1, -.1, .1, -.1])
        spec = {**deepcopy(DEFAULT_SCORING_PROTOCOL), "annualization": 4, "period_sessions": 2}
        result = score_curve_v3(curve, 100, spec, risk_free_daily=[.01] * 4)
        expected_std = math.sqrt(.04 / 3)
        self.assertAlmostEqual(result["sharpe"], -.01 / expected_std * 2)
        self.assertAlmostEqual(result["net_return_volatility"], expected_std * 2)
        self.assertAlmostEqual(result["total_return"], -.0199)
        self.assertAlmostEqual(result["drawdown_magnitude"], .109)
        self.assertIsNone(result["score"])
        self.assertTrue(result["requires_group_scaling"])
        self.assertEqual(result["risk_free_assumption"], "supplied_aligned_daily_returns")

    def test_costs_and_initial_mark_are_not_lost_or_double_counted(self):
        curve = pd.DataFrame({"equity": [80., 90.], "cost": [2., 3.],
                              "turnover": [100., 50.], "gross_exp": [.5, .7]})
        spec = {**deepcopy(DEFAULT_SCORING_PROTOCOL), "annualization": 2}
        result = score_curve_v3(curve, 100., spec)
        self.assertAlmostEqual(result["drawdown_magnitude"], .20)
        self.assertAlmostEqual(result["total_return"], -.10)
        self.assertEqual(result["max_underwater_sessions"], 2)
        self.assertEqual(result["total_costs"], 5.)
        self.assertEqual(result["ending_equity"], 90.)

    def test_underwater_duration_includes_unrecovered_terminal_run(self):
        result = score_curve_v3(pd.DataFrame({"equity": [90., 100., 110., 100., 105., 109.]}), 100.)
        self.assertEqual(result["max_underwater_sessions"], 3)
        never_underwater = score_curve_v3(pd.DataFrame({"equity": [100., 101., 101.]}), 100.)
        self.assertEqual(never_underwater["max_underwater_sessions"], 0)

    def test_complete_periods_use_true_previous_mark_and_ignore_only_tail(self):
        curve = pd.DataFrame({"equity": [95., 90., 94.5, 99.225, 60.]})
        spec = {**deepcopy(DEFAULT_SCORING_PROTOCOL), "annualization": 5, "period_sessions": 2}
        result = score_curve_v3(curve, 100., spec)
        self.assertEqual(result["stability_complete_periods"], 2)
        self.assertEqual(result["stability_positive_periods"], 1)
        self.assertEqual(result["positive_period_ratio"], .5)
        self.assertEqual(result["longest_nonpositive_periods"], 1)
        self.assertEqual(result["stability_excluded_tail_sessions"], 1)
        self.assertEqual(result["stability_periods"][1]["initial_equity"], 90.)
        self.assertAlmostEqual(result["stability_periods"][1]["total_return"], .1025)
        self.assertAlmostEqual(result["total_return"], -.40)

    def test_default_periods_are_21_sessions_and_zero_periods_count_nonpositive(self):
        returns = [0.] * 115
        returns[20], returns[62], returns[104], returns[114] = .1, -.1, .1, -.5
        result = score_curve_v3(curve_from_returns(returns), 100.)
        self.assertEqual(result["stability_complete_periods"], 5)
        self.assertEqual(result["positive_period_ratio"], .4)
        self.assertEqual(result["longest_nonpositive_periods"], 3)
        self.assertEqual(result["stability_excluded_tail_sessions"], 10)

    def test_stability_uses_net_positive_return_not_risk_free_excess(self):
        spec = {**deepcopy(DEFAULT_SCORING_PROTOCOL), "period_sessions": 2}
        result = score_curve_v3(curve_from_returns([.01, .01]), 100., spec, [.02, .02])
        self.assertEqual(result["positive_period_ratio"], 1.)
        self.assertEqual(result["longest_nonpositive_periods"], 0)

    def test_dated_rates_accept_curve_csv_strings_but_cannot_fill_or_reorder(self):
        curve = curve_from_returns([.01, -.01, .02])
        rates = pd.Series([.0001] * 3, index=curve.date)
        curve["date"] = curve.date.dt.strftime("%Y-%m-%d")
        result = score_curve_v3(curve, 100., risk_free_daily=rates)
        self.assertEqual(result["risk_free_assumption"], "supplied_aligned_daily_returns")
        for value in (rates.iloc[::-1], rates.iloc[:2], [.01, np.nan, .01],
                      [.01, -1., .01], np.ones((3, 1))):
            with self.subTest(kind=type(value).__name__), self.assertRaises(ValueError):
                score_curve_v3(curve, 100., risk_free_daily=value)

    def test_near_zero_volatility_sharpe_remains_undefined(self):
        for returns in ([0.] * 252, [.001] * 252, [.001, .001 + 1e-14] * 126):
            with self.subTest(first=returns[0]):
                result = score_curve_v3(curve_from_returns(returns), 100.)
                self.assertIsNone(result["sharpe"])
                self.assertFalse(result["sharpe_defined"])


class GroupScoreTests(unittest.TestCase):
    def test_minmax_inversion_equal_subweights_and_final_weights(self):
        a = metric_row(sharpe=2., drawdown=.2, underwater=5, total_return=.4,
                       positive_ratio=.8, volatility=.4, nonpositive=3)
        b = metric_row(sharpe=1., drawdown=.1, underwater=10, total_return=.2,
                       positive_ratio=.4, volatility=.2, nonpositive=1)
        scored = score_group_v3([a, b])
        self.assertEqual(scored[0]["component_scores"]["drawdown"], 50.)
        self.assertAlmostEqual(scored[0]["component_scores"]["stability"], 100 / 3)
        self.assertAlmostEqual(scored[0]["score"], 35 + 12.5 + 25 + 5)
        self.assertAlmostEqual(scored[1]["score"], 12.5 + 10)
        self.assertNotIn("score", a)
        self.assertNotIn("component_scores", b)
        self.assertEqual(scored[0]["group_normalization"]["cohort_size"], 2)

    def test_equal_finite_metrics_are_neutral_not_best(self):
        scored = score_group_v3([metric_row(), metric_row()])
        for row in scored:
            self.assertEqual(set(row["submetric_scores"].values()), {50.})
            self.assertEqual(row["score"], 50.)

    def test_undefined_sharpe_gets_zero_and_does_not_affect_finite_range(self):
        scored = score_group_v3([metric_row(sharpe=None), metric_row(sharpe=1.), metric_row(sharpe=2.)])
        self.assertEqual([row["component_scores"]["sharpe"] for row in scored], [0., 0., 100.])
        self.assertEqual(scored[0]["group_normalization"]["ranges"]["sharpe"]["finite_count"], 2)
        all_undefined = score_group_v3([metric_row(sharpe=None), metric_row(sharpe=None)])
        self.assertEqual(all_undefined[0]["component_scores"]["sharpe"], 0.)

    def test_return_component_uses_cumulative_net_return_not_cagr(self):
        a, b = metric_row(total_return=.2), metric_row(total_return=.1)
        a["cagr"], b["cagr"] = -.9, 100.
        scored = score_group_v3([a, b])
        self.assertEqual([row["component_scores"]["return"] for row in scored], [100., 0.])

    def test_group_scores_are_cohort_relative_and_do_not_mutate_inputs(self):
        a, b, c = metric_row(sharpe=1.), metric_row(sharpe=2.), metric_row(sharpe=3.)
        self.assertEqual(score_group_v3([a, b])[1]["component_scores"]["sharpe"], 100.)
        self.assertEqual(score_group_v3([a, b, c])[1]["component_scores"]["sharpe"], 50.)
        self.assertEqual(a, metric_row(sharpe=1.))

    def test_short_period_stability_is_undefined_and_invalid_for_selection(self):
        raw = score_curve_v3(curve_from_returns([.01, -.01]), 100.)
        self.assertEqual(raw["risk_free_assumption"], "zero_rate_research_assumption")
        self.assertEqual(raw["stability_complete_periods"], 0)
        self.assertIsNone(raw["positive_period_ratio"])
        scored = score_group_v3([raw])[0]
        self.assertEqual(scored["component_scores"]["stability"], 0.)
        self.assertFalse(scored["score_valid_for_selection"])
        self.assertFalse(scored["requires_group_scaling"])

    def test_flattened_rows_accept_explicit_protocol_and_preserve_metadata(self):
        raw = score_curve_v3(curve_from_returns([.01, -.01] * 21), 100.)
        flat = {key: value for key, value in raw.items() if not isinstance(value, (dict, list))}
        flat["candidate_id"] = "candidate"
        scored = score_group_v3([flat], DEFAULT_SCORING_PROTOCOL)[0]
        self.assertEqual(scored["candidate_id"], "candidate")
        self.assertEqual(scored["period_start"], raw["period_start"])
        self.assertTrue(scored["score_valid_for_selection"])

    def test_group_rejects_different_periods_and_nonfinite_raw_metrics(self):
        for mutation in ({"sessions": 21}, {"sharpe": float("nan")},
                         {"total_return": float("inf")}, {"stability_complete_periods": -1},
                         {"period_start": "2024-01-03"}):
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                score_group_v3([metric_row(), {**metric_row(), **mutation}])
        for rows in ([], [{}]):
            with self.assertRaises(ValueError):
                score_group_v3(rows)


if __name__ == "__main__":
    unittest.main()
