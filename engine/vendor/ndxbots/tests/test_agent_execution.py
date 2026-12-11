"""Stage-one exposure control is causal and respects the funded cash ledger."""
from __future__ import annotations

from dataclasses import replace
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from ndxbots.backtest.intraday import (
    ENTRY_POLICY, EXIT_POLICY, IncompleteExecutionError,
    IntradaySimulator, run_intraday_backtest,
)
from test_intraday_engine import fixture, day_ledger, ledger_order, tranche
from test_intraday_hurst import fixture as hurst_fixture, FlatMinuteStore


def run_parts(parts, policy=None, completion_policy="constrained"):
    settings, panel, factors, scored, store = parts
    return run_intraday_backtest(
        settings, panel, factors, scored, minute_store=store,
        exposure_policy=policy, completion_policy=completion_policy,
    )


class ConstrainedCompletionTests(unittest.TestCase):
    def execute(self, simulator, cash, quantities, orders):
        return simulator._execute_day(1, cash, np.asarray(quantities, float), orders, {},
                                      ENTRY_POLICY, EXIT_POLICY, 0., "budget")

    def test_high_gross_zero_funding_rejected_without_claiming_target_fulfilled(self):
        parts = (*hurst_fixture((.8,) * 5), FlatMinuteStore())
        with self.assertRaises(IncompleteExecutionError):
            run_parts(parts, completion_policy="strict")
        result = run_parts(parts)
        initial, rejected = result["completion"].iloc[0], result["completion"].iloc[-1]
        self.assertEqual(initial.execution_status, "capped")
        self.assertEqual(initial.completion_reason, "cash_cap")
        self.assertTrue(initial.complete)  # Entire funded budget was spent.
        self.assertFalse(initial.requested_budget_fulfilled)
        self.assertEqual(initial.requested_budget, 1_300.)
        self.assertEqual(initial.funded_budget, 1_000.)
        self.assertEqual(initial.spent_notional, 1_000.)
        self.assertEqual(rejected.execution_status, "rejected")
        self.assertEqual(rejected.completion_reason, "cash_unavailable")
        self.assertFalse(rejected.complete)
        self.assertFalse(rejected.requested_budget_fulfilled)
        self.assertAlmostEqual(rejected.requested_budget, 300.)
        self.assertEqual(rejected.funded_budget, 0.)
        self.assertEqual(rejected.spent_notional, 0.)
        self.assertEqual(result["audit"]["execution_failure_rows"], 0)
        self.assertEqual(result["audit"]["rejected_order_rows"], 1)
        self.assertTrue(result["curve"].cash.ge(0).all())
        self.assertTrue(result["curve"].gross_exp.le(1).all())
        self.assertTrue(result["curve"].gross_target.eq(1.3).all())

    def test_slot_cap_is_rejected_even_when_cash_is_available(self):
        simulator = day_ledger({("US.B", "entry"): [tranche(600)]})
        cash, quantity, fills, completed = self.execute(
            simulator, 100., [1., 0., 1.], [ledger_order(1, 1.)])
        self.assertEqual(cash, 100.)
        np.testing.assert_array_equal(quantity, [1., 0., 1.])
        self.assertEqual(fills, [])
        self.assertEqual(completed[0]["execution_status"], "rejected")
        self.assertEqual(completed[0]["completion_reason"], "holding_limit")
        self.assertFalse(completed[0]["complete"])

    def test_funded_but_unspent_budget_remains_a_failure(self):
        # An execution schedule accidentally loses its second half. Funding was
        # reserved, so this cannot be excused as an intentional cash rejection.
        simulator = day_ledger({("US.A", "entry"): [tranche(600, .5)]})
        _, _, _, completed = self.execute(simulator, 100., [0., 0., 0.], [ledger_order(0, 1.)])
        row = completed[0]
        self.assertEqual(row["funded_budget"], 100.)
        self.assertEqual(row["spent_notional"], 50.)
        self.assertEqual(row["execution_status"], "failed")
        self.assertEqual(row["completion_reason"], "funded_budget_unspent")
        result = {"audit": {"incomplete_order_rows": 1}, "completion": pd.DataFrame(completed)}
        with patch.object(IntradaySimulator, "simulate", return_value=result), \
             self.assertRaisesRegex(IncompleteExecutionError, "funded_budget_unspent"):
            run_parts(fixture())

    def test_partial_cover_and_unfunded_reversal_remain_failure(self):
        simulator = day_ledger({("US.A", "exit"): [tranche(570)],
                                ("US.A", "entry"): [tranche(600)]})
        _, quantity, _, completed = self.execute(
            simulator, 40., [-1., 0., 0.], [ledger_order(0, 1.)])
        self.assertAlmostEqual(quantity[0], -.6)
        self.assertEqual(completed[0]["funded_budget"], 0.)
        self.assertEqual(completed[0]["execution_status"], "failed")
        self.assertEqual(completed[0]["completion_reason"], "exit_incomplete")
        result = {"audit": {"incomplete_order_rows": 1}, "completion": pd.DataFrame(completed)}
        with patch.object(IntradaySimulator, "simulate", return_value=result), \
             self.assertRaisesRegex(IncompleteExecutionError, "exit_incomplete"):
            run_parts(fixture())

    def test_late_funded_entry_remains_a_failure(self):
        simulator = day_ledger({("US.A", "exit"): [tranche(960)],
                                ("US.B", "entry"): [tranche(570)]})
        _, _, _, completed = self.execute(simulator, 0., [1., 0., 1.],
                                         [ledger_order(0, 0.), ledger_order(1, 1.)])
        self.assertEqual(completed[1]["execution_status"], "failed")
        self.assertEqual(completed[1]["completion_reason"], "deadline_missed")

    def test_invalid_prices_and_missing_data_cannot_be_excused_as_constraints(self):
        for price in [0., -1., np.nan, np.inf]:
            simulator = day_ledger({("US.A", "entry"): [tranche(600, price=price)]})
            with self.subTest(price=price), self.assertRaisesRegex(ValueError, "invalid execution"):
                self.execute(simulator, 0., [0., 0., 0.], [ledger_order(0, 1.)])
        with self.assertRaisesRegex(ValueError, "minute data absent"):
            run_parts(fixture(frames={}))


class ExposurePolicyTests(unittest.TestCase):
    def test_always_one_matches_baseline_including_constrained_cash_ledger(self):
        parts = (*hurst_fixture((.8,) * 8, cost=10.), FlatMinuteStore())
        baseline = run_parts(parts)
        always_one = run_parts(parts, lambda state: {"multiplier": 1., "reason": "baseline"})
        for name in ["curve", "fills", "holdings", "targets", "completion", "decisions", "logs"]:
            pd.testing.assert_frame_equal(baseline[name], always_one[name])
        self.assertEqual(baseline["audit"], always_one["audit"])

    def test_half_is_applied_once_and_cut_is_urgent_on_next_session(self):
        days = pd.bdate_range("2024-01-02", periods=6)
        result = run_parts(fixture(days=days), lambda state: {
            "multiplier": 1. if state["date"] == days[0] else .5, "reason": "test_cut"})
        exits = result["fills"].loc[result["fills"].action.eq("exit")]
        self.assertEqual(len(exits), 1)
        self.assertEqual(exits.signal_date.iloc[0], days[1])
        self.assertEqual(exits.date.iloc[0], days[2])
        self.assertEqual(exits.time.iloc[0], 570)
        self.assertAlmostEqual(exits.quantity.iloc[0], -50.)
        np.testing.assert_allclose(result["holdings"].quantity, [100., 50., 50., 50., 50.])
        np.testing.assert_allclose(result["curve"].gross_target, 1.)
        np.testing.assert_allclose(result["curve"].agent_target_gross, [1., .5, .5, .5, .5, .5])

    def test_decisions_preserve_observed_budget_separately_from_next_budget(self):
        days = pd.bdate_range("2024-01-02", periods=4)
        observed = []

        def policy(state):
            observed.append(state["effective_gross_budget"])
            return {"multiplier": 1. if state["date"] == days[0] else .5,
                    "reason": "test_cut"}

        result = run_parts(fixture(days=days), policy)
        decisions = result["decisions"]
        np.testing.assert_allclose(decisions.effective_gross_budget, observed)
        self.assertEqual(decisions.effective_gross_budget.iloc[1], 1.)
        self.assertEqual(decisions.next_effective_gross_budget.iloc[1], .5)
        self.assertEqual(decisions.effective_gross_budget.iloc[2], .5)

    def test_zero_to_one_midweek_waits_for_review_then_t_plus_one(self):
        days = pd.bdate_range("2024-01-02", periods=6)
        result = run_parts(fixture(days=days), lambda state: {
            "multiplier": 0. if state["date"] == days[1] else 1., "reason": "recovery"})
        fills = result["fills"]
        self.assertEqual(fills.date.tolist(), [days[1], days[2], days[4]])
        self.assertEqual(fills.action.tolist(), ["entry", "exit", "entry"])
        self.assertEqual(fills.time.tolist(), [600, 570, 600])
        self.assertEqual(fills.signal_date.iloc[-1], days[3])  # Friday review.
        self.assertEqual(result["curve"].n_hold.iloc[2], 0)   # Thursday recovery decision.
        self.assertEqual(result["curve"].n_hold.iloc[3], 0)   # Friday signal only.
        self.assertEqual(result["decisions"].previous_multiplier.iloc[2], 0.)

    def test_callback_observes_its_own_post_fill_account_and_drawdown(self):
        days = pd.bdate_range("2024-01-02", periods=6)
        states = []

        def policy(state):
            states.append(state)
            return {"multiplier": .5, "reason": "half_account"}

        parts = fixture(days=days, prices=[10., 10., 8., 8., 16., 16.])
        result = run_parts(parts, policy)
        observed = pd.DataFrame(states)
        np.testing.assert_allclose(observed.nav, result["curve"].equity)
        np.testing.assert_allclose(observed.cash, result["curve"].cash)
        np.testing.assert_allclose(observed.actual_gross, result["curve"].gross_exp)
        np.testing.assert_allclose(observed.drawdown,
                                   result["curve"].equity / result["curve"].equity.cummax() - 1.)
        self.assertAlmostEqual(observed.nav.iloc[2], 900.)  # Full account would be 800.
        self.assertAlmostEqual(observed.drawdown.iloc[2], -.1)
        self.assertEqual(observed.cash.iloc[1], 500.)  # Callback runs after entry fills.
        self.assertTrue(all("regime_diagnostics" in state for state in states))

    def test_future_factor_regime_and_price_suffix_does_not_change_prior_decisions(self):
        days = pd.bdate_range("2024-01-02", periods=6)
        cutoff = days[3]

        def run_changed(changed):
            parts = list(fixture(days=days, prices=[10.] * 3 + ([90.] * 3 if changed else [10.] * 3)))
            factors = parts[2].copy()
            factors["my_hurst_126"] = .8
            benchmark = pd.DataFrame({"date": days, "code": "US.QQQ", "my_atr_pct_20": .1,
                                      "my_hurst_126": [.65] * 3 + ([.8] * 3 if changed else [.65] * 3)})
            parts[2] = pd.concat([factors, benchmark], ignore_index=True)
            parts[0] = replace(parts[0], use_gross_ladder=True)
            gross = pd.Series([1.] * 3 + ([.6] * 3 if changed else [1.] * 3), index=days)
            diagnostics = pd.DataFrame({"date": days, "gross_target": gross.to_numpy(),
                "gross_reason": "test", "gross_data_fallback": False,
                "regime_data_valid": True, "regime_quality_known": True,
                "regime_data_reason": "test", "sentiment": gross.to_numpy()})
            with patch("ndxbots.backtest.intraday.load_regime_table", return_value=pd.DataFrame()), \
                 patch("ndxbots.backtest.intraday.gross_by_date", return_value=gross), \
                 patch("ndxbots.backtest.intraday.exposure_by_date", return_value=diagnostics):
                return run_parts(tuple(parts), lambda state: {
                    "multiplier": .5 if state["sentiment"] < .8 else 1., "reason": "current_regime"})

        baseline, changed = run_changed(False), run_changed(True)
        for name in ["curve", "targets", "holdings", "decisions", "fills", "completion"]:
            pd.testing.assert_frame_equal(
                baseline[name].loc[baseline[name].date.lt(cutoff)].reset_index(drop=True),
                changed[name].loc[changed[name].date.lt(cutoff)].reset_index(drop=True))

    def test_invalid_actions_and_reasons_are_rejected(self):
        for value in [-1, .25, 2, np.nan, np.inf, True, "0.5", None]:
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "exactly 0"):
                run_parts(fixture(), lambda state: {"multiplier": value, "reason": "invalid"})
        with self.assertRaisesRegex(ValueError, "nonempty string"):
            run_parts(fixture(), lambda state: {"multiplier": 1., "reason": ""})
        with self.assertRaisesRegex(ValueError, "completion_policy"):
            run_parts(fixture(), completion_policy="ignore")


if __name__ == "__main__":
    unittest.main()
