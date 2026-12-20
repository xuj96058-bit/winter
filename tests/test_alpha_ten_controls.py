"""Adversarial tests for time, scope, common slots and incomplete controls."""
from __future__ import annotations

import json
import unittest
from unittest.mock import patch
from copy import deepcopy

import numpy as np
import pandas as pd

from winter_agents.alpha_lab import events,protocol
from winter_agents.alpha_lab.phase10 import contrasts, design, evidence, source


class Labels(unittest.TestCase):
    def setUp(self):
        self.cal=pd.bdate_range("2018-01-10",periods=38)
        self.cfg=design.checked({})
        p=self.panel=pd.MultiIndex.from_product([self.cal,["AA","BB","CC"]],names=["day","symbol"]).to_frame(index=False)
        p["member"]=True
        p["close"]=p["open"]=np.arange(len(p),dtype=float)*.04+16.
        p["volume"]=8000.
        p["f_dfa"]=.5
        p["f_amihud_z"]=1.
        p.loc[11,"member"]=False
        p.loc[101,"open"]=np.nan
        self.rows=events.daily(p,self.cfg,[])

    def test_check_exchange_day_and_future_price(self):
        check=source.check_labels(self.rows,self.panel,self.cal,self.cfg)
        self.assertEqual(check["rows"],114)
        self.assertEqual(check["exit_offset"],11)
        self.assertEqual(check["outside_horizon"],33)
        self.assertEqual(check["mature"],int(self.rows.target.notna().sum()))
        for key,value in [("entry_step",2),("exit_step",2),("clock",0),("target",9.),
                          ("eligible",False),("entry",15.),("delayed",120.),("exit",20.),
                          ("label_end",self.cal[1])]:
            with self.subTest(key=key):
                bad=self.rows.copy()
                bad.loc[0,key]=value
                with self.assertRaises(ValueError):
                    source.check_labels(bad,self.panel,self.cal,self.cfg)

    def test_within_day_tail_requires_every_fold(self):
        frame=self.rows.copy()
        frame["eligible"]=True
        frame["target"]=np.arange(len(frame),dtype=float)*.0001
        scores=pd.DataFrame({k:np.tile([1.,-1.,2.],len(self.cal))
                          for k in ["C","D"]+[f"E_{i}" for i in range(64)]})
        scores["fold"]=np.where(frame.day<self.cal[10],1,2)
        got=contrasts.rank_placebo(frame,scores,())
        self.assertEqual(got["common_days"],27)
        self.assertEqual(got["excluded"]["missing_target"],11)
        self.assertAlmostEqual(got["distribution"]["observed"],.5)
        self.assertEqual(got["distribution"]["right_tail"],1.)
        scores.loc[scores.fold==1,'E_1']=np.nan
        got=contrasts.rank_placebo(frame,scores,())
        self.assertEqual(got["missing_folds"],[1])
        self.assertEqual(got["common_days"],17)
        self.assertIsNone(got["distribution"]["right_tail"])
        self.assertFalse(got["distribution"]["complete"])

    def test_no_label_substitution_no_optional_veto(self):
        frame=self.rows
        scores=pd.DataFrame({k:np.tile([1.,0.,-2.],len(self.cal)) for k in ("A","C","D")})
        scores["F"]=np.nan
        scores["C"]=-scores["C"]
        books={k:{"slots":{80:dict(available=[0,1,2],free=1,cash=20.)}} for k in ("A","C","D")}
        got=contrasts.matched_draws(frame,scores,books)
        self.assertEqual(got["usable_dates"],1)
        self.assertAlmostEqual(got["means"]["C"],frame.target.iloc[2])
        self.assertAlmostEqual(got["means"]["D"],frame.target.iloc[0])
        for key,value in [("target",np.nan),("label_end",self.cal[-1]+pd.Timedelta(days=1))]:
            broken=frame.copy()
            broken.loc[1,key]=value
            post=contrasts.matched_draws(broken,scores,books)
            self.assertEqual(post["usable_dates"],0)
            for f in ("allocation_sha256","draws_sha256"):
                self.assertEqual(got["daily"][0][f],post["daily"][0][f])
        books["C"]["slots"][80]["cash"]=0.
        self.assertEqual(contrasts.matched_draws(frame,scores,books)["dates"],0)

    def test_prior_membership_cash_and_incomplete_market(self):
        names=["AA","BB","CC","DD","EE","FF","GG"]
        panel=pd.MultiIndex.from_product([self.cal,names],names=["day","symbol"]).to_frame(index=False)
        panel["volume"]=10000
        panel["member"]=True
        returns=.005*np.cos(np.arange(len(self.cal)))+.0003
        panel["close"]=np.repeat(100*np.cumprod(1+returns),len(names))
        panel.loc[panel.symbol=="GG","close"]=np.nan
        b=dict(matched=True,trades=5,net=.1,daily_returns=list(returns[1:]*1.5),
               daily=[dict(exposure=2,nav=4)]*(len(self.cal)-1))
        report=contrasts.exposure(panel,{"train_days":1},["GG"],{"D":b})
        self.assertAlmostEqual(report["arms"]["D"]["beta"],1.5)
        self.assertAlmostEqual(report["arms"]["D"]["mean_weight"],.5)
        panel.loc[70,"close"]=np.nan
        report=contrasts.exposure(panel,{"train_days":1},["GG"],{"D":b})
        self.assertEqual(report["complete_days"],len(self.cal)-2)
        self.assertAlmostEqual(report["arms"]["D"]["beta"],1.5)


class Trials(unittest.TestCase):
    def test_tail_no_seed_replacement_or_success_filter(self):
        ref=contrasts.distribution([.05]*64,.06)
        self.assertEqual(ref["right_tail"],1/65)
        got=contrasts.distribution([.05]*63+[None],.06)
        self.assertIsNone(got["right_tail"])
        self.assertEqual(got["n"],63)
        self.assertEqual(got["total"],64)
        tied=contrasts.distribution([.05]*61+[.06]*3,.06)
        self.assertEqual(tied["right_tail"],4/65)

    def test_frozen_design_rejects_unregistered_changes(self):
        for change in [{"horizon":20},{"model":"lightgbm"},{"mode":"breakout"},{"limit":385},
                       {"rounds":2},{"allow_paid":True},{"top_k":1},{"policy":"regime"},{"cost_bps":0},
                       {"extras":["xbrl"]},{"use_agenda":True}]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                design.checked(change)

    def test_external_binding_includes_model_inputs_and_every_seed(self):
        props=dict(market="market",alpha_engine="a",versions={"xgboost":"x"},qlib={"versions":{"pyqlib":"v1"}})
        cfg=design.checked({})
        sel="a"*64
        doc=dict(version=design.VERSION,alpha_engine="a",snapshot="market",models=props["versions"],
                 qlib=props["qlib"],permutations=list(design.SEEDS),guard=protocol.GUARDS,
                 agenda=design.PLAN,arms=design.ARMS,costs=design.rules()["cost"],research_only=True,cloud=False,
                 execution_authorized=False,independent_release=False,
                 studies={"primary":dict(config=cfg,source_id=None,selection=sel)})
        def bind(v):
            return design._binding(json.dumps(v).encode(),cfg,None,sel,props)
        self.assertEqual(bind(doc)["key"],"primary")
        for key,val in (("snapshot","changed"),("independent_release",0),("cloud",True),
                        ("studies",[]),("models",{}),("costs",{}),("permutations",doc["permutations"][:-1])):
            with self.assertRaises(ValueError):bind({**doc,key:val})
        other=deepcopy(doc)
        other["studies"]["primary"]["config"]["rounds"]=True
        with self.assertRaises(ValueError):bind(other)
        other=deepcopy(doc)
        other["studies"]["duplicate"]=other["studies"]["primary"]
        with self.assertRaises(ValueError):bind(other)

    def _inputs(self):
        b=dict(trades=34,matched=True,net=.12,drawdown=.08,days=120,positive_folds=3,
               active_names=7,concentration=.25)
        d=dict(b,net=.2,scenarios={k:dict(b,paired_evaluable=True) for k in ("thin","double","delay")})
        return dict(trial_detail={"fits":101},accounts=dict(A=b,G=b,C=b,D=d),models_verified=True,
                    daily_returns=dict(D=[.0001]*120,C=[.00005]*120),
                    diagnosis=dict(qlib=dict(verified=True),attribution={k:dict(complete=True) for k in ("C","D")}),
                    matched_draws=dict(usable_dates=42),arm_coverage=dict(A=True,G=True),
                    permutations=dict(complete=True,right_tail=1/65),
                    sensitivity=[dict(matched=True,changed=True,net=.18,control_net=.1) for _ in range(2)])

    def test_vetoes_even_profitable_account(self):
        def gate(main):
            return evidence.decide({"xgboost":main,"lightgbm":self._inputs()},0,{"folds":4,"horizon":10})
        with patch.object(evidence.checks,"statistical",return_value=dict(lower_excess=.001,p_adjusted=.01,
                          samples=99999,dsr=dict(probability=.96),pbo=dict(probability=.25))):
            base=self._inputs()
            self.assertTrue(gate(base)["passed"])
            for path,bad in [(("models_verified",),False),(("accounts","D","drawdown"),.11),
                             (("accounts","D","concentration"),.66),(("accounts","D","stale_marks"),1),
                             (("accounts","D","scenarios","delay","paired_evaluable"),False),
                             (("accounts","D","scenarios","thin","net"),-.001),
                             (("permutations","complete"),False),(("permutations","right_tail"),.05),
                             (("sensitivity",0,"changed"),False),(("diagnosis","qlib","verified"),False),
                             (("diagnosis","attribution","C","complete"),False)]:
                change=deepcopy(base)
                section=change
                for key in path[:-1]:
                    section=section[key]
                section[path[-1]]=bad
                v=gate(change)
                self.assertFalse(v["passed"],path)
                self.assertFalse(v["execution_authorized"])
                self.assertFalse(v["independent_release"])
