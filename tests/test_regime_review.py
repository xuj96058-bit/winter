"""Interval containment, market clock, immutable diagnostics and evidence boundaries."""
from __future__ import annotations
import copy
from itertools import product
from statistics import median
import math
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
import numpy as np
import pandas as pd
from winter_agents.phase11 import portfolio,contract
from winter_agents.regime_review import intervals as m,design,study,run


def toy(days=180):
    rng=np.random.default_rng(462)
    ts=pd.bdate_range("2012-01-03",periods=days)
    f=pd.MultiIndex.from_product((ts,list("ABCDEFG")),names=["day","symbol"]).to_frame(index=False)
    f["member"]=True
    f["close"]=(100.*np.exp(rng.normal(.0005,.018,(days,7)).cumsum(axis=0))).ravel()
    return f,ts.strftime("%Y-%m-%d").tolist()


class Bounds(TestCase):
    def test_all_finite_parities(self):
        for n in (5,6,7,90):
            v=list(np.linspace(-.5,.3,n))
            self.assertEqual(m.bounds(v,0),(median(v),median(v)))

    def test_extreme_unknown_medians_are_contained(self):
        for n,missing in ((5,1),(5,2),(6,1),(6,2),(7,3),(12,1),(12,5)):
            known=list(np.linspace(-.8,.7,n-missing))
            a,b=m.bounds(known,missing)
            for replacements in product((-1.,-.11,.2,4.e4),repeat=missing):
                actual=median(known+list(replacements))
                self.assertLessEqual(a,actual)
                self.assertLessEqual(actual,b)

    def test_unbounded_and_small(self):
        for args in (([],5),([.01]*3,3),([.02]*3,4),([.02]*4,0)):
            self.assertIsNone(m.bounds(*args))

    def test_permutation_invariance(self):
        v=[-.1,-.1,-.1,.2,.7,.08,-.2]
        self.assertEqual(m.bounds(v,2),m.bounds(v[::-1],2))

    def test_refuse_illegal_observation(self):
        for k in (float("nan"),None,float("inf"),-1.1,False,".4"):
            with self.assertRaises(ValueError):m.bounds([k]+[.1]*6,1)
        for n in (-1,True,1.5):
            with self.assertRaises(ValueError):m.bounds([.1]*6,n)

    def test_full_sigma_and_trend_are_contained(self):
        a=np.random.default_rng(91).uniform(-.2,.1,20)
        t,v=m.trend_vol(list(zip(a,a)))
        self.assertAlmostEqual(t[0],np.prod(1+a)-1)
        self.assertEqual(t[0],t[1])
        self.assertLessEqual(v[0],np.std(a,ddof=1)*np.sqrt(252.))
        self.assertGreaterEqual(v[1],np.std(a,ddof=1)*np.sqrt(252.))

    def test_interval_products_and_variance(self):
        rng=np.random.default_rng(478)
        for _ in range(10):
            lower=rng.uniform(-.05,.03,20)
            upper=lower+rng.uniform(0,.015,20)
            t,v=m.trend_vol(list(zip(lower,upper)))
            completions=rng.uniform(lower,upper,(250,20))
            trend=np.prod(1+completions,axis=1)-1
            vol=np.std(completions,axis=1,ddof=1)*np.sqrt(252.)
            self.assertTrue(((t[0]<=trend)&(trend<=t[1])).all())
            self.assertTrue(((v[0]<=vol)&(vol<=v[1])).all())

    def test_cutoff_matches_seventy_fifth_percentile(self):
        vals=np.random.default_rng(9).uniform(.02,.19,63)
        self.assertAlmostEqual(m.threshold(list(zip(vals,vals)))[1],np.quantile(vals,.75))

    def test_missing_propagates(self):
        self.assertEqual(m.trend_vol([None]+[(.01,.01)]*19),(None,None))
        self.assertIsNone(m.threshold([None]+[(.1,.1)]*62))
        self.assertEqual(m.classify(None,None,None)[0],"unknown")

    def test_mixed_volatility_and_sign_stay_unknown(self):
        self.assertEqual(m.classify((-.02,.4),(.15,.16),(.1,.11))[1],"mixed_sign")
        self.assertEqual(m.classify((.01,.2),(.08,.11),(.1,.15))[1],"mixed_volatility")
        self.assertEqual(m.classify((.01,.2),(.08,.10),(.10,.10))[0],"unknown")
        self.assertEqual(m.classify((.01,.2),(0,.1),(.2,.3))[0],"unknown")

    def test_clear_extremes_are_identified(self):
        for t,trend in [((.01,.03),"up"),((-.3,-.1),"down")]:
            for pressure,label in [((.02,.09),"calm"),((.16,.2),"stress")]:
                self.assertEqual(m.classify(t,pressure,(.10,.15)),(trend+"_"+label,"bounded"))

    def test_reversed_windows_fail_closed(self):
        with self.assertRaises(ValueError):m.threshold([(.99,.25)]*63)
        with self.assertRaises(ValueError):m.trend_vol([(.9,.7)]*20)
        with self.assertRaises(ValueError):m.trend_vol([(.1,.7)]*21)
        with self.assertRaises(ValueError):m.threshold([(.1,.7)]*62)
        with self.assertRaises(ValueError):m.classify((.2,.15),(.05,.1),(.15,.2))


class ResearchClock(TestCase):
    def test_prior_constituent_cannot_disappear_from_today(self):
        f,t=toy()
        f.loc[90*7,["member","close"]]=[False,np.nan]
        s=portfolio.prepare(f)
        r=m.analyse(f,s,t[84:])
        self.assertEqual(r["daily"][6]["missing"],["A"])
        self.assertEqual(r["daily"][6]["total"],7)
        self.assertEqual(r["daily"][7]["total"],6)
        self.assertEqual(r["original_affected"],83)
        self.assertEqual(r["gaps"][0]["sessions"],83)
        self.assertIsNotNone(r["daily"][6]["median"])

    def test_half_missing_is_unbounded(self):
        f,t=toy()
        f.loc[90*7:90*7+3,"close"]=np.nan
        r=m.analyse(f,portfolio.prepare(f),t[84:])
        for v in r["daily"][6:6+83]:
            self.assertEqual(v["regime"],"unknown")
        self.assertIsNone(r["daily"][6]["median"])

    def test_training_gap_can_reach_evaluation(self):
        f,t=toy()
        f.loc[72*7,"close"]=np.nan
        r=m.analyse(f,portfolio.prepare(f),t[84:])
        self.assertTrue(r["gaps"][0]["training"])
        self.assertEqual(r["original_affected"],71)

    def test_no_lookahead_or_writes(self):
        f,t=toy()
        copy=f.copy()
        baseline=m.analyse(f,portfolio.prepare(f),t[84:])
        self.assertTrue(f.equals(copy))
        f.loc[131*7:,"close"]=1.
        f.loc[135*7:,"member"]=False
        after=m.analyse(f,portfolio.prepare(f),t[84:])
        self.assertEqual(baseline["daily"][:47],after["daily"][:47])

    def test_rejects_incomplete_or_reordered_dates(self):
        f,t=toy()
        s=portfolio.prepare(f)
        with self.assertRaises(ValueError):m.analyse(f.iloc[1:],s,t[84:])
        with self.assertRaises(ValueError):m.analyse(f,s,t[80:])
        with self.assertRaises(ValueError):m.analyse(f,s,t[84:-1])
        with self.assertRaises(ValueError):m.analyse(f,s,t[84:][::-1])
        with self.assertRaises(ValueError):m.analyse(f.assign(target=0),s,t[84:])

    def test_cross_check_bad_states(self):
        f,t=toy()
        s=portfolio.prepare(f)
        s[t[123]]["market_return"]=10.
        with self.assertRaises(ValueError):m.analyse(f,s,t[84:])
        s=portfolio.prepare(f)
        s[t[152]]["market_missing"]=4
        with self.assertRaises(ValueError):m.analyse(f,s,t[84:])

    def test_market_state_recomputation_must_match(self):
        a=[dict(day="2022-01-03",regime="up_calm",market_count=15)]
        study.cross_check(a,copy.deepcopy(a))
        with self.assertRaises(ValueError):study.cross_check(a,[dict(a[0],regime="down_stress")])
        with self.assertRaises(ValueError):study.cross_check([],a)

    def test_input_rejects_wrong_version(self):
        with self.assertRaises(ValueError):design.verify({"kind":contract.KIND,"state":"failed"},"primary")
        with self.assertRaises(ValueError):design.original("reserve")
        with self.assertRaises(ValueError):run.submit("early","0"*64)

    def test_unregistered_spec_fails(self):
        with tempfile.TemporaryDirectory() as loc:
            p=Path(loc)/"plan.json"
            with patch.object(design,"path",return_value=p):
                with self.assertRaises(ValueError):design.spec()
                p.write_bytes(b"{}")
                with self.assertRaises(ValueError):design.spec()

    def test_counts_and_limits(self):
        self.assertFalse(design.LIMITS["paper_orders"])
        self.assertFalse(design.LIMITS["cloud"])
        self.assertFalse(design.LIMITS["execution_authorized"])
        self.assertFalse(design.LIMITS["allow_strategy_change"])
        self.assertFalse(design.LIMITS["new_accounts"])
        self.assertTrue(design.LIMITS["diagnostic_only"])
        self.assertEqual(design.TRIALS,411)
