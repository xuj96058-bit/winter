"""Deterministic price-only fixtures. No training, market files, or services."""
from __future__ import annotations

import json
import math
import unittest

import numpy as np
import pandas as pd

from winter_agents.phase11 import portfolio as p


def history(n=40, t=180):
    days = pd.bdate_range("2001-01-01",periods=t)
    names = [f"S{i:03}" for i in range(n)]
    rng = np.random.default_rng(24)
    market = .001+.004*rng.normal(size=(t,1))
    returns = market + .01*rng.normal(size=(t,n))
    panel = pd.DataFrame(dict(day=np.repeat(days,n),symbol=np.tile(names,t),
                             close=(100*np.cumprod(1+returns,axis=0)).reshape(-1),member=True))
    return panel,days.strftime("%Y-%m-%d").tolist(),names


def sample(n=40, groups=5):
    symbols = [f"S{i:03}" for i in range(n)]
    state = dict(day="2001-01-02",regime="up_calm",scope="full",
                 stocks={s:dict(beta=1.,vol=.12) for s in symbols})
    scores = {s:float(i+1)/100 for i,s in enumerate(symbols)}
    sectors = {s:chr(ord("A")+i%groups) for i,s in enumerate(symbols)}
    return state,scores,sectors


def account(state, weights=None, age=20, dd=0., nav=100., previous=None):
    w = weights or {}
    return dict(day=state["day"],nav=nav,cash=max(0.,nav*(1.-math.fsum(w.values()))),
                weights=w,ages={s:age for s in w},drawdown=dd,brake=previous,valid=True)


def prior(mode):
    return dict(mode=mode,day="2001-01-01",step=9,nav=100.,net=0.,
                refill=False,refill_n=0,halt_until=0,probe_peak=None,exits=[])


class CausalMarket(unittest.TestCase):
    def test_future_mutation_and_truncation_leave_prior_snapshots_unchanged(self):
        panel,days,names = history(12,115)
        before = p.prepare(panel)
        last = 95
        shocked = panel.copy()
        shocked.loc[shocked.day>days[last],"close"] *= 3.
        shocked.loc[shocked.day>days[last],"member"] = False
        updated = p.prepare(shocked)
        truncated = p.prepare(panel[panel.day<=days[last]])
        self.assertEqual(truncated,{d:before[d] for d in truncated})
        self.assertEqual(truncated,{d:updated[d] for d in truncated})
        self.assertEqual(before[days[82]]["regime"],"unknown")
        self.assertNotEqual(before[days[83]]["regime"],"unknown")
        self.assertIsNone(before[days[62]]["stocks"][names[0]]["beta"])
        matrix = panel.close.to_numpy().reshape(-1,len(names))
        ret = matrix[1:]/matrix[:-1]-1
        market = ret.mean(axis=1)
        rec = before[days[last]]
        risk = rec["stocks"][names[0]]
        m = market[last-63:last]
        b = np.cov(ret[last-63:last,0],m)[0,1]/m.var(ddof=1)
        threshold = np.quantile([np.std(market[i-20:i],ddof=1)*252**.5
                                 for i in range(last-63,last)],.75)
        self.assertAlmostEqual(rec["trend20"],np.prod(1+market[last-20:last])-1)
        self.assertAlmostEqual(rec["stress_threshold"],threshold)
        self.assertAlmostEqual(risk["beta"],b)
        self.assertAlmostEqual(risk["vol"],np.std(ret[last-20:last,0],ddof=1)*252**.5)
        json.dumps(before,allow_nan=False)

    def test_constituents_lock_before_today_and_missing_member_is_not_dropped(self):
        panel,days,names = history(7,105)
        day = 94
        i = day*7
        panel.loc[i:,"member"] = panel.loc[i:,"symbol"] != names[0]
        panel.loc[i,"close"] = 2.*panel.loc[i-7,"close"]
        out = p.prepare(panel)
        self.assertGreater(out[days[day]]["market_return"],.10)
        self.assertEqual(out[days[day]]["market_count"],7)
        self.assertEqual(out[days[day+1]]["market_count"],6)
        self.assertNotIn(names[0],out[days[day]]["stocks"])
        panel.loc[i,"close"] = np.nan
        out = p.prepare(panel)
        self.assertEqual(out[days[day]]["market_missing"],1)
        self.assertIsNone(out[days[day]]["market_return"])
        self.assertEqual(out[days[day]]["regime"],"unknown")
        self.assertIsNone(out[days[day+1]]["stocks"][names[1]]["beta"])

    def test_malformed_clock_labels_and_constant_market_are_unavailable(self):
        panel,days,names = history(5,100)
        for bad in (panel.iloc[::-1],panel.iloc[1:],panel.assign(member=1),
                    panel.assign(target=0),panel.assign(day=panel.day.dt.tz_localize("UTC")),
                    panel.assign(symbol="DUPLICATE"),panel.assign(day=panel.day+pd.Timedelta(hours=3))):
            with self.assertRaises(ValueError):
                p.prepare(bad)
        latest = p.prepare(panel.assign(close=3.))[days[-1]]
        self.assertEqual(latest["regime"],"unknown")
        self.assertEqual(latest["stocks"][names[0]],dict(beta=None,vol=None))


class PolicyClock(unittest.TestCase):
    def test_ranking_is_deterministic_and_requires_positive_scores(self):
        state,scores,sectors = sample()
        scores = {s:1. for s in reversed(scores)}
        scores.update(S000=-.4,S001=0.,S002=math.nan,EXTERNAL=9.)
        d = p.decide("fixed",state,scores,sectors,account(state),0)
        self.assertEqual(d["targets"],{f"S{i:03}":.1 for i in range(3,13)})
        self.assertEqual(d["rejections"],dict(nonpositive=2,invalid_score=1,outside_scope=1))
        self.assertTrue(all(v=="buy" for v in d["actions"].values()))
        self.assertEqual(p.rules()["modes"],list(p.MODES))
        json.dumps(p.rules(),allow_nan=False)

    def test_lagged_cash_and_slots_one_refill_current_signal_only(self):
        for mode,replacements in (("fixed",10),("buffer",2)):
            state,scores,sectors = sample()
            old = {s:.1 for s in list(scores)[:10]}
            row = account(state,old,previous=prior(mode))
            d = p.decide(mode,state,scores,sectors,row,10)
            self.assertEqual(d["reason"],"reserve_then_refill")
            self.assertEqual(len(d["targets"]),10-replacements)
            self.assertEqual(d["brake"]["refill_n"],replacements)
            self.assertTrue(d["targets"].keys()<=old.keys())
            # The prior highest score disappears before cash is released.
            state["day"] = "2001-01-03"
            scores["S039"] = -1.
            row = account(state,d["targets"],previous=d["brake"])
            refill = p.decide(mode,state,scores,sectors,row,11)
            self.assertTrue(refill["refill"])
            self.assertFalse(refill["brake"]["refill"])
            self.assertEqual(len(refill["targets"]),10)
            self.assertNotIn("S039",refill["targets"])
            self.assertIn("S038",refill["targets"])
            state["day"] = "2001-01-04"
            row = account(state,refill["targets"],previous=refill["brake"])
            self.assertIsNone(p.decide(mode,state,{},sectors,row,12)["targets"])

    def test_prior_hold_anchor_rank_buffer_forced_exit_and_residual_cash(self):
        state,scores,sectors = sample()
        old = {s:.1 for s in list(scores)[:10]}
        row = account(state,old,age=19,previous=prior("buffer"))
        d = p.decide("buffer",state,scores,sectors,row,10)
        self.assertEqual(d["targets"],old)
        scores["S000"] = -.01
        d = p.decide("buffer",state,scores,sectors,row,10)
        self.assertNotIn("S000",d["targets"])
        self.assertEqual(d["swaps"],0)
        # Even ample closing cash does not make pending sale slots available.
        small = account(state,dict.fromkeys(old,.01),previous=prior("fixed"))
        self.assertEqual(p.decide("fixed",state,scores,sectors,small,10)["targets"],{})
        # A receivable adds NAV but is not cash for a new reservation.
        row = account(state)
        row.update(cash=30.,receivable=70.)
        d = p.decide("fixed",state,scores,sectors,row,0)
        self.assertAlmostEqual(sum(d["targets"].values()),.30)

    def test_risk_sizing_missing_estimates_and_adjustment_are_independent(self):
        state,scores,sectors = sample()
        state["stocks"]["S039"] = dict(vol=.7,beta=4.)
        state["stocks"]["S038"]["beta"] = None
        row = account(state)
        a = p.decide("risk",state,scores,sectors,row,0)
        self.assertAlmostEqual(a["targets"]["S039"],.012/.7)
        self.assertNotIn("S038",a["targets"])
        self.assertTrue(a["audit"]["risk_limits"])
        self.assertLessEqual(a["audit"]["vol_budget"],.12+1e-12)
        b = p.decide("adjusted",state,scores,sectors,row,0)
        self.assertNotIn("S039",b["targets"])
        self.assertIn("S039",p.decide("fixed",state,scores,sectors,row,0)["targets"])
        for rec in state["stocks"].values():
            rec.update(beta=2.,vol=.02)
        z = p.decide("risk",state,scores,sectors,row,0)
        self.assertAlmostEqual(sum(z["targets"].values()),.5)
        self.assertAlmostEqual(z["audit"]["abs_beta"],1.)

    def test_regime_and_brakes_apply_between_anchors_never_add_under_drawdown(self):
        state,scores,sectors = sample()
        old = {s:.1 for s in list(scores)[-10:]}
        for regime,cap in (("up_calm",1.),("up_stress",.75),("down_calm",.5),
                           ("down_stress",0.),("unknown",0.)):
            state["regime"] = regime
            d = p.decide("regime",state,scores,sectors,account(state),0)
            self.assertAlmostEqual(d["audit"]["gross"],cap)
        state["regime"] = "up_calm"
        for dd,cap in ((.05,.75),(.08,.50),(.11,0.)):
            d = p.decide("risk",state,scores,sectors,account(state,old,dd=dd),0)
            self.assertAlmostEqual(d["audit"]["gross"],cap)
            self.assertFalse(d["can_increase"])
            self.assertNotIn("buy",d["actions"].values())
            self.assertEqual(d["reason"],d["brake_reason"])
        state["day"] = "2001-01-03"
        later = account(state,old,dd=.06,nav=96.,previous=prior("risk"))
        d = p.decide("risk",state,scores,sectors,later,10)
        self.assertEqual(d["brake_reason"],"daily_stop")
        self.assertEqual(d["brake"]["halt_until"],20)
        self.assertAlmostEqual(d["brake"]["net"],-.04)

    def test_hard_stop_cooldown_capped_probe_and_relapse_preserve_history(self):
        state,scores,sectors = sample()
        days = pd.bdate_range("2001-01-02",periods=12).strftime("%Y-%m-%d")
        prev = None
        holdings = {"S035":.1}
        for i,day in enumerate(days):
            state["day"] = day
            row = account(state,holdings,dd=.13 if i<11 else .15,
                          nav=87. if i<11 else 85.,previous=prev)
            d = p.decide("risk",state,scores,sectors,row,i)
            if i<10 or i==11:
                self.assertEqual(d["targets"],{})
            else:
                self.assertEqual(d["brake_reason"],"probe")
                self.assertAlmostEqual(d["audit"]["gross"],.25)
            holdings = d["targets"]
            prev = json.loads(json.dumps(d["brake"],allow_nan=False))
        self.assertEqual(d["brake_reason"],"probe_stop")
        self.assertEqual(prev["halt_until"],21)
        a = account(state,dd=.07)
        self.assertEqual(p.decide("risk",state,scores,sectors,a,0)["brake_reason"],"flat_cooldown")

    def test_stale_account_wrong_mode_and_unverified_nav_never_add_risk(self):
        state,scores,sectors = sample()
        row = account(state,previous=prior("risk"))
        for changed in (dict(day="1999-12-01"),dict(brake=None),dict(net=.04),dict(cash=101),
                        dict(brake=prior("buffer")),dict(brake=dict(row["brake"],step=7)),
                        dict(brake=dict(row["brake"],day="")),dict(brake=dict(row["brake"],exits=None))):
            with self.assertRaises(ValueError):
                p.decide("risk",state,scores,sectors,dict(row,**changed),10)
        row["valid"] = False
        d = p.decide("risk",state,scores,sectors,row,10)
        self.assertEqual(d["targets"],{})
        self.assertIsNone(d["brake"]["net"])
        self.assertEqual(d["reason"],"unverified_account")
