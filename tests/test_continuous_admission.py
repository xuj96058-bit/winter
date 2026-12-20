"""No simulated benefit, planner or model can authorize trades or change Winter's hard gates."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import json
import sqlite3
from unittest.mock import patch

import numpy as np

from tests.test_continuous_research import Fixture
from tests import test_strategy_rsi_workflow as base
from tests.test_strategy_rsi_core import bars, flat, orders, py
from winter_agents import research_budget as ledger, lab_cloud
from winter_agents.strategy_rsi import cloud, journal, mandate, signals
from winter_agents.continuous import funding, planner, insights, store, review, evaluator, samples, forward


class BudgetTests(Fixture):
    def test_off_by_default_explicit_separate_consent_windows_binding(self):
        with self.assertRaises(ValueError):
            funding.grant(store.DEFAULTS,base.KEY)
        self.assertRaises(funding.Wait, funding.credential,store.status())
        funding.grant(store.DEFAULTS,base.KEY,confirmed=True)
        s=store.status()
        self.assertEqual(funding.credential(s),base.KEY)
        self.assertNotIn(base.KEY,store.encode(s))
        p=funding._file(s["grant_id"])
        self.assertNotIn(base.KEY.encode(),p.read_bytes())
        with patch.object(funding.background_mandate,"_identity",return_value="other"):
            with self.assertRaises(funding.Wait):
                funding.credential(s)
        with self.assertRaises(ValueError):
            store.configure({**s["config"],"daily":2.5})
        store.configure({**s["config"],"daily":1.5})
        self.assertEqual(funding.credential(store.status()),base.KEY)
        funding.revoke()
        self.assertFalse(p.exists())
        self.assertFalse(store.status()["config"]["cloud"])
        self.send.assert_not_called()

    def test_mock_paid_stage_summary_and_revocation_never_persists_key(self):
        rid,w=self.writer()
        self.send.return_value=base.response(py("bar.minute == 600"))
        result=w.propose({"safe":True},2)
        self.assertEqual(result["origin"],"openai")
        self.assertEqual(self.send.call_count,1)
        fees=funding.summary()
        self.assertGreater(fees["daily"],0)
        self.assertEqual(fees["daily"],fees["month"])
        self.assertEqual(w.receipt()["cost_usd"],fees["daily"])
        self.assertEqual(fees["daily"],fees["shared"]["settled_usd"])
        with self.assertRaises(lab_cloud.CloudError):
            w.propose({"safe":True},2)
        funding.revoke()
        with self.assertRaises(funding.Wait):
            w.propose({"safe":True},3)
        self.run_job()
        self.assertEqual(store.status()["intent"],"off")
        self.assertEqual(journal.load(rid)["state"],"cancelled")
        self.assertEqual(self.send.call_count,1)
        with closing(sqlite3.connect(self.ledger)) as db:
            self.assertNotIn(base.KEY,"\n".join(db.iterdump()))
            self.assertFalse(json.loads(db.execute("SELECT options FROM jobs").fetchone()[0])["allow_paid"])

    def test_day_cap_is_atomic_without_secondary_ledger_and_does_not_use_macro(self):
        rid,w=self.writer()
        with patch.object(funding.background_mandate,"connection",side_effect=AssertionError):
            first=w._reserve("crsi_example",1.5)
            self.assertEqual(funding.summary()["reserved"],1.5)
            with self.assertRaises(funding.Wait):
                w._reserve("crsi_next",.6)
            opts=dict(job_id=w._job,stage="crsi_second",requested_usd=.6,job_limit_usd=3.)
            with self.assertRaises(funding.Wait):
                ledger.reserve_paid_call(self.ledger,**opts)
            ledger.settle_paid_call(self.ledger,first,actual_usd=.3)
            self.assertEqual(funding.summary()["daily"],.3)
            self.assertEqual(funding.summary()["reserved"],0.)
            self.assertAlmostEqual(funding.summary()["available"],1.7)
            self.send.assert_not_called()

    def test_month_rollover_on_hong_kong_dates_and_shared_five_dollar_cap(self):
        rid,w=self.writer()
        s=store.status()
        store.configure({**s["config"],"monthly":.7})
        day=store.day()
        with closing(sqlite3.connect(self.ledger)) as db,db:
            ledger.ensure_daily_schema(db)
            cols=("reservation_id,hk_date,job_id,stage,state,reserved_usd,charged_usd,lease_until,created_at,updated_at")
            db.execute("INSERT INTO daily_budget_ledger("+cols+") VALUES(?,?,?,?,?,?,?,?,?,?)",
                       ("p",day[:8]+"01","old","crsi_old","settled",.65,.65,"","",""))
            db.execute("INSERT INTO daily_budget_ledger("+cols+") VALUES(?,?,?,?,?,?,?,?,?,?)",
                       ("q",day,"other","macro","settled",3.,3.,"","",""))
        s=funding.summary()
        self.assertAlmostEqual(s["month"],.65)
        self.assertAlmostEqual(s["available"],.05)
        with self.assertRaises(funding.Wait) as cm:
            w._reserve("crsi_new",.1)
        self.assertEqual(cm.exception.wake,store.next_day(month=True))
        self.assertEqual(funding.summary(store.next_day(month=True))["month"],0.)
        stamp=int(datetime(2026,1,31,16,0,tzinfo=timezone.utc).timestamp())
        self.assertEqual(store.day(stamp),"2026-02-01")
        self.assertEqual(store.day(stamp-1),"2026-01-31")
        self.assertEqual(store.day(store.next_day(stamp,month=True)),"2026-03-01")

    def test_budget_pause_and_resumption_use_same_job(self):
        rid,w=self.writer()
        reservation=w._reserve("crsi_first",1.95)
        self.run_job()
        self.assertEqual(store.status()["current"],rid)
        self.assertEqual(journal.load(rid)["state"],"paused")
        self.assertEqual(store.status()["phase"],"budget")
        self.assertEqual(len(journal.load(rid)["attempts"]),2)
        self.assertEqual(self.run_job(),"waiting")
        self.send.assert_not_called()
        ledger.settle_paid_call(self.ledger,reservation,actual_usd=.1)
        w._record("crsi_first",.1)
        store.command("check")
        self.send.return_value=base.response(py("bar.day_start"))
        self.run_job()
        self.assertGreater(self.send.call_count,0)
        self.assertEqual(len(insights.history()),1)
        store.command("stop")
        self.run_job()

    def test_timeouts_conservatively_charge_one_ceiling_no_resend(self):
        rid,w=self.writer()
        self.send.side_effect=TimeoutError("sensitive message")
        for _ in range(2):
            with self.assertRaises(lab_cloud.CloudError):
                w.propose({"safe":"ok"},3)
        self.assertEqual(self.send.call_count,1)
        info=funding.summary()
        self.assertGreater(info["uncertain"],0)
        self.assertEqual(info["daily"],info["uncertain"])
        self.assertNotIn("sensitive",json.dumps(journal.load(rid)))

    def test_retry_bounded_to_explicit_released_rate_limits(self):
        rid,w=self.writer()
        rejected=RuntimeError("no raw 429")
        rejected.http_status=429
        self.send.side_effect=rejected
        for i in range(2):
            with self.assertRaises(funding.Wait):
                w.propose({"call":"x"},3)
            with self.assertRaises(funding.Wait):
                w.propose({"call":"x"},3)
            self.assertEqual(self.send.call_count,i+1)
            with closing(sqlite3.connect(self.ledger)) as db,db:
                db.execute("UPDATE cr_retry SET after_ts=0")
        with self.assertRaises(lab_cloud.CloudError):
            w.propose({"call":"x"},3)
        self.assertEqual(self.send.call_count,3)
        self.assertEqual(funding.summary()["daily"],0.)
        with self.assertRaises(lab_cloud.CloudError):
            w.propose({"call":"x"},3)
        self.assertEqual(self.send.call_count,3)

    def test_author_sees_only_safe_development_fields(self):
        rid=self.new(paid=True)
        made=[]
        def reply(endpoint,payload,headers):
            packet=json.loads(payload["input"])
            self.assertEqual(endpoint,"https://api.openai.com/v1/responses")
            self.assertFalse(payload["store"])
            self.assertFalse({"final","validation","holdout","periods","broker","source_path"}&set(packet))
            self.assertNotIn(base.KEY,payload["input"])
            made.append(payload["text"]["format"]["name"])
            if made[-1].endswith("agenda"):
                proposal=dict(anchor="gap",context="vol12",condition="low",direction="high",family="timing",
                              lane="deepen",need="quality",question="延後入場能否提高穩定性？",
                              why="測量成交偏差",prediction="延遲後仍有效",falsifier="收益消失",experiment="配對對照")
                ans=base.response("")
                ans["output"][0]["content"][0]["text"]=json.dumps(
                      dict(proposals=[proposal],critique="成本掩蓋訊號",alternative="不同狀態"),ensure_ascii=False)
                return ans
            if len(made)==1:
                return base.response("import os")
            return base.response(py(["bar.day_start","bar.top5","bar.bottom5","bar.ready30","bar.last_hour",
                                      "bar.first_hour","bar.daily_up","bar.daily_down","bar.bull5"][len(made)-2]))
        self.send.side_effect=reply
        self.run_job()
        doc=journal.load(rid)
        self.assertEqual(doc["state"],"completed",doc.get("decision"))
        self.assertTrue(doc["attempts"][2]["repairs"])
        self.assertEqual(doc["attempts"][2]["origin"],"openai")
        self.assertEqual(doc["agenda"]["critique"],"成本掩蓋訊號")
        self.assertTrue(any(r["plan"]["generator"]=="openai" for r in insights.topics()))
        self.assertFalse(doc["execution_authorized"])
        self.assertTrue(all(x.startswith("crsi_") for x in made))
        self.assertEqual(len(made),len(set(made)))
        self.assertNotIn(base.KEY,json.dumps(doc))

    def test_manual_connection_cannot_bypass_scope(self):
        rid,w=self.writer()
        doc=journal.load(rid)
        with self.assertRaises(funding.Wait):
            cloud.connect(doc,"another-offline-key",consent=True)
        blank={**doc}
        blank.pop("continuous")
        with self.assertRaises(lab_cloud.CloudError):
            cloud.connect(blank,base.KEY,consent=True)
        self.send.assert_not_called()


class EvaluationTests(Fixture):
    def test_five_day_sign_test_and_more_trials_tighten_policy(self):
        curve=[[str(i),100+i] for i in range(1,151)]
        a=evaluator.multiplicity(curve,100,1,8)
        self.assertTrue(a["passed"])
        b=evaluator.multiplicity(curve,100,5,12)
        self.assertLess(b["threshold"],a["threshold"])
        self.assertFalse(evaluator.multiplicity(curve[:30],100,1,8)["passed"])
        self.assertFalse(evaluator.multiplicity([["x",100]]*150,100,1,8)["passed"])

    def test_delay_disallows_gap_and_barrier(self):
        f=flat()
        f["required"]=True
        delayed=evaluator.delayed({"A":f},{"A":orders()})["A"]
        self.assertEqual(delayed[:,0].tolist(),[0,1,0,0,0])
        f.loc[f.index[1],"reset_state"]=True
        self.assertEqual(evaluator.delayed({"A":f},{"A":orders()})["A"][:,0].sum(),0)
        f.loc[f.index[1],"reset_state"]=False
        self.assertEqual(evaluator.delayed({"A":f},{"A":orders(stop=99.9)})["A"][:,0].sum(),0)

    def test_raw_and_delayed_walkforward_and_disjoint_stocks(self):
        p=mandate.create(mode="C",symbols=["AAPL","MSFT"])
        frames={"AAPL":signals.prepare(bars(65),p),"MSFT":signals.prepare(bars(65,3),p)}
        w={"AMD":signals.prepare(bars(65,4),p),"XOM":signals.prepare(bars(65,5),p)}
        result=evaluator.validate(frames,w,py("bar.day_start"),p)
        self.assertFalse(result["passed"])
        self.assertEqual(len(result["folds"]),3)
        self.assertTrue(result["folds"][0]["end"]<result["folds"][1]["start"])
        self.assertEqual(set(result["regimes"]),{"down","up","flat"})
        self.assertTrue({"triple","delayed","max_hold_plus","risk_pct_minus","witness","without_best_usd"}<=result.keys())

    def test_unseen_results_do_not_change_transferred_memory(self):
        doc=journal.load(self.new())
        valid=dict(index=0,method="trail",outcome="inconclusive",diagnosis={"issues":[]},fields=["gap"],
                   train=dict(trades=19,positive_blocks=1,return_pct=0.,cost_pct=1.,gross_pct=1.))
        doc.update(attempts=[valid],final=dict(private=41021),decision=dict(status="rejected"),
                   validations=[dict(index=0,metrics=dict(return_pct=49.99),stress=dict(return_pct=-39.99))])
        rep,mem=review.examine(doc)
        doc["validations"][0]["metrics"]["return_pct"]=-55.
        self.assertEqual(review.examine(doc)[1],mem)
        self.assertIn("49.99",json.dumps(rep))
        self.assertNotIn("49.99",json.dumps(mem))
        self.assertNotIn("41021",json.dumps(mem))
        self.assertNotIn("final",json.dumps(mem))

    def test_forward_only_after_all_gates(self):
        rid=self.new()
        doc=journal.load(rid)
        with store.connect(True) as db:
            forward.enqueue(db,doc)
            self.assertEqual(db.execute("SELECT count(*) FROM cr_forward").fetchone()[0],0)
            doc.update(periods=self.selection()["periods"],decision=dict(status="passed"))
            forward.enqueue(db,doc)
            self.assertGreaterEqual(db.execute("SELECT after_day FROM cr_forward").fetchone()[0],
                                    doc["periods"]["final"]["end"])

    def test_planner_signatures_dont_change_with_text(self):
        self.new()
        original=insights.topics()[0]["plan"]
        other={**original,"question":"同義改寫，數字 40","why":"新包裝"}
        self.assertEqual(planner.key(original),planner.key(other))
        self.assertEqual(planner.similarity(original,other),1)
        self.assertAlmostEqual(sum(planner.WEIGHTS.values()),1)
        self.assertAlmostEqual(sum(planner.MIX.values()),1)


    def test_positive_oracle_all_gates_immutable_and_once_only(self):
        # Designed input only. An obvious mechanically repeated move must survive the evaluator.
        from winter_agents.continuous import design
        from winter_agents.strategy_rsi import author
        self.frame=bars(550)
        dates=self.frame.index.normalize()
        j=np.unique(dates.asi8,return_inverse=True)[1]
        minute=self.frame.index.hour*60+self.frame.index.minute
        opening=100*(1+.055*np.sin(j/7))
        px=opening*np.where(minute>=590,1.018,1.)
        self.frame["open"]=px
        self.frame["close"]=px
        self.frame["high"]=px*1.0005
        self.frame["low"]=px*.9995
        self.frame["volume"]=1000.
        rid=self.new()
        def oracle(doc,topic,frames,index):
            source=("def strategy(bar, memory):\n    return bar.minute == 575 and bar.required, "
                    "bar.minute == 595, 0, bar.position\n") if index else py("bar.last_hour and bar.required")
            return author.hypothesis("new_theory","synthetic","oracle","failure",source)
        with patch.object(design,"propose",side_effect=oracle):
            self.assertEqual(self.run_job(),"studied")
        result=journal.load(rid)
        self.assertEqual(result["decision"]["status"],"passed",result.get("decision"))
        self.assertTrue(result["robustness"]["passed"])
        self.assertEqual(len(result["robustness"]["folds"]),3)
        self.assertTrue(result["final"]["multiplicity"]["passed"])
        self.assertFalse(result["execution_authorized"])
        self.assertEqual(len([r for r in samples.snapshot() if r["role"]=="final"]),4)
        with store.connect() as db:
            self.assertEqual(db.execute("SELECT status FROM cr_forward WHERE run=?",(rid,)).fetchone()[0],"waiting")
        with self.assertRaises(ValueError):
            journal.register(self.task(),["AMD"],self.selection()["periods"]["final"],"train")
        self.send.assert_not_called()

    def test_waiting_credential_job_can_be_paused_then_stopped(self):
        rid=self.new(paid=True)
        store.command("pause")
        self.assertEqual(self.run_job(),"pause")
        self.assertEqual(store.status()["phase"],"paused")
        self.assertEqual(journal.load(rid)["state"],"paused")
        store.command("stop")
        self.run_job()
        self.assertFalse(store.active())
        self.send.assert_not_called()
