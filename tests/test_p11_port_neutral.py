"""Synthetic independent exposure and restricted-sector checks."""
from __future__ import annotations

from copy import deepcopy
import json
import math
import unittest

import numpy as np

from tests.test_p11_portfolio import account, history, sample
from winter_agents.phase11 import clearing, portfolio as p


class Exposure(unittest.TestCase):
    def test_cash_cannot_disguise_relative_sector_or_beta_tilt(self):
        state,scores,sectors = sample()
        state["stocks"]["S000"]["beta"] = 3.
        out = p.audit(state,{"S000":.001},sectors)
        self.assertTrue(out["verified"])
        self.assertFalse(out["neutral"])
        self.assertAlmostEqual(out["beta"],.003)
        self.assertAlmostEqual(out["stock_beta"],3.)
        self.assertAlmostEqual(out["beta_gap"],1.95)
        self.assertAlmostEqual(out["sector_gap"],.8)
        self.assertIn("sector_tilt",out["reasons"])
        self.assertIn("beta_tilt",out["reasons"])
        for holdings in ({},{"S001":-.01},{"S000":.21},{"MISSING":.1}):
            audit = p.audit(state,holdings,sectors)
            self.assertFalse(audit["verified"])
            self.assertFalse(audit["neutral"])
        with self.assertRaises(ValueError):
            p.audit(state,{"S000":float("nan")},sectors)

    def test_full_universe_unverified_subset_explicit_and_never_inferred(self):
        state,scores,sectors = sample()
        full_scores = deepcopy(scores)
        sectors = {s:sector for i,(s,sector) in enumerate(sectors.items()) if i<20}
        row = account(state)
        full = p.decide("neutral",state,scores,sectors,row,0)
        self.assertEqual(full["targets"],{})
        self.assertFalse(full["neutral_feasible"])
        self.assertFalse(full["can_increase"])
        self.assertEqual(full["reason"],"unverified_benchmark")
        self.assertFalse(p.neutral_factor(state,scores,sectors)["verified"])
        subset = p.verified_state(state,sectors)
        self.assertEqual(subset["full_count"],40)
        self.assertEqual(subset["subset_count"],20)
        self.assertTrue(subset["subset_valid"])
        self.assertEqual(subset["subset_coverage"],.5)
        d = p.decide("neutral",subset,scores,sectors,row,0)
        self.assertTrue(d["neutral_feasible"])
        self.assertTrue(set(d["targets"])<=set(sectors))
        self.assertEqual(d["audit"]["benchmark"]["coverage"],1.)
        self.assertEqual(d["audit"]["full_benchmark"]["coverage"],.5)
        self.assertFalse(d["audit"]["full_neutral"])
        self.assertIsNone(d["audit"]["full_sector_gap"])
        self.assertAlmostEqual(d["audit"]["full_beta_gap"],0.)
        self.assertTrue(p.neutral_factor(subset,scores,sectors)["verified"])
        self.assertEqual(scores,full_scores)
        with self.assertRaises(ValueError):
            p.verified_state(subset,sectors)
        # The full stock population and reference do not shrink to the score pool.
        self.assertEqual(len(state["stocks"]),40)
        self.assertFalse(p.audit(subset,d["targets"],{})["neutral"])
        json.dumps(d,allow_nan=False)

    def test_minimum_names_and_fraction_apply_before_any_subset_trade(self):
        for n,count in ((30,19),(41,20)):
            state,scores,sectors = sample(n)
            known = dict(list(sectors.items())[:count])
            subset = p.verified_state(state,known)
            self.assertFalse(subset["subset_valid"])
            d = p.decide("neutral",subset,scores,known,account(state),0)
            self.assertEqual(d["targets"],{})
            self.assertFalse(d["audit"]["verified"])
            self.assertIn("subset_coverage",d["audit"]["reasons"])
            self.assertFalse(p.neutral_factor(subset,scores,known)["verified"])

    def test_bounded_estimated_beta_feasible_or_rejected_without_shorting(self):
        state,scores,sectors = sample(groups=10)
        row = account(state)
        good = p.decide("neutral",state,scores,sectors,row,0)
        self.assertEqual(len(good["targets"]),10)
        self.assertTrue(good["neutral_feasible"])
        self.assertTrue(p.audit(state,good["targets"],sectors)["neutral"])
        for s in list(scores)[:30]:
            scores[s] = -.1
        for s in list(scores)[30:]:
            state["stocks"][s]["beta"] = 2.5
        fail = p.decide("neutral",state,scores,sectors,row,0)
        self.assertFalse(fail["neutral_feasible"])
        self.assertEqual(fail["targets"],{})
        self.assertEqual(fail["reason"],"neutral_infeasible")
        for stock in state["stocks"].values():
            stock["beta"] = 1.
        scores["S039"] = 0.
        self.assertEqual(p.decide("neutral",state,scores,sectors,row,0)["targets"],{})

    def test_zero_beta_factor_demeans_each_sector_and_rejects_degenerate_residual(self):
        state,scores,sectors = sample()
        for i,s in enumerate(scores):
            state["stocks"][s]["beta"] = .4 + (i*i%23)/20
            scores[s] -= .18
        f = p.neutral_factor(state,scores,sectors)
        self.assertTrue(f["verified"])
        self.assertTrue(f["research_only"])
        self.assertFalse(f["execution_authorized"])
        self.assertNotIn("targets",f)
        w = f["weights"]
        self.assertAlmostEqual(sum(abs(v) for v in w.values()),1.)
        self.assertAlmostEqual(sum(v for v in w.values() if v>0),.5)
        self.assertAlmostEqual(sum(w[s]*state["stocks"][s]["beta"] for s in w),0.)
        for sector in set(sectors.values()):
            self.assertAlmostEqual(sum(w[s] for s in w if sectors[s]==sector),0.)
        aligned = {s:r["vol"]*max(1.,abs(r["beta"]))*r["beta"] for s,r in state["stocks"].items()}
        self.assertFalse(p.neutral_factor(state,aligned,sectors)["verified"])
        self.assertIsNone(p.neutral_factor(state,dict.fromkeys(scores,0.),sectors)["weights"])
        json.dumps(f,allow_nan=False)

    def test_achieved_targets_pass_independent_randomised_projection_checks(self):
        rng = np.random.default_rng(123)
        achieved = 0
        for _ in range(40):
            state,scores,sectors = sample()
            for s in scores:
                state["stocks"][s].update(vol=float(rng.uniform(.08,.27)),beta=float(rng.uniform(-.5,2.)))
            d = p.decide("neutral",state,scores,sectors,account(state),0)
            w = d["targets"]
            if not w:
                self.assertFalse(d["neutral_feasible"])
                continue
            achieved += 1
            self.assertTrue(d["neutral_feasible"])
            self.assertLessEqual(max(w.values()),.2+1e-12)
            self.assertGreater(min(w.values()),0)
            gross = math.fsum(w.values())
            self.assertLessEqual(gross,1.+1e-12)
            self.assertLessEqual(len(w),10)
            stock = state["stocks"]
            for s in w:
                self.assertLessEqual(w[s]*stock[s]["vol"],.012+1e-12)
            bi = sum(v["beta"] for v in stock.values())/len(stock)
            beta = sum(w[s]*stock[s]["beta"] for s in w)/gross
            self.assertLessEqual(abs(beta-bi),.1+1e-10)
            for sector in set(sectors.values()):
                weight = sum(w[s] for s in w if sectors[s]==sector)/gross
                self.assertLessEqual(abs(weight-.2),.05+1e-10)
        self.assertGreater(achieved,10)


class CashIntegration(unittest.TestCase):
    def test_independent_accounts_and_next_open_targets_all_policies(self):
        panel,days,names = history()
        states = p.prepare(panel)
        sectors = {s:"ABCDE"[i%5] for i,s in enumerate(names)}
        tape = panel.close.to_numpy().reshape(-1,len(names))
        for mode in p.MODES:
            book = clearing.Account()
            prior = None
            for k in range(94,len(days)):
                quotes = {s:dict(open=float(a),close=float(a),dollar_adv=1e8,spread_bps=2.,
                                 sigma=.01,history_day=days[k-1]) for a,s in zip(tape[k],names)}
                row = book.advance(days[k],quotes)
                row["brake"] = prior
                self.assertTrue(row["valid"])
                state = states[days[k]]
                scores = {s:float((i*17+k*7)%37-4)/100 for i,s in enumerate(names)}
                d = p.decide(mode,state,scores,sectors,row,k-94)
                prior = d["brake"]
                if d["targets"] is not None:
                    book.submit(days[k],d["targets"],d["reason"])
                expected = d["targets"] if d["targets"] is not None else row["weights"]
                observed = p.audit(state,expected,sectors)
                self.assertEqual(observed["neutral"],d["audit"]["neutral"])
                self.assertAlmostEqual(observed["gross"],d["audit"]["gross"])
                json.dumps(d,allow_nan=False)
            report = book.report()
            self.assertEqual(report["summary"]["rejected"],{})
            self.assertGreater(report["summary"]["fills"],0)
            for order in report["orders"]:
                self.assertLess(order["signal_day"],order["day"])
