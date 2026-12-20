"""Boundary tests for settlement-only data, time-ordered orders and local evidence integrity."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from winter_agents.alpha_lab import protocol
from winter_agents.phase11 import archive, contract, experiments as ex, tape, portfolio, predict


class Evidence(unittest.TestCase):
    def test_archive_rejects_edits_and_replacement(self):
        rid="al-"+"2"*32
        sign=protocol.digest({})
        doc=dict(state="completed",kind=contract.KIND,id=rid,version=contract.VERSION,
                 protocol_hash=sign,registration={},execution_authorized=False,research_only=True)
        with tempfile.TemporaryDirectory() as td, patch.object(contract,"folder",return_value=Path(td).resolve()):
            rec=archive.put(rid,"example",sign,{"一":False})
            doc["attachments"]={"example":rec}
            self.assertEqual(archive.read(doc,"example"),{"一":False})
            with self.assertRaises(ValueError):
                archive.put(rid,"example",sign,{})
            p=archive._path(rid,"example")
            p.write_bytes(b"b"+p.read_bytes()[1:])
            with self.assertRaises(ValueError):
                archive.read(doc,"example")

    def test_paths_are_bounded(self):
        for name in ("..", "a/b", "a:b", "ab.gz", "x"*90):
            with self.assertRaises(ValueError):
                archive._path("al-"+"0"*32,name)
        with self.assertRaises(ValueError):
            archive._path("../../etc","x")

    def test_direct_source_mutation_cannot_be_registered(self):
        self.assertTrue(contract.LIMITS["research_only"])
        self.assertFalse(any(contract.LIMITS[k] for k in ("execution_authorized","paper_orders","cloud","independent_release")))
        with self.assertRaises(ValueError):
            contract.describe("extra",{})

    def test_group_budget(self):
        self.assertEqual(len(ex.ARMS),14)
        self.assertEqual(len(ex.CASES),4)
        self.assertLess(contract.budget({"folds":3}),contract.budget({"folds":4}))


class PointInTime(unittest.TestCase):
    def setUp(self):
        self.days=pd.bdate_range("2021-01-01",periods=140)
        self.iso=self.days.strftime("%Y-%m-%d").tolist()
        self.names=["N%02d"%i for i in range(30)]
        self.panel=pd.MultiIndex.from_product([self.days,self.names],names=["day","symbol"]).to_frame(index=False)
        x=np.random.default_rng(432).normal(0,.01,(140,len(self.names))).cumsum(0).reshape(-1)
        p=100.*np.exp(x)
        self.panel=self.panel.assign(close=p,open=p*.997,high=p*1.01,low=p*.99,_quote=p,member=True,volume=5.e5)
        self.state=portfolio.prepare(self.panel[["day","symbol","close","member"]])

    def test_cash_is_not_a_strategy_return(self):
        days=self.iso[90:]
        sectors={d:{} for d in days}
        quotes={d:{} for d in days}
        model={"X":{d:{} for d in days}}
        book,summary=ex.run("X/neutral","base",(days,self.state,sectors,model,quotes,{}))
        self.assertTrue(book["summary"]["matched"])
        self.assertFalse(summary["performance_usable"])
        self.assertIsNone(summary["net"])
        self.assertEqual(summary["neutral_days"],0)

    def test_missing_close_cannot_erase_an_observed_open(self):
        f=self.panel.assign(available_on=self.panel.day,aopen=self.panel.open)
        f.loc[0,["close","high","low","volume"]]=np.nan
        f.loc[1,"available_on"]=self.days[1]
        key=pd.MultiIndex.from_frame(f[["day","symbol"]])
        got=tape._openings(f,key)
        self.assertEqual(got[0],f.aopen.iat[0])
        self.assertTrue(np.isnan(got[1]))

    def test_cost_model_uses_only_prior_closes(self):
        p=self.panel.copy()
        cut=len(self.names)*98
        old,c,allowed=tape._liquidity(p,self.days)
        p.loc[cut:,"volume"]*=.001
        p.loc[cut:,"close"]*=2.
        fixed,_,_=tape._liquidity(p,self.days)
        self.assertEqual(old.history(98,0),fixed.history(98,0))
        self.assertNotEqual(old.history(99,0),fixed.history(99,0))
        self.assertFalse(allowed[:20].any())
        self.assertTrue(allowed[20:].all())

    def test_late_competing_ticker_cannot_remove_prior_history(self):
        f=pd.DataFrame(dict(day=pd.to_datetime(["2010-01-02","2011-01-03","2015-01-05"]),
                              available_on=pd.to_datetime(["2012-01-04","2011-01-03","2015-01-07"]),
                              index_ticker=["A","A","B"],through_day=pd.to_datetime(["2025-05-01"]*3)))
        self.assertIsNone(tape._stamp({"A":f},"A","A","2010-04-01"))
        self.assertEqual(tape._stamp({"A":f},"A","A","2015-01-06"),"2011-01-03")
        self.assertIsNone(tape._stamp({"A":f},"A","A","2015-01-07"))

    def test_new_ticker_requires_21_prior_dates(self):
        days=pd.bdate_range("2022-03-01",periods=85)
        scored=days.strftime("%Y-%m-%d").tolist()[20:]
        f=pd.DataFrame(dict(day=[pd.Timestamp("2022-04-11")],available_on=[pd.Timestamp("2022-04-11")],
                            index_ticker=["WBD"],through_day=[pd.Timestamp("2024-01-01")]))
        with patch.object(tape,"_identity",return_value={"WBD":f}):
            q,r,c=tape.actions(None,["DISCK"],days,scored,conditional=True)
            day="2022-04-11"
            self.assertEqual(q[day][0]["tradable_on"],scored[scored.index(day)+21])
            self.assertEqual(list(r),["WBD"])
            self.assertTrue(c[0]["settlement_only"])
            strict=tape.actions(None,["DISCK"],days,scored,conditional=False)[0]
            self.assertIsNone(strict[day][0]["tradable_on"])

    def test_missing_identity_prevents_conversion(self):
        with patch.object(tape,"_identity",return_value={}):
            actions,route,checks=tape.actions(None,["DISCK"],pd.bdate_range("2022-04-01",periods=60),
                                               ["2022-04-11"],conditional=True)
        self.assertFalse(route)
        self.assertFalse(actions["2022-04-11"][0]["confirmed"])
        self.assertFalse(checks[0]["verified"])

    def test_forecast_excludes_unobserved_and_ineligible_names(self):
        scores=pd.DataFrame({k:np.ones(len(self.panel)) for k in predict.TITLES})
        scores["fold"]=1
        scores.loc[len(scores)-len(self.names),"X"]=np.nan
        data=predict.asof(self.panel,scores,self.names,self.iso[-1:],{self.iso[-1]:{self.names[0],self.names[1]}})
        self.assertEqual(data["X"][self.iso[-1]],{self.names[1]:1.})
        self.assertEqual(len(data["D"][self.iso[-1]]),2)

    def test_frozen_eligibility_not_changed_by_missing_open_tomorrow(self):
        cal=self.iso[95:]
        q=lambda val,d:tape.quote(val,val,1.,(3.e7,.02,5.),d)
        prices={d:{s:q(100.,self.iso[i+94]) for s in self.names} for i,d in enumerate(cal)}
        prices[cal[1]][self.names[0]]["open"]=None
        info=(cal,self.state,{d:{} for d in cal},{"A":{d:{self.names[0]:1.} for d in cal}},prices,{})
        book,summary=ex.run("A/fixed","base",info)
        self.assertEqual(book["targets"][0]["day"],cal[0])
        self.assertEqual(book["orders"][0]["day"],cal[1])
        self.assertEqual(summary["first_gap"],cal[1])
        self.assertEqual(summary["verified_days"],1)
        self.assertIsNone(summary["net"])
