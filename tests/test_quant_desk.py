"""Offline end-to-end research control tests. No secrets, broker or paid model."""
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from winter_agents import quant_agents as agents, quant_desk as desk, quant_committee as c, quant_replay as r


def market(vrp=False):
    days = pd.bdate_range("2018-12-03","2026-11-13")
    cols = ["SPY","^VIX"] if vrp else sorted(r.archive.SYMBOLS)
    rng = np.random.default_rng(924)
    price = pd.DataFrame(100*np.exp(rng.normal(.0002,.014,(len(days), len(cols))).cumsum(axis=0)),
                         index=days, columns=cols)
    if vrp:
        price["^VIX"] = 20 + 9*np.sin(np.arange(len(days))/5)
    return r.Market(price*.997, price, price*0, r.REFERENCE["manifest.json"] if vrp else r.archive.MANIFEST_SHA256)


class QuantDesk(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.test_data = patch.object(r,"load",side_effect=lambda kind:market(kind=="vrp"))
        cls.test_data.start()
        cls.addClassCleanup(cls.test_data.stop)
        cls.doc=c.run()

    def setUp(self):
        self.path=Path(self.enterContext(tempfile.TemporaryDirectory()))/"desk.db"
        with patch.object(c,"run",return_value=self.doc):
            desk.research(self.path)

    def test_config(self):
        self.assertEqual(len(self.doc["returns"]),15)
        self.assertEqual(len(self.doc["strategies"]),5)
        self.assertEqual(self.doc["dates"][-1],c.DEV_END)
        self.assertFalse(self.doc["allocation"]["eligible_for_allocation"])
        for row in self.doc["strategies"].values():
            self.assertFalse(row["execution_authorized"])
            self.assertLess(row["base"]["audit_error"],1e-10)
            self.assertEqual(len(row["prefix_checks"]),3)
            self.assertEqual(row["base"]["first_fills"][0][0] < row["base"]["first_fills"][0][1],True)

    def test_half_turnover_smooths_daily_targets_without_changing_weekly_schedule(self):
        m=market()
        target=m.close*0.
        target.iloc[1,0]=1.
        changed=agents._modify(m,target,"half_turnover")
        np.testing.assert_allclose(changed.iloc[:5,0],[0.,.5,.25,.125,.0625])
        _,report=r.replay(m,changed,2,kind="rotation",verify=True)
        self.assertEqual(report["first_fills"][0][:2],["2018-12-07","2018-12-10"])
        self.assertAlmostEqual(report["first_fills"][0][2],.0625)

    def test_buy_at_open_no_same_day_dividend(self):
        price=pd.DataFrame({"a":[100.,100.,100.,100.]},index=pd.date_range("2020-06-08",periods=4))
        m=r.Market(price,price,price*.01,"synthetic")
        net,result=r.replay(m,price*.01,2,kind="tsmom",verify=True,cost=0)
        np.testing.assert_allclose(net,[0,.01])
        self.assertEqual(result["rebalance_days"],2)

    def test_no_early_access_and_terminal_fees(self):
        m=market()
        w=m.close*0
        w.iloc[-2,0]=1.
        ref,report=r.replay(m,w,len(w)-3,kind="tsmom",verify=True)
        self.assertEqual(report["rebalance_days"],1)
        self.assertAlmostEqual(ref.iloc[-1],1/.997-1-.001-.001/.997)
        self.assertTrue((ref.iloc[:-1]==0).all())
        with self.assertRaises(ValueError):
            r.replay(m,w*2,len(w)-3,kind="rotation")

    def test_holdout_not_a_retry(self):
        with patch.object(desk,"gate",return_value=("eligible",["rotation"])),patch.object(
                c,"open_archive",side_effect=ValueError("failed")):
            with self.assertRaises(ValueError):
                desk.unlock(self.path)
        self.assertEqual(desk.gate(desk.history(self.path))[0],"consumed")
        with self.assertRaises(ValueError):
            desk.unlock(self.path)

    def test_adaptive_search_consumes_eligibility_including_failures(self):
        with patch.object(agents,"challenge",side_effect=RuntimeError("test")):
            with self.assertRaises(RuntimeError):
                desk.experiment("rotation",path=self.path)
        self.assertEqual(desk.gate(desk.history(self.path))[0],"adaptive")
        with self.assertRaises(ValueError):
            desk.unlock(self.path)

    def test_journal_integrity(self):
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE journal SET ts='changed'")
        db.close()
        with self.assertRaises(ValueError):
            desk.history(self.path)

    def test_independent_recomputation_blocks_bad_nav(self):
        m=market()
        with patch.object(r,"audit",return_value=np.ones(20)):
            with self.assertRaises(ValueError):
                r.replay(m,m.close*0,len(m.close)-20,kind="rotation",verify=True)

    def test_offline_budget_and_adaptive_trials(self):
        with self.assertRaises(ValueError):
            desk.cycle(mode="cloud",path=self.path)
        with patch.object(agents,"_cloud",side_effect=AssertionError()):
            one=desk.experiment("rotation",path=self.path)
            two=desk.experiment("rotation",path=self.path)
        self.assertEqual(two["trial_count"],17)
        self.assertNotEqual(one["researcher"]["tool"],two["researcher"]["tool"])
        self.assertFalse(two["execution_authorized"])

    def test_opt_in_budget_reviewer_is_bounded(self):
        with patch.object(agents,"_cloud",side_effect=[("trend_filter",.01),("late_double",.01)]) as mock:
            result=desk.experiment("rotation",path=self.path,mode="cloud",key="synthetic")
        self.assertEqual(mock.call_count,2)
        self.assertEqual(mock.call_args_list[0].args[-1],mock.call_args_list[1].args[-1])
        self.assertNotIn(b"synthetic",c.encode(desk.history(self.path)))
        self.assertFalse(result["execution_authorized"])
        self.assertNotEqual(result["decision"],"eligible_for_holdout")

    def test_untrusted_tool_never_executes(self):
        with patch.object(agents,"_cloud",return_value=("post_order",0.0)):
            with self.assertRaises(ValueError):
                desk.experiment("rotation",path=self.path,mode="cloud",key="synthetic")

    def test_challenge_is_serialized(self):
        with desk._db(self.path) as db:
            desk._append(db,"start",None,dict(family=desk._slot(),kind="rotation",engine="local"))
        with self.assertRaises(ValueError):
            desk.experiment(path=self.path)

    def test_programme_and_tabs(self):
        from streamlit.testing.v1 import AppTest
        from winter_agents import a1, quant_factor_lab
        with patch.object(a1, "PRIVATE",self.path.parent),patch.object(desk,"history",return_value=desk.history(self.path)),patch.object(
                quant_factor_lab,"report",return_value=dict(total=478,pending=0,completed=478,evaluated=0,
                                                            insufficient=478,duplicates=0,eligible=0,cards=[])):
            app=AppTest.from_string("import streamlit as st\nfrom winter_agents.strategy_department_page import show_strategy_department\nst.session_state.setdefault('department-strategy-section','quant')\nshow_strategy_department()").run(timeout=20)
            self.assertFalse(app.exception)
            for view in ("papers","agents","factor","portfolio","forward","rounds"):
                app.segmented_control(key="quant-view").set_value(view).run(timeout=20)
                self.assertFalse(app.exception,view)
                self.assertFalse(app.error,view)
