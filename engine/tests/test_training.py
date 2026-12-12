"""Stage-two protocol, scoring, causal routing, and real account continuity checks."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest

import numpy as np
import pandas as pd

from early_winter.policies import FixedPolicy
from early_winter.training import (
    DEFAULT_PROTOCOL, BootstrapThenPolicy, FrozenWalkForwardPolicy,
    build_candidates, build_folds, rank_candidates, score_curve, validate_protocol,
)
from ndxbots.backtest.intraday import IntradaySimulator, run_intraday_backtest
from vendor.ndxbots.tests.test_intraday_engine import fixture


def observations(dates, volatility=.22):
    return pd.DataFrame({
        "benchmark_close": 101., "benchmark_ma60": 100.,
        "benchmark_vol20": volatility, "benchmark_drawdown63": -.01,
    }, index=dates)


def selected(folds, candidate_ids):
    known = {row["candidate_id"]: row for row in build_candidates()}
    return {fold["fold_id"]: deepcopy(known[cid])
            for fold, cid in zip(folds, candidate_ids)}


class FrozenProtocolTests(unittest.TestCase):
    def test_default_has_24_unique_deterministic_candidates_and_is_detached(self):
        original = deepcopy(DEFAULT_PROTOCOL)
        candidates = build_candidates()
        self.assertEqual(len(candidates), 24)
        self.assertEqual([row["candidate_id"] for row in candidates],
                         [f"c{index:03d}" for index in range(1, 25)])
        self.assertEqual(len({tuple(row["parameters"].values()) for row in candidates}), 24)
        self.assertEqual(candidates[0]["parameters"], {
            "reduce_volatility": .20, "stop_volatility": .35,
            "reduce_drawdown": -.04, "stop_drawdown": -.10,
        })
        self.assertEqual(candidates[-1]["parameters"], {
            "reduce_volatility": .30, "stop_volatility": .40,
            "reduce_drawdown": -.06, "stop_drawdown": -.12,
        })
        candidates[0]["parameters"]["stop_volatility"] = 99
        checked = validate_protocol(DEFAULT_PROTOCOL)
        checked["candidate_grid"]["reduce_volatility"].append(.31)
        self.assertEqual(DEFAULT_PROTOCOL, original)
        self.assertEqual(build_candidates()[0]["parameters"]["stop_volatility"], .35)

    def test_invalid_protocols_cannot_silently_change_experiment(self):
        mutations = [
            lambda p: p.update(objective="validation_return"),
            lambda p: p.update(initial_train_sessions=True),
            lambda p: p.update(validation_sessions=0),
            lambda p: p.update(annualization=252.5),
            lambda p: p.update(include_tail="yes"),
            lambda p: p["feature_windows"].update(drawdown=126),
            lambda p: p["tie_break"].reverse(),
            lambda p: p["candidate_grid"].update(stop_volatility=[float("nan")]),
            lambda p: p["candidate_grid"].update(stop_volatility=[True]),
            lambda p: p["candidate_grid"].update(stop_volatility=[.35, .35]),
            lambda p: p["candidate_grid"].update(stop_volatility=[]),
            lambda p: p["candidate_grid"].update(stop_volatility=[.10]),
            lambda p: p["candidate_grid"].update(stop_drawdown=[-.01]),
            lambda p: p["candidate_grid"].update(reduce_volatility=[.20, .21, .22, .23]),
            lambda p: p.update(unrecorded_option=True),
        ]
        for index, mutate in enumerate(mutations):
            with self.subTest(index=index):
                protocol = deepcopy(DEFAULT_PROTOCOL)
                mutate(protocol)
                with self.assertRaises(ValueError):
                    validate_protocol(protocol)

    def test_527_sessions_form_expanding_prefixes_and_all_validation_days_once(self):
        dates = pd.bdate_range("2024-01-02", periods=527)
        folds = build_folds(dates)
        self.assertEqual([f["train_sessions"] for f in folds], [252, 315, 378, 441, 504])
        self.assertEqual([f["validation_sessions"] for f in folds], [63, 63, 63, 63, 23])
        self.assertEqual([f["is_partial"] for f in folds], [False] * 4 + [True])
        validation_indices = []
        for fold in folds:
            self.assertEqual(fold["train_start_index"], 0)
            self.assertEqual(fold["train_end_index"] + 1, fold["validation_start_index"])
            self.assertLess(pd.Timestamp(fold["train_end"]), pd.Timestamp(fold["validation_start"]))
            validation_indices.extend(range(fold["validation_start_index"],
                                            fold["validation_end_index"] + 1))
        self.assertEqual(validation_indices, list(range(252, 527)))
        self.assertEqual(len(build_folds(dates, include_tail=False)), 4)

    def test_no_validation_or_invalid_session_order_is_rejected(self):
        dates = pd.bdate_range("2024-01-02", periods=252)
        bad_inputs = [dates, dates[::-1], dates.append(dates[-1:]),
                      pd.DatetimeIndex(["2024-01-02", "2024-01-03 12:00"])]
        for values in bad_inputs:
            with self.subTest(length=len(values)), self.assertRaises(ValueError):
                build_folds(values)
        with self.assertRaises(ValueError):
            build_folds(pd.bdate_range("2024-01-02", periods=253), include_tail=False)


class TrainingScoreTests(unittest.TestCase):
    def test_initial_mark_counts_in_drawdown_and_costs_are_not_subtracted_twice(self):
        curve = pd.DataFrame({"equity": [80., 90.], "cost": [2., 3.],
                              "turnover": [100., 50.], "gross_exp": [.5, .7]})
        metrics = score_curve(curve, initial_equity=100., annualization=2)
        self.assertAlmostEqual(metrics["cagr"], -.10)
        self.assertAlmostEqual(metrics["max_drawdown"], -.20)
        self.assertAlmostEqual(metrics["score"], -.30)
        self.assertEqual(metrics["total_costs"], 5.)
        self.assertEqual(metrics["total_turnover"], 150.)
        self.assertAlmostEqual(metrics["average_close_gross"], .6)
        expensive = curve.copy()
        expensive["cost"] = [200., 300.]
        self.assertEqual(score_curve(expensive, 100., 2)["score"], metrics["score"])

    def test_validation_denominator_is_the_previous_close_not_original_cash(self):
        curve = pd.DataFrame({"equity": [180., 220.]})
        metrics = score_curve(curve, initial_equity=200., annualization=2)
        self.assertAlmostEqual(metrics["total_return"], .10)
        self.assertAlmostEqual(metrics["drawdown_magnitude"], .10)
        self.assertAlmostEqual(metrics["score"], 0.)

    def test_invalid_equity_and_metrics_fail_instead_of_producing_a_winner(self):
        for values in ([], [0.], [-1.], [float("nan")], [float("inf")]):
            with self.subTest(values=values), self.assertRaises(ValueError):
                score_curve(pd.DataFrame({"equity": values}), 100.)
        with self.assertRaises(ValueError):
            score_curve(pd.DataFrame({"equity": [100.], "cost": [-1.]}), 100.)
        with self.assertRaises(ValueError):
            rank_candidates([{"candidate_id": "bad", "score": float("nan"),
                              "drawdown_magnitude": .1, "total_turnover": 1.}])

    def test_ranking_uses_training_score_then_frozen_tiebreak_only(self):
        rows = [
            {"candidate_id": "c004", "score": .4, "drawdown_magnitude": .2,
             "total_turnover": 3., "validation_score": 999.},
            {"candidate_id": "c003", "score": .4, "drawdown_magnitude": .1,
             "total_turnover": 2., "validation_score": -999.},
            {"candidate_id": "c002", "score": .4, "drawdown_magnitude": .1,
             "total_turnover": 1., "validation_score": 0.},
            {"candidate_id": "c001", "score": .4 + 1e-14, "drawdown_magnitude": .1,
             "total_turnover": 1., "validation_score": -100.},
            {"candidate_id": "c005", "score": .5, "drawdown_magnitude": .5,
             "total_turnover": 10., "validation_score": -1000.},
        ]
        before = deepcopy(rows)
        expected = ["c005", "c001", "c002", "c003", "c004"]
        self.assertEqual([r["candidate_id"] for r in rank_candidates(rows)], expected)
        self.assertEqual(rows, before)
        for row in rows:
            row["validation_score"] *= -100
        self.assertEqual([r["candidate_id"] for r in rank_candidates(rows[::-1])], expected)


class FrozenRoutingTests(unittest.TestCase):
    def setUp(self):
        self.dates = pd.bdate_range("2024-01-02", periods=7)
        self.folds = build_folds(self.dates, 2, 2)
        self.selections = selected(self.folds, ["c001", "c017", "c017"])

    def test_parameters_are_frozen_for_each_block_and_copied_at_construction(self):
        policy = FrozenWalkForwardPolicy(observations(self.dates), self.folds, self.selections)
        self.selections["fold01"]["parameters"]["reduce_volatility"] = .31
        self.folds[0]["validation_end"] = "2099-01-01"
        decisions = [policy({"date": day}) for day in self.dates]
        self.assertEqual([d["multiplier"] for d in decisions], [1., 1., .5, .5, 1., 1., 1.])
        self.assertIn("fold01;c001;trained_through=2024-01-03", decisions[2]["reason"])
        self.assertIn("fold02;c017;trained_through=2024-01-05", decisions[4]["reason"])
        provenance = policy.provenance(self.dates)
        self.assertEqual(provenance.phase.tolist(), ["bootstrap"] * 2 + ["validation"] * 5)
        self.assertEqual(provenance.candidate_id.iloc[2:].tolist(),
                         ["c001", "c001", "c017", "c017", "c017"])
        for row in provenance.loc[provenance.phase.eq("validation")].itertuples():
            self.assertLess(pd.Timestamp(row.training_cutoff), row.date)
        metadata = policy.policy_for_date(self.dates[2])
        metadata["parameters"]["stop_volatility"] = 0
        self.assertEqual(policy.policy_for_date(self.dates[2])["parameters"]["stop_volatility"], .35)

    def test_future_observations_do_not_change_earlier_decisions(self):
        first = observations(self.dates)
        changed = first.copy()
        changed.loc[self.dates[4]:, "benchmark_vol20"] = .99
        p1 = FrozenWalkForwardPolicy(first, self.folds, self.selections)
        p2 = FrozenWalkForwardPolicy(changed, self.folds, self.selections)
        self.assertEqual([p1({"date": d}) for d in self.dates[:4]],
                         [p2({"date": d}) for d in self.dates[:4]])
        self.assertNotEqual(p1({"date": self.dates[4]}), p2({"date": self.dates[4]}))

    def test_unknown_candidates_noncausal_folds_and_uncovered_dates_are_rejected(self):
        bad = deepcopy(self.selections)
        bad["fold01"]["parameters"]["reduce_volatility"] = .21
        with self.assertRaises(ValueError):
            FrozenWalkForwardPolicy(observations(self.dates), self.folds, bad)
        bad_folds = deepcopy(self.folds)
        bad_folds[0]["train_end"] = bad_folds[0]["validation_start"]
        with self.assertRaises(ValueError):
            FrozenWalkForwardPolicy(observations(self.dates), bad_folds, self.selections)
        policy = FrozenWalkForwardPolicy(observations(self.dates), self.folds, self.selections)
        with self.assertRaises(ValueError):
            policy({"date": self.dates[-1] + pd.Timedelta(days=1)})

    def test_controls_share_bootstrap_and_receive_actual_account_state(self):
        received = []

        def control(state):
            received.append(state.copy())
            return {"multiplier": .5, "reason": "control"}

        policy = BootstrapThenPolicy(self.dates[1], control)
        self.assertEqual(policy({"date": self.dates[1], "cash": 15.})["multiplier"], 1.)
        self.assertEqual(received, [])
        self.assertEqual(policy({"date": self.dates[2], "cash": 37., "nav": 91.})["multiplier"], .5)
        self.assertEqual(received, [{"date": self.dates[2], "cash": 37., "nav": 91.}])
        self.assertEqual(policy.policy_for_date(self.dates[1])["phase"], "bootstrap")
        self.assertEqual(policy.policy_for_date(self.dates[2])["phase"], "validation")


class WalkForwardAccountTests(unittest.TestCase):
    def test_pending_last_fold_order_executes_t_plus_one_despite_new_policy(self):
        days = pd.bdate_range("2024-01-02", periods=7)
        folds = build_folds(days, initial_train_sessions=2, validation_sessions=2)
        obs = observations(days, volatility=[.10, .10, .10, .22, .22, .22, .22])
        policy = FrozenWalkForwardPolicy(obs, folds, selected(folds, ["c001", "c017", "c017"]))
        settings, panel, factors, scored, store = fixture(days=days)
        result = run_intraday_backtest(settings, panel, factors, scored, minute_store=store,
                                      completion_policy="constrained", exposure_policy=policy)
        fills = result["fills"]
        # Friday's half-exposure instruction survives Monday's newly selected
        # full-exposure policy. Monday cannot cancel a fill already due at open.
        self.assertEqual(fills.date.tolist(), [days[1], days[4], days[6]])
        self.assertEqual(fills.signal_date.tolist(), [days[0], days[3], days[5]])
        self.assertEqual(fills.action.tolist(), ["entry", "exit", "entry"])
        np.testing.assert_allclose(fills.quantity, [100., -50., 50.])
        np.testing.assert_allclose(result["curve"].cash, [1000., 0., 0., 0., 500., 500., 0.])
        np.testing.assert_allclose(result["curve"].equity, [1000.] * 7)
        self.assertEqual(result["decisions"].multiplier.iloc[4], 1.)
        self.assertEqual(result["decisions"].previous_multiplier.iloc[4], .5)
        self.assertEqual(result["decisions"].actual_gross.iloc[4], .5)
        self.assertEqual(result["audit"]["execution_failure_rows"], 0)

    def test_first_validation_day_keeps_bootstrap_pending_buy_and_account(self):
        days = pd.bdate_range("2024-01-02", periods=4)
        settings, panel, factors, scored, store = fixture(days=days)
        results = []
        for action in (0, .5, 1):
            results.append(run_intraday_backtest(
                settings, panel, factors, scored, minute_store=store,
                completion_policy="constrained",
                exposure_policy=BootstrapThenPolicy(days[0], FixedPolicy(action)),
            ))
        for result in results:
            first_fill = result["fills"].iloc[0]
            self.assertEqual(first_fill.date, days[1])
            self.assertEqual(first_fill.signal_date, days[0])
            self.assertEqual(first_fill.quantity, 100.)
            self.assertEqual(result["curve"].cash.iloc[1], 0.)
            self.assertEqual(result["curve"].gross_exp.iloc[1], 1.)
        self.assertEqual(results[0]["fills"].date.tolist(), [days[1], days[2]])
        self.assertEqual(results[0]["fills"].action.tolist(), ["entry", "exit"])

    def test_each_candidate_owns_cash_and_holdings_when_simulator_caches_are_reused(self):
        days = pd.bdate_range("2024-01-02", periods=7)
        settings, panel, factors, scored, store = fixture(
            days=days, prices=[10., 10., 8., 8., 16., 16., 16.], cost=10.)
        simulator = IntradaySimulator(settings, panel, factors, scored, minute_store=store)
        half = simulator.simulate(cost_bps=10., completion_policy="constrained", exposure_policy=FixedPolicy(.5))
        full = simulator.simulate(cost_bps=10., completion_policy="constrained", exposure_policy=FixedPolicy(1.))
        half_again = simulator.simulate(cost_bps=10., completion_policy="constrained", exposure_policy=FixedPolicy(.5))
        for name in ("curve", "holdings", "fills", "completion", "targets", "decisions"):
            pd.testing.assert_frame_equal(half[name], half_again[name])
        self.assertGreater(half["curve"].cash.iloc[1], 400.)
        self.assertAlmostEqual(full["curve"].cash.iloc[1], 0.)
        self.assertNotEqual(half["curve"].equity.iloc[2], full["curve"].equity.iloc[2])
        self.assertGreater(half["curve"].cost.sum(), 0.)
        self.assertTrue(full["curve"].cash.ge(-1e-7).all())


class TrainingRunnerTests(unittest.TestCase):
    def test_prefix_keeps_warmup_and_cutoff_but_excludes_and_detaches_future(self):
        from early_winter.training_runner import prefix_inputs

        days = pd.bdate_range("2024-01-02", periods=6)
        frames = [pd.DataFrame({"date": days, "feature": np.arange(6)}) for _ in range(3)]
        obs = observations(days)
        prefixes, limited_obs = prefix_inputs(frames, obs, days[3])
        for source, prefix in zip(frames, prefixes):
            self.assertEqual(prefix.date.tolist(), list(days[:4]))
            prefix.loc[0, "feature"] = -999
            self.assertEqual(source.feature.iloc[0], 0)
        self.assertEqual(limited_obs.index.tolist(), list(days[:4]))
        limited_obs.iloc[0, 0] = -999
        self.assertEqual(obs.iloc[0, 0], 101.)

    def test_period_metrics_include_first_validation_loss_costs_and_previous_nav(self):
        from early_winter.training_runner import period_metrics

        days = pd.bdate_range("2024-01-02", periods=4)
        result = {
            "curve": pd.DataFrame({"date": days, "equity": [100., 200., 180., 220.],
                                   "cost": [0., 100., 3., 4.], "turnover": [0., 1000., 100., 200.],
                                   "gross_exp": [0., 1., .5, 0.]}),
            "decisions": pd.DataFrame({"date": days, "multiplier": [1., 1., .5, 0.]}),
            "fills": pd.DataFrame({"date": days[1:]}),
            "completion": pd.DataFrame({"date": days[1:],
                                        "execution_status": ["completed", "capped", "rejected"]}),
        }
        metrics = period_metrics(result, days[2], days[3], initial_cash=100., annualization=2)
        self.assertEqual(metrics["initial_equity"], 200.)
        self.assertAlmostEqual(metrics["total_return"], .10)
        self.assertAlmostEqual(metrics["drawdown_magnitude"], .10)
        self.assertAlmostEqual(metrics["score"], 0.)
        self.assertEqual(metrics["total_costs"], 7.)
        self.assertEqual(metrics["total_turnover"], 300.)
        self.assertEqual(metrics["fill_rows"], 2)
        self.assertEqual(metrics["execution_status_counts"], {"capped": 1, "rejected": 1})
        self.assertEqual(metrics["flat_close_days"], 1)

    def test_common_bootstrap_rejects_account_change_before_cutoff(self):
        from early_winter.training_runner import assert_common_bootstrap

        days = pd.bdate_range("2024-01-02", periods=4)
        settings, panel, factors, scored, store = fixture(days=days)
        results = {}
        for name, action in (("baseline", 1.), ("fixed_half", .5)):
            results[name] = run_intraday_backtest(
                settings, panel, factors, scored, minute_store=store,
                completion_policy="constrained",
                exposure_policy=BootstrapThenPolicy(days[1], FixedPolicy(action)),
            )
        self.assertTrue(assert_common_bootstrap(results, days[1])["passed"])
        results["fixed_half"]["curve"].loc[0, "cash"] += 1.
        with self.assertRaises(AssertionError):
            assert_common_bootstrap(results, days[1])

    def test_training_winner_and_every_candidate_score_ignore_future_suffix(self):
        from early_winter.training_runner import train_fold

        days = pd.bdate_range("2024-01-02", periods=7)
        fold = build_folds(days, initial_train_sessions=4, validation_sessions=3)[0]
        candidates = [build_candidates()[0], build_candidates()[16]]
        outputs = []
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as temporary:
            for changed in (False, True):
                prices = [10., 10., 8., 8.] + ([1000., 2., 500.] if changed else [8., 8., 8.])
                settings, panel, factors, scored, store = fixture(days=days, prices=prices, cost=10.)
                obs = observations(days)
                obs.index.name = "date"
                if changed:
                    factors.loc[factors.date.gt(days[3]), "my_atr_pct_20"] = 99.
                    scored.loc[scored.date.gt(days[3]), "in_hold"] = False
                    obs.loc[days[4]:, "benchmark_vol20"] = .99
                directory = Path(temporary) / ("changed" if changed else "original")
                (directory / "models").mkdir(parents=True)
                outputs.append(train_fold(Path(temporary), directory, fold, candidates,
                                          [panel, factors, scored], obs, settings, store, 252))
        original_rows, original_selection = outputs[0]
        changed_rows, changed_selection = outputs[1]
        self.assertEqual(original_rows, changed_rows)
        self.assertEqual(original_selection, changed_selection)
        self.assertNotEqual(original_rows[0]["ending_equity"], original_rows[1]["ending_equity"])
        self.assertTrue(all(row["sessions"] == 4 for row in original_rows))


if __name__ == "__main__":
    unittest.main()
