"""Numerical and chronology tests on synthetic, fully local return panels."""
from __future__ import annotations

import json
import math
from statistics import NormalDist
import unittest

import numpy as np
import pandas as pd

from winter_agents.quant_statistics import allocate, assess


def panel(n=300):
    rng = np.random.default_rng(49031)
    return pd.DataFrame(rng.normal([.001, -.0003, .0002], [.008, .017, .005], (n, 3)),
                        index=pd.bdate_range("2023-01-02", periods=n), columns=["A", "B", "C"])


class ResearchChecks(unittest.TestCase):
    def assert_safe(self, report):
        json.dumps(report, allow_nan=False)
        self.assertTrue(report["research_only"])
        self.assertFalse(report["execution_authorized"])
        self.assertEqual(report["risk_owner"], "Risk")

    def test_invalid_panels_fail_closed(self):
        valid = panel()
        cases = [
            valid.iloc[:4], valid.iloc[::-1], valid.iloc[:, :1], valid.reset_index(drop=True),
            valid.rename(columns={"C": "A"}), valid.rename(columns={"A": ""}),
            valid.rename(columns={"A": 1}), valid.assign(B=True), valid.assign(A="1.2"),
            valid.assign(A=np.inf), valid.assign(A=np.nan), valid.assign(B=-1.0),
            valid.set_axis(pd.date_range("2020-01-01", periods=len(valid), freq="h")),
            valid.set_axis([pd.NaT, *valid.index[1:]]), valid.assign(A=0.0),
        ]
        for i, frame in enumerate(cases):
            for fn in (assess, allocate):
                with self.subTest(case=i, function=fn.__name__):
                    report = fn(frame)
                    self.assert_safe(report)
                    self.assertFalse(report["passes"])
                    self.assertTrue(report["reason_codes"])
                    self.assertEqual(report["status"], "insufficient")

    def test_failed_and_unknown_trial_counts_cannot_pass(self):
        for invalid in (0, 1, 2, 3.0, "3", True):
            report = assess(panel(), total_trials=invalid)
            self.assertEqual(report["reason_codes"], ["invalid_total_trials"])
            self.assertFalse(report["passes"])
        self.assertEqual(assess(panel(), selected="missing")["status"], "insufficient")
        result = assess(panel(), selected="A")
        self.assert_safe(result)
        self.assertEqual(result["status"], "limited")
        self.assertIsNone(result["dsr"])
        self.assertIsNone(result["multiple_testing"]["adjusted_p_value"])
        self.assertFalse(result["passes"])
        hidden = assess(panel(), total_trials=40)
        self.assertEqual(hidden["status"], "limited")
        self.assertIn("incomplete_candidate_panel", hidden["reason_codes"])
        self.assertFalse(hidden["passes"])

    def test_copies_and_undefined_dispersion_are_not_independent_trials(self):
        data = panel()
        self.assertEqual(assess(data.assign(B=data.A), total_trials=3)["reason_codes"],
                         ["duplicate_strategy_paths"])
        same = data.assign(B=2*data.A, C=3*data.A)
        self.assertEqual(assess(same, total_trials=3)["reason_codes"], ["undefined_trial_dispersion"])

    def test_dsr_annualization_and_moments_match_reference_calculation(self):
        f = panel(252)
        f["A"] = np.tile([-.009, .011], 126)
        report = assess(f, total_trials=3, selected="A")
        self.assert_safe(report)
        self.assertEqual(report["status"], "ok")
        observed = f.A.mean()/f.A.std()
        spread = (f.mean()/f.std()).std()
        normal = NormalDist()
        target = spread * ((1-.5772156649015329)*normal.inv_cdf(2/3)
                           + .5772156649015329*normal.inv_cdf(1-1/(3*math.e)))
        # Symmetric two-point distribution has skew 0 and Pearson kurtosis 1.
        expected = normal.cdf((observed-target)*math.sqrt(251))
        dsr = report["dsr"]
        self.assertAlmostEqual(dsr["probability"], expected)
        self.assertAlmostEqual(dsr["observed_sharpe"], observed*math.sqrt(252))
        self.assertAlmostEqual(dsr["benchmark_sharpe"], target*math.sqrt(252))
        self.assertAlmostEqual(dsr["kurtosis"], 1.)
        self.assertAlmostEqual(dsr["skewness"], 0.)

    def test_cscv_dominance_and_reversal(self):
        f = panel(256)
        wave = np.tile([-.009, .009], 128)
        f["A"], f["B"], f["C"] = wave+.002, wave+.0012, wave+.001
        dominant = assess(f, total_trials=3)
        self.assertEqual(dominant["pbo"]["splits"], math.comb(8, 4))
        self.assertEqual(dominant["pbo"]["probability"], 0)
        self.assertEqual(dominant["pbo"]["training_wins"]["A"], 70)
        self.assertEqual(dominant["selected"], "A")
        self.assertTrue(dominant["passes"])
        # Tiny positive drift breaks the training ties in evenly mixed blocks.
        switch = np.r_[np.ones(128), -np.ones(128)]
        f["A"], f["B"], f["C"] = wave + .002*switch+.00001, wave-.002*switch-.00002, wave
        revised = assess(f, total_trials=3)
        self.assertAlmostEqual(revised["pbo"]["probability"], (70-36)/70.)
        self.assertFalse(revised["passes"])

    def test_block_sampling_reproducible_and_corrected_for_family_size(self):
        data = panel()
        original = data.copy(deep=True)
        a = assess(data, selected="B", total_trials=3)
        b = assess(data, selected="B", total_trials=3)
        self.assertEqual(a, b)
        pd.testing.assert_frame_equal(data, original)
        ci = a["bootstrap"]
        self.assertGreater(ci["block_length"], 1)
        self.assertAlmostEqual(ci["estimate"], data.B.mean())
        self.assertLess(ci["lower"], ci["upper"])
        self.assertGreater(ci["p_value"], 0)
        self.assertAlmostEqual(a["multiple_testing"]["adjusted_p_value"], min(1.,3*ci["p_value"]))
        self.assertFalse(a["passes"])

    def test_walk_forward_no_lookahead_and_permanent_embargo(self):
        data = panel(360)
        report = assess(data, selected="B", total_trials=3)
        walk = report["walk_forward"]
        self.assertGreaterEqual(len(walk["folds"]), 3)
        previous = set()
        for fold in walk["folds"]:
            ix = data.index.get_loc(fold["test_start"])
            available = data.iloc[:ix-walk["purge"]].drop(index=list(previous), errors="ignore")
            self.assertEqual(len(available), fold["train_observations"])
            self.assertEqual(fold["winner"], (available.mean()/available.std()).idxmax())
            self.assertEqual(fold["train_end"], available.index[-1].date().isoformat())
            self.assertLess(fold["purge_end"], fold["test_start"])
            self.assertLess(fold["train_end"], fold["purge_start"])
            previous.update(data.index[ix+walk["test_sessions"]:ix+walk["test_sessions"]+walk["embargo"]])
            expected = data[fold["winner"]].loc[fold["test_start"]:fold["test_end"]]
            self.assertAlmostEqual(fold["test"]["return_pct"], ((1+expected).prod()-1)*100)
        self.assertGreater(walk["folds"][-1]["excluded_prior_embargo"], 0)
        first = walk["folds"][0]
        data.loc[first["purge_start"]:, "A"] += .2
        changed = assess(data, selected="B", total_trials=3)["walk_forward"]["folds"][0]
        self.assertEqual(first["winner"], changed["winner"])
        self.assertEqual(first["train_sharpe"], changed["train_sharpe"])


class AllocationChecks(unittest.TestCase):
    def test_cap_feasibility_and_warmup(self):
        for cap in (.3, 0., 1.1, float("nan"), True):
            result = allocate(panel(), risk_cap=cap)
            self.assertEqual(result["status"], "insufficient")
            self.assertEqual(result["weights"], [])
            json.dumps(result, allow_nan=False)
        self.assertEqual(allocate(panel().iloc[:126])["status"], "insufficient")
        self.assertEqual(allocate(panel().iloc[:,:2], risk_cap=.5)["status"], "ok")

    def test_month_start_targets_are_previsible_and_normalized(self):
        data = panel(360)
        original = data.copy(deep=True)
        result = allocate(data)
        pd.testing.assert_frame_equal(data, original)
        self.assertEqual(result["status"], "ok")
        self.assertFalse(result["execution_authorized"])
        self.assertTrue(result["research_only"])
        json.dumps(result, allow_nan=False)
        for item in result["weights"]:
            start = data.index.get_loc(item["date"])
            past = data.iloc[start-63:start]
            self.assertEqual(item["as_of"], past.index[-1].date().isoformat())
            self.assertEqual(item["training_start"], past.index[0].date().isoformat())
            self.assertNotEqual(past.index[-1].month, data.index[start].month)
            self.assertAlmostEqual(sum(item["weights"].values()), 1)
            self.assertLessEqual(max(item["weights"].values()), .4+1e-12)
            self.assertAlmostEqual(sum(item["variance_contributions"].values()), 1)
            self.assertAlmostEqual(item["trailing_volatility_pct"]["B"], past.B.std()*100*math.sqrt(252))
        cutoff = result["weights"][3]["date"]
        data.loc[cutoff:, "C"] *= 5
        updated = allocate(data)
        self.assertEqual(result["weights"][:4], updated["weights"][:4])
        self.assertNotEqual(result["weights"][-1]["weights"], updated["weights"][-1]["weights"])

    def test_drifting_weights_and_costs_match_a_dollar_book(self):
        data = panel()
        report = allocate(data, risk_cap=1/3)
        self.assertAlmostEqual(report["concentration"]["latest_hhi"], 1/3)
        for field in ("risk_weighted", "equal_weight"):
            result = report[field]
            dates = {p["date"] for p in report["weights"]}
            nav, peak, fees, dd, gross = 1., 1., 0., 0., 0.
            values = np.zeros(3)
            for date, row in data.loc[report["simulation_start"]:].iterrows():
                if date.date().isoformat() in dates:
                    turnover = float(np.abs(nav/3-values).sum()/nav)
                    cost = turnover*.001*nav
                    fees += cost
                    gross += turnover
                    values = np.full(3,(nav-cost)/3)
                values *= 1+row.to_numpy()
                nav = values.sum()
                peak = max(peak, nav)
                dd = max(dd, 1-nav/peak)
            self.assertAlmostEqual(result["return_pct"], (nav-1)*100)
            self.assertAlmostEqual(result["max_drawdown_pct"], dd*100)
            self.assertAlmostEqual(result["turnover"], gross)
            self.assertAlmostEqual(result["cost_paid_pct"], fees*100)

    def test_failure_flags_for_concentration_and_loss(self):
        data = panel()
        data["B"] = .95*data.A
        data.iloc[-63:] -= .02
        result = allocate(data)
        self.assertEqual(result["status"], "ok")
        self.assertAlmostEqual(result["correlations"]["A"]["B"], data.loc[result["simulation_start"]:].corr().loc["A","B"])
        self.assertIn("high_correlation", result["failure_flags"])
        self.assertIn("large_drawdown", result["failure_flags"])
        self.assertIn("trailing_loss", result["failure_flags"])
        self.assertFalse(result["passes"])


if __name__ == "__main__":
    unittest.main()
