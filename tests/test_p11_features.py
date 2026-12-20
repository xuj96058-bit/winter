"""Research integration checks on generated data. No project database or price records."""
from __future__ import annotations

import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from winter_agents.phase11 import factor_book as b, observations as ob, zoo, zoo_worker as zz, features
from winter_agents.phase11 import filings


class FactorClock(unittest.TestCase):
    def setUp(self):
        self.idx = pd.bdate_range("2019-01-02", periods=35)
        self.names = pd.Index(list("ABCDEFG"))
        self.mask = pd.DataFrame(True, index=self.idx, columns=self.names)
        self.x = pd.DataFrame(np.arange(245, dtype=float).reshape(35,7), index=self.idx, columns=self.names)

    def record(self, key="roc"):
        return dict(section=b.NATIVE, key=key, scope="trend", title=key, uid="id-"+key)

    def test_absent_day_breaks_carry_and_future_snapshot_cannot_backfill(self):
        self.mask.iloc[7, 0] = False
        tracker = b.Book([self.record()], self.mask)
        observed = self.x.iloc[4::10].copy()
        observed.iloc[1, :] = np.nan
        tracker.add("roc", observed, sampled=True)
        y, rows = tracker.finish()
        self.assertTrue(y.iloc[:,0].to_numpy().reshape(35,-1)[:4].size)
        m = y.to_numpy().reshape(35,7)
        self.assertTrue(np.isnan(m[:4]).all())
        self.assertTrue(np.isfinite(m[4:7]).all())
        self.assertTrue(np.isnan(m[7:24,0]).all())
        self.assertTrue(np.isfinite(m[7:14,1:]).all())
        self.assertEqual(rows[0]["contributing"],21)

    def test_zero_cross_section_is_not_a_direction(self):
        tracker = b.Book([self.record()], self.mask)
        tracker.add("roc", self.x*0)
        y, rows = tracker.finish()
        self.assertEqual(y.shape, (245,0))
        self.assertEqual(rows[0]["status"], "flat")

    def test_market_and_debt_stay_out(self):
        for key, universe, reason in (("gtja191_087",["equity_cn"],"market"),
                                      ("fund_leverage",["equity_us"],"dependency")):
            row = self.record(key)
            row.update(section=b.ZOO, universe=universe)
            self.assertEqual(b.routing(row)[0], reason)
            with self.assertRaises(ValueError):
                b.Book([row], self.mask).add(key, self.x)

    def test_incomplete_route_and_repeat_are_rejected(self):
        tracker = b.Book([self.record()], self.mask)
        with self.assertRaises(ValueError):
            tracker.finish()
        with self.assertRaises(ValueError):
            tracker.add("roc", self.x.iloc[::-1])
        tracker.add("roc", self.x)
        with self.assertRaises(ValueError):
            tracker.add("roc", self.x)

    def test_at_least_third_of_registered_members(self):
        tracker = b.Book([self.record(str(i)) for i in range(4)], self.mask)
        for i in range(4):
            tracker.add(str(i), self.x if i==0 else self.x*np.nan)
        y, rows = tracker.finish()
        self.assertTrue(y.isna().all().all())
        self.assertFalse(any(r["contributing"] for r in rows))

    def test_sector_and_debt_inputs_are_constrained(self):
        facts = self.x.stack().rename("target").reset_index()
        facts.columns = ["day","symbol","target"]
        facts["sector"] = "B"
        for k in filings.FEATURES:
            facts[k] = 10.
        facts["f_total_liabilities"] = 1e8
        m = {k:self.x for k in ("open","high","low","close","vwap","volume","legal_close")}
        received = zoo.inputs(m,facts,self.mask,13)
        self.assertTrue(np.isnan(received["fund:leverage"]).all())
        self.assertEqual(received["points"].tolist(), [3,13,23,33])
        self.assertNotIn("target", received)
        self.assertEqual(received["sector"][1,1],1.)
        self.assertTrue(np.isnan(received["fund:revenue_growth"]).all())
        self.assertEqual(set(received),zz.FIELDS|{"points","days"})

    def test_worker_sees_only_its_own_prefix(self):
        data={k:self.x.to_numpy(float) for k in zz.FIELDS}
        data.update(points=np.array([4,14,24,34]),days=np.arange(35)+16342,sector=np.ones(self.x.shape))
        observed=[]
        class Fake:
            @staticmethod
            def required_fields(m):
                return {"close"}
            @staticmethod
            def compute(key,block):
                x=block["close"]
                observed.append(len(x))
                # An explicitly noncausal transform still has access only to the supplied history.
                return x*0+x.max().max()
        with patch.object(zz,"_source",return_value=(Fake,Fake,{"key":{"zoo":"alpha101","min_warmup_bars":1}})):
            record=zz.evaluate(data)
        self.assertEqual(observed, [5,15,25,35])
        self.assertEqual(record["result"][0,:,0].tolist(), [34.,104.,174.,244.])

    def test_worker_blocks_additional_key_even_if_numeric(self):
        with self.assertRaises(ValueError):
            zz.evaluate({"pnl":np.ones((2,2))})

    def test_native_groups_have_stable_membership(self):
        names=[str(i) for i in range(154)]
        groups=features._blocks(names)
        self.assertEqual(len(groups),11)
        self.assertEqual(groups,features._blocks(names[::-1]))
        self.assertEqual(set(sum(groups,[])),set(names))


class FiveMinuteClock(unittest.TestCase):
    def setUp(self):
        self.days = pd.DatetimeIndex(["2024-11-26","2024-11-27","2024-11-29","2024-12-02"])
        a,b = ob.intraday.edges(self.days)
        t = np.concatenate([np.arange(y+ob.STEP,z+1,ob.STEP) for y,z in zip(a,b)])
        day = np.repeat(self.days, (b-a)//ob.STEP)
        p = 100+np.arange(len(t))*.01
        self.f = pd.DataFrame(dict(end_ms=t, day=day, available_on=day, open=p, high=p+1., low=p-1.,
                                   close=p+.4, vwap=p+.3, volume=np.arange(len(t))+1.))
    def read(self,f):
        names=["bar.roc3","bar.h4_ret","bar.d1_ret","bar.pressure","bar.h4_buy3"]
        bars={k:np.full(len(self.days),np.nan) for k in names}
        p,v=ob._daily(f,self.days,names,np.ones(len(self.days),bool),bars)
        return p,v,bars

    def test_full_short_session_and_observed_weighted_vwap(self):
        idx,vals,bars=self.read(self.f)
        self.assertEqual(idx.tolist(),[0,1,2,3])
        short=self.f.loc[self.f.day==self.days[2]]
        self.assertEqual(len(short),42)
        self.assertAlmostEqual(vals["actual_vwap"][2],np.average(short.vwap,weights=short.volume))
        self.assertAlmostEqual(vals["window_open"][2],short.open.iloc[0])
        self.assertTrue(np.isfinite(bars["bar.roc3"]).all())

    def test_missing_and_duplicate_slots_never_become_valid(self):
        f=self.f.drop(index=1)
        f=pd.concat([f,self.f.iloc[[84]]])
        idx,v,_=self.read(f)
        self.assertEqual(idx.tolist(),[2,3])

    def test_closing_values_are_immutable_after_future_shock(self):
        _,v,a=self.read(self.f)
        f=self.f.copy()
        f.loc[f.day==self.days[-1],["low","high","open","close","vwap"]]*=3
        _,w,b=self.read(f)
        for k in a:
            np.testing.assert_allclose(a[k][:-1],b[k][:-1],equal_nan=True)
        for k in v:
            np.testing.assert_allclose(v[k][:-1],w[k][:-1],equal_nan=True)

    def test_bad_reported_vwap_does_not_fabricate_typical_price(self):
        self.f.loc[7,"vwap"]=np.nan
        _,v,_=self.read(self.f)
        self.assertTrue(np.isnan(v["actual_vwap"][0]))
        self.assertTrue(np.isfinite(v["amount"][0]))
