"""Versioned historical drawdown review. All writes use a temporary directory."""
import copy
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from winter_agents import blend_backtest as b, blend_risk_review as br

DID, RID, CID, SID = [p+"-"+c*64 for p,c in (("FD","a"),("BR","b"),("DC","c"),("QS","d"))]
DAY, SIGNAL = "2026-11-27", "2026-11-25"


def fixture():
    frame = {}
    for minute in range(570, 780, 5):
        px = 70 if minute == 615 else 100
        frame[b._hm(minute)] = dict(open=px, close=px, low=px, high=px, volume=100)
    data = {"A": {DAY:frame}}
    meta = dict(session_last={DAY:"13:00"})
    ranks = [dict(trade_date=DAY,signal_date=SIGNAL,selected=["A"])]
    books = {}
    for key, fees in b.COSTS.items():
        book=b._day_book(data,meta,[DAY],ranks,"open_plus_30m","close_minus_5m",fees["commission_bps"],symbols=["A"])
        books[key]=dict(**fees,books=dict(blend=book))
    p=dict(label="sample", start=DAY,end=DAY,sessions=1,rankings=ranks,scenarios=books,
           omitted_dates=[],omitted_count=0)
    s=dict(pool_kind="qqq_holdings",capital=100000.,top_k=1,universe=["A"])
    r=dict(id=RID,draft_id=DID,confirmation_id=CID,spec=s)
    e=dict(id=SID,draft_id=DID,result_id=RID,confirmation_id=CID,research_only=True,
           trading_authorization=False,incomplete=True,windows=[p])
    return r,e


class RiskReviewTests(unittest.TestCase):
    def test_intraday_loss_can_breach_despite_small_daily_loss(self):
        r,e=fixture()
        rows=br._extended(r,e)
        self.assertEqual(len(rows),2)
        self.assertGreater(rows[0]["drawdown_pct"],29)
        self.assertLess(rows[0]["eod_drawdown_pct"],1)
        self.assertEqual(br._decision(rows)["status"],"exceeded")
        self.assertTrue(br._decision(rows)["incomplete"])

    def test_partial_history_cannot_be_classed_within_limit(self):
        row=dict(incomplete=True,drawdown_pct=0.)
        self.assertEqual(br._decision([row])["status"],"incomplete")
        self.assertEqual(br._decision([dict(incomplete=False,drawdown_pct=10.)])["status"],"within_limit")

    def test_rejects_alternate_evidence_identity_window_trading_scope_and_roster(self):
        for key,value in (("id","invalid"),("draft_id","old"),("result_id",DID),("confirmation_id",SID),
                          ("research_only",False),("trading_authorization",True),("incomplete",False)):
            r,e=fixture()
            with self.subTest(key=key),self.assertRaises(ValueError):
                br._extended(r,dict(e,**{key:value}))
        r,e=fixture()
        with self.assertRaises(ValueError): br._extended(r,dict(e,windows=e["windows"]*2))
        r["spec"]["pool_kind"]="custom"
        with self.assertRaises(ValueError): br._extended(r,e)

    def test_forged_metrics_and_fill_fail(self):
        for tamper in ("nav","fee","price","date","side","dd","amount"):
            r,e=fixture()
            b0=e["windows"][0]["scenarios"]["base"]["books"]["blend"]
            if tamper=="nav": b0["nav"][0]["nav"]+=1
            if tamper=="fee": b0["fills"][0]["commission"]+=1
            if tamper=="price": b0["fills"][0]["price"]+=1
            if tamper=="amount": b0["fills"][0]["shares"]+=1
            if tamper=="date": b0["fills"][0]["date"]=SIGNAL
            if tamper=="side": b0["fills"][0]["side"]="sell"
            if tamper=="dd": b0["metrics"]["max_drawdown_pct"]=-1
            with self.subTest(case=tamper),self.assertRaises(ValueError): br._extended(r,e)

    def test_omitted_day_is_never_counted_as_observed(self):
        r,e=fixture()
        e["windows"][0]["omitted_dates"].append(DAY)
        with self.assertRaises(ValueError): br._extended(r,e)

    def test_intraday_reweighted_ranks_catch_another_selection(self):
        spec=dict(universe=["A","B"],factors=[dict(id="f",direction="strongest",weight_pct=100)],top_k=1)
        ranking,selection=b._combine(spec["factors"],{"f":{SIGNAL:{"A":2.,"B":1.}}},SIGNAL,1,spec["universe"])
        r=dict(trade_date=DAY,signal_date=SIGNAL,ranking=ranking,selected=selection)
        br._ranks(spec,[r],[(SIGNAL,DAY)])
        with self.assertRaises(ValueError): br._ranks(spec,[dict(r,selected=["B"])],[(SIGNAL,DAY)])
        with self.assertRaises(ValueError): br._ranks(spec,[r],[(DAY,DAY)])

    def test_binding_rejects_expired_confirmation_and_distinct_market_source(self):
        r,_=fixture()
        r.update(research_only=True,source={"market":"k"})
        s=r["spec"]
        s["sources"]=r["source"]
        d=dict(id=DID,state="draft",questions=[],spec=s)
        c=dict(id=CID,draft_id=DID,spec_sha256=b._digest(s),permission="historical_backtest_only",
               paper=False,live=False,source_sha256={"market":"k"})
        with patch.object(b,"load",return_value=r),patch.object(b,"_check_spec"),patch.object(br.drafts,"load",return_value=d):
            with patch.object(br.drafts,"confirmation",return_value=c):
                self.assertEqual(br._bind(RID),r)
            for key,val in (("id",SID),("paper",True),("permission","live"),("spec_sha256","x"),("source_sha256",{})):
                with self.subTest(key=key),patch.object(br.drafts,"confirmation",return_value=dict(c,**{key:val})),self.assertRaises(ValueError):
                    br._bind(RID)

    def test_append_only_duplicate_submission_and_read_only_no_write(self):
        r,e=fixture()
        rows=br._extended(r,e)
        report=dict(policy=br.POLICY,limit_pct=br.LIMIT,research_only=True,trading_authorization=False,
                    rows=rows,result_id=RID,draft_id=DID,confirmation_id=CID,supplement_id=SID,**br._decision(rows))
        with tempfile.TemporaryDirectory() as td, patch.object(br,"_db",return_value=Path(td)/"review.db"):
            self.assertEqual(br.history(),[])
            self.assertFalse(br._db().exists())
            with patch.object(br,"assess",return_value=report):
                a=br.review(RID)
                self.assertEqual(br.review(RID),a)
            self.assertEqual(br.load(a["id"]),a)
            other=copy.deepcopy(report)
            other["supplement_id"]="QS-"+"e"*64
            with patch.object(br,"assess",return_value=other):
                self.assertNotEqual(br.review(RID)["id"],a["id"])
            self.assertEqual(len(br.history()),2)
            self.assertFalse(br.load(a["id"])["trading_authorization"])
            with closing(sqlite3.connect(br._db())) as c, c:
                c.execute("UPDATE reviews SET created='changed' WHERE id=?",(a["id"],))
            with self.assertRaises(ValueError): br.load(a["id"])
            with self.assertRaises(ValueError): br.history()


if __name__=="__main__": unittest.main()

