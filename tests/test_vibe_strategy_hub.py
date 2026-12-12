"""Price, timing, provenance and user entry-point checks for the historical Vibe tools."""
import copy
from contextlib import closing
from datetime import date,timedelta
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from winter_agents import vibe_strategy_hub as hub, vibe_strategy_hub_store as store
from winter_agents import vibe_strategy_hub_worker as worker, qqq_study


def journal():
    lines=["datetime,symbol,side,quantity,price,fee"];closes=["symbol,date,close"]
    for i in range(20):
        d=date(2026,1,5)+timedelta(days=i)
        if d.weekday()>4 or d==date(2026,1,19):continue
        lines.extend([f"{d} 10:00:00,AAPL,buy,2,100,.1",f"{d} 14:00:00,AAPL,sell,2,{105+i%2},.1"])
        closes.append(f"AAPL,{d},110")
    return "\n".join(lines).encode(),"\n".join(closes).encode()


class HubTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tests.market_fixtures import qqq_archive, factor_archive
        cls.enterClassContext(qqq_archive())
        cls.enterClassContext(factor_archive())

    def test_native_decay_real_qqq_and_etf_and_direction(self):
        a=hub.decay(qqq_study.RESULT)
        b=hub.decay(next(k for k in hub.candidates(True) if k.startswith("FL-")))
        self.assertEqual(len(a["series"]),20)
        v=a["series"][-1]
        self.assertAlmostEqual(v["baseline_ic_mean"],sum(x["ic"] for x in a["series"][:5])/5,places=5)
        self.assertAlmostEqual(v["rolling_ic_mean"],sum(x["ic"] for x in a["series"][-5:])/5,places=5)
        self.assertEqual(v["n"],101)
        self.assertGreater(len(b["series"]),150)
        self.assertTrue(all(x["n"]==11 and x["signal_date"]<x["start"]<=x["end"] for x in b["series"]))
        self.assertFalse(a["trading_authorization"])

    def test_journal_fifo_temporal_rule_and_repriced_exits(self):
        data,closes=journal()
        r=hub.journal(data,".csv",closes)
        self.assertTrue(r["behavior"])
        self.assertGreaterEqual(r["train_winners"],5)
        self.assertEqual(r["train_complete"]+r["crossing"]+r["test_complete"],r["profiles"][0]["total_roundtrips"])
        self.assertTrue(r["exits"] and r["rules"])
        self.assertEqual(r["exits"][0]["tested"],r["test"][0]["filtered"]["n"])
        self.assertEqual(r["exits"][0]["missing"],[])
        self.assertGreater(r["exits"][0]["base_pnl"],r["exits"][0]["double_pnl"])
        self.assertFalse(r["trading_authorization"])
        self.assertRaises(ValueError,hub.journal,b"bad columns\nxx",".csv")
        self.assertRaises(ValueError,hub.journal,data,".exe")

    def test_daily_basket_size_and_future_taint_rejected(self):
        r=hub.load(qqq_study.RESULT)
        s=copy.deepcopy(r)
        s["spec"]["top_k"]=2
        for rank in s["periods"][0]["rankings"]:rank["selected"]=rank["selected"][:2]
        rows=hub._replay_rows(s,0)
        self.assertTrue(all(len(x["selection"])==2 for x in rows))
        self.assertEqual(rows[0]["score"],sum(x["score"] for x in s["periods"][0]["rankings"][0]["ranking"][:2])/2)
        s["periods"][0]["rankings"][0]["signal_date"]=rows[0]["date"]
        with self.assertRaises(ValueError):hub._replay_rows(s,0)

    def test_rotation_has_two_sided_costs_dividends_and_cash(self):
        # One K=2 rebalance, then a weak signal. Dividends belong to prior holders.
        days=[dict(date="2026-06-01",selection=["A","B"],score=.88,bars={"A":[10,11,0],"B":[10,12,0]}),
              dict(date="2026-06-02",selection=None,bars={"A":[11,12,1],"B":[12,12,0]}),
              dict(date="2026-06-03",selection=["A","B"],score=.6,bars={"A":[13,9,0],"B":[12,8,0]})]
        fee=.0005; units=50000/(1+fee)**2/10
        nav,k=worker._curve(days,.8,fee,True)
        self.assertEqual(k,1)
        self.assertAlmostEqual(nav[-1],units*(25*(1-fee)**2+1),places=5)
        end,k=worker._curve(days,.9,fee,True)
        self.assertEqual((end,k),([100000.]*3,0))

    def test_native_reproducibility_holdout_risk_and_immutable_saving(self):
        rid=qqq_study.RESULT
        with tempfile.TemporaryDirectory() as tmp, patch.object(store,"_db",return_value=Path(tmp)/"wf.sqlite"):
            v=hub.validation(rid)
            self.assertFalse(store.history("VWF"))
            self.assertEqual(v["unused"],0)
            self.assertEqual(v["folds"][-1]["kind"],"final")
            self.assertTrue(all(x["train_end"]<x["start"] for x in v["folds"]))
            a=store.save(rid,0,v)
            self.assertEqual(store.load(a["id"]),a)
            self.assertEqual(store.save(rid,0,v)["id"],a["id"])
            self.assertRaises(ValueError,store.save,rid,0,dict(v,top_k=1))
            risk=store.review(a["id"])
            self.assertEqual((risk["budget_usd"],risk["run_id"],risk["trading_authorization"]),(100000,a["id"],False))
            self.assertEqual(risk["evidence"][-1]["scope"],"stitched")
            self.assertEqual(store.history("VWR",rid)[0]["id"],risk["id"])
            with closing(sqlite3.connect(store._db())) as conn,conn:
                conn.execute("UPDATE records SET stamp='alternate' WHERE id=?",(a["id"],))
            self.assertRaises(ValueError,store.load,a["id"])

    def test_cash_subperiod_does_not_invent_returns(self):
        fixed=hub.fixed(qqq_study.RESULT,0,0)
        self.assertAlmostEqual(fixed["rows"][0]["return_pct"],-3.87656021,places=5)
        self.assertRaises(ValueError,hub.fixed,qqq_study.RESULT,0,.555)

    def test_forms_before_and_after_buttons(self):
        from streamlit.testing.v1 import AppTest
        a=AppTest.from_string("from winter_agents import vibe_strategy_hub_ui as u\nu.show_journal()").run(timeout=30)
        self.assertFalse(a.exception or a.dataframe)
        a.file_uploader[0].upload("training.csv",journal()[0],mime_type="text/csv").run(timeout=30)
        self.assertFalse(a.exception or a.dataframe)
        a.button[0].click().run(timeout=35)
        self.assertFalse(a.exception or a.error)
        self.assertGreaterEqual(len(a.dataframe),3)
        b=AppTest.from_string("from winter_agents import vibe_strategy_hub_ui as u\nu.show_decay()").run(timeout=30)
        b.button[0].click().run(timeout=40)
        self.assertFalse(b.exception or b.error)
        self.assertTrue(b.dataframe)
        c=AppTest.from_string("from winter_agents import vibe_strategy_hub_ui as u,qqq_study as q\nu.show_validation(q.RESULT)").run(timeout=30)
        c.button[-1].click().run(timeout=40)
        self.assertFalse(c.exception or c.error)
        self.assertTrue(c.dataframe)

