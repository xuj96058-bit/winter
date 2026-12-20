"""No market access. Audit classification clocks and entry restrictions independently."""
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from tests.test_alpha_clocks import cfg,daily,tape,folds
from winter_agents.alpha_lab import diagnostics,events,insights,protocol,regimes,replay,study


def universe():
    rows=[]
    for i,day in enumerate(pd.bdate_range("2020-01-02",periods=120)):
        for j,s in enumerate("ABCDEFGHIJK"):
            rows.append(dict(day=day,symbol=s,member=True,f_mom20=(1 if j<(5 if i%2==0 else 4) else -1),
                             f_vol20=(.03 if i in (22,23,78,85) else .02)))
    return pd.DataFrame(rows)


class StateClock(unittest.TestCase):
    def test_current_is_not_in_quantile_and_intraday_lags(self):
        data=universe()
        codes=regimes.classify(data,["K"],False)
        self.assertEqual(codes[:20].tolist(),[4]*20)
        self.assertEqual(codes[20:24].tolist(),[0,2,1,3])
        prior=regimes.classify(data,["K"],True)
        np.testing.assert_array_equal(prior[1:],codes[:-1])
        self.assertEqual(prior[0],4)
        # Prior 20 with exactly five high days, today's value must not affect its threshold.
        data.loc[data.day.isin(data.day.unique()[15:21]),"f_vol20"]=.03
        self.assertEqual(regimes.classify(data,["K"],False)[20],1)

    def test_no_future_diagnostic_or_non_member_leakage(self):
        data=universe()
        a=regimes.classify(data,["K"],False)
        data.loc[data.symbol.eq("K"),["f_vol20","f_mom20"]]=[1e6,1e6]
        data.loc[data.day>=data.day.unique()[60],["f_vol20","f_mom20"]]=[1.,-100.]
        np.testing.assert_array_equal(a[:60],regimes.classify(data,["K"],False)[:60])
        data.loc[data.symbol.eq("J"),"member"]=False
        b=regimes.classify(data,["K"],False)
        data.loc[data.symbol.eq("J"),["f_vol20","f_mom20"]]=[-5.,1e9]
        np.testing.assert_array_equal(b,regimes.classify(data,["K"],False))
        data.loc[data.symbol.isin(list("ABCDF")),"f_vol20"]=np.nan
        self.assertTrue((regimes.classify(data,["K"],False)==regimes.UNKNOWN).all())

    def test_frozen_reference_matches_uninterrupted_trace(self):
        data=universe()
        cutoff=data.day.unique()[84]
        reference=regimes.observations(data[data.day<cutoff],["K"])
        for intraday in (True,False):
            a=regimes.classify(data,["K"],intraday)
            b=regimes.classify(data[data.day>=cutoff],["K"],intraday,reference=reference)
            np.testing.assert_array_equal(a[84:],b)
            with self.assertRaises(ValueError):
                regimes.classify(data,["K"],intraday,reference=reference)

    def test_unknown_thin_or_equal_to_historical_quantile(self):
        data=universe()
        data.loc[data.day==data.day.unique()[20],"f_vol20"]=.02
        self.assertEqual(regimes.classify(data,["K"],False)[20],0)
        data.loc[data.symbol.isin(list("ABCDEK")),"f_mom20"]=np.nan
        self.assertTrue((regimes.classify(data,[],False)==4).all())

    def test_preregistered_choices_and_types(self):
        for args in (dict(model="winner"),dict(policy="auto"),dict(buffer_bps=True),dict(buffer_bps=-1),
                     dict(buffer_bps=101),dict(fresh_only=1),dict(extras=["minute_audit"])):
            with self.assertRaises(ValueError):
                protocol.checked(args)
        for theory in insights.THEORIES:
            plan=insights.agenda(protocol.checked(dict(model="xgboost",hypothesis=theory)))
            self.assertEqual((plan["primary"],plan["control"]),
                             ("xgboost","xgb_basic") if theory=="discovery" else ("xgb_filtered","formula"))

    def test_fresh_aliases_are_blocked_only_for_overlapping_dates(self):
        names=list("ABCDEFGHIJK")
        alias={"A":{"A","OLD"},"OLD":{"A","OLD"}}
        rows=[dict(symbol="OLD",role="alpha_dev",lo="2020",hi="2022"),dict(symbol="B",role="final",lo="2021",hi="2023"),
              dict(symbol="C",role="alpha_dev",lo="2018",hi="2019")]
        new,w,audit=protocol.choose(names,"2020","2021",rows,11,aliases=alias,fresh_only=True)
        self.assertEqual(set(new),set("CDEFGHIJK"))
        self.assertEqual(audit["exclusions"],{"previously_used":1,"protected":1})
        all_,_,rec=protocol.choose(names,"2020","2021",rows,11,aliases=alias)
        self.assertEqual(set(all_),set(new+["A"]))
        self.assertEqual(rec["reused_symbols"],1)


class TradingPolicy(unittest.TestCase):
    def test_removed_stock_no_longer_influences_market_state(self):
        days=pd.bdate_range("2021-01-04",periods=36)
        panel=pd.DataFrame([dict(day=d,symbol=s,member=True,volume=10.,open=100.,close=100.,
                     f_mom20=1. if s in "ABC" else -1.,f_vol20=.02 if i<22 else .08)
                     for i,d in enumerate(days) for s in "ABCDEF"])
        c=cfg(horizon=1,train_days=22,folds=1,policy="regime")
        rows=events.daily(panel,c,["f_mom20","f_vol20"])
        score=np.where(rows.symbol.eq("A"),np.nan,.02)
        predictions=pd.DataFrame(dict(xgboost=score,xgb_basic=score,fold=(rows.clock//100>=22).astype(int)))
        detail=dict(ordinary_score_sha256={"xgboost":"changed"},complete=True,score_sha256={},trials=1)
        args=dict(witness=(),tick=lambda:None)
        plan=dict(primary="xgboost",control="xgb_basic")
        full=regimes.classify(panel,[],False)
        reduced=regimes.classify(panel,["A"],False)
        self.assertEqual((full[22],reduced[22]),(1,3))
        with patch.object(study.learning,"ablate",return_value=(predictions,detail)):
            results=study.sensitivity(rows,panel,plan,{"xgboost":dict(attribution={"A":.1})},
                      dict(xgb_effects=[],ordinary_score_sha256={"xgboost":"original"}),args,c)
        expected=replay.Tape(rows,panel,predictions.fold,["A"],c).run(score,method="xgboost")[0]
        leaked=replay.Tape(rows,panel,predictions.fold,[],c).run(score,method="xgboost")[0]
        self.assertGreater(leaked["trades"],expected["trades"])
        self.assertEqual(results[0]["trades"],expected["trades"])

    def test_cooldown_and_non_model_cutoff(self):
        market=daily()
        model=tape(market,cfg(horizon=2,buffer_bps=10,policy="buffer"))
        v=np.full(len(market),.001)
        self.assertEqual(model.run(v,method="xgboost")[0]["trades"],0)
        formula,_,intent=model.run(v,method="formula")
        self.assertEqual(list(intent),[300,700,1100])
        self.assertEqual(formula["cooldown_skips"],2)
        self.assertEqual(list(model.run(v,policy="standard")[2]),[300,600,900])
        self.assertEqual(model.run(v+1e-8,method="xgb_basic")[2],intent)
        self.assertEqual(regimes.cooldown(cfg(horizon=20)),5)
        self.assertEqual(regimes.cooldown(cfg(horizon=1)),1)

    def test_policy_uses_signal_and_never_changes_exit(self):
        market=daily()
        model=tape(market,cfg(horizon=2))
        v=np.ones(len(market))
        model.states[:]=3
        model.states[2]=0
        row,_,orders=model.run(v,policy="regime")
        self.assertEqual(orders,{300:1})
        self.assertEqual(row["trades"],1)
        self.assertEqual(row["state_pnl"]["up_calm"]["trades"],1)
        self.assertEqual(model.run(v,policy="regime",delay=True)[2],{400:1})
        model.states[:]=4
        self.assertEqual(model.run(v,policy="combined")[0]["trades"],0)
        self.assertEqual(model.run(v,dynamic=True)[0]["trades"],0)
        model.states[:]=1
        self.assertAlmostEqual(model.run(v,dynamic=True)[0]["turnover"],model.run(v)[0]["turnover"]*.5)

    def test_missing_first_minute_no_rerank_and_cooldown(self):
        market=daily(("A","B"))
        settings=cfg(mode="breakout",policy="buffer",top_k=1)
        rows=pd.DataFrame([dict(day=market.day.iloc[4],symbol=s,clock=t,entry_step=t,exit_step=t+2,
                           eligible=True,entry=10.,delayed=10.,exit=11.,open1m_entry=np.nan if s=="A" else 10.,
                           open1m_delayed=10.,open1m_exit=11.,delay_fill_issue=True) for t in (210,215) for s in ("A","B")])
        model=replay.Tape(rows,market,folds(rows,settings),[],settings)
        signal=np.array([.2,.1,.2,.1])
        row,_,orders=model.run(signal,fill="open1m")
        self.assertEqual(orders,{210:1,215:1})
        self.assertEqual(row["trades"],0)
        self.assertEqual(row["rejected"],{"no_fill":2})
        self.assertFalse(diagnostics.complete(row))
        row=model.run(signal)[0]
        self.assertEqual(row["trades"],2)
        self.assertEqual(row["active_names"],2)
        self.assertEqual(row["cooldown_skips"],1)
        self.assertFalse(model.run(signal,delay=True)[0]["matched"])

    def test_states_reconcile_and_incomplete_results_cannot_look_clean(self):
        market=daily(("A","B"))
        settings=cfg(horizon=2,cost_bps=20)
        frame=events.daily(market,settings,["f_mom20"])
        t=replay.Tape(frame,market,folds(frame,settings),["B"],settings)
        t.states[:]=np.arange(len(t.days))%5
        book=t.run(np.ones(len(frame)))[0]
        states=diagnostics._states(t,frame,book,book)
        self.assertEqual(sum(x["candidates"] for x in states),12)
        self.assertAlmostEqual(sum(x["net"] for x in states),book["net"])
        bad={**book,"rejected":{"no_fill":1}}
        self.assertTrue(all(x["net"] is None for x in diagnostics._states(t,frame,book,bad)))
        self.assertIsNone(diagnostics._metrics("standard",bad,book,book,book)["net"])
        wrong={**book,"net":10.}
        with self.assertRaises(ArithmeticError):
            diagnostics._states(t,frame,book,wrong)

    def test_minute_audit_unavailable_partial_and_complete(self):
        cfg0={"extras":["minute_audit"]}
        ok=dict(status="available",eligible=11,verified=11,delay_verified=11,open1m_verified=11,vwap_verified=11)
        for flag,audit in [(True,ok),(False,{}),(False,dict(ok,verified=10)),(False,dict(ok,status="partial"))]:
            gate=dict(passed=True,reasons=[])
            diagnostics.audit_gate(gate,cfg0,dict(minute_audit=audit,eligible_rows=11))
            self.assertEqual(gate["passed"],flag)
        gate=dict(passed=True,reasons=[])
        diagnostics.audit_gate(gate,cfg0,dict(minute_audit=ok,eligible_rows=11),{})
        self.assertFalse(gate["passed"])
