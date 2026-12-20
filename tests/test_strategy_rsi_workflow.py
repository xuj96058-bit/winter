"""Closed-loop research, lineage, budget and held-out-data invariants."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from winter_agents import coordinator, intraday_store
from winter_agents.lab_cloud import CloudError
from winter_agents.strategy_rsi import (author, cloud, journal, judge, mandate, methods, research, sources)
from tests.test_strategy_rsi_core import bars, py


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(sources,"root",return_value=self.tmp/"research"))
        self.enterContext(patch.object(intraday_store,"_location",return_value=self.tmp/"old.sqlite"))
        self.ledger = self.tmp/"winter_a5.sqlite3"
        self.enterContext(patch.object(cloud.visual_upgrade,"_ledger",return_value=self.ledger))
        with closing(sqlite3.connect(self.ledger)) as db,db:
            db.executescript(coordinator._SCHEMA)
        self.send = self.enterContext(patch("early_winter.workbench.chat._send_json"))
        self.frame=bars(54)
        self.get = self.enterContext(patch.object(sources,"market",side_effect=self.market))

    def market(self,s,source,**kwargs):
        return self.frame.copy(),dict(symbol=s,coverage=1.,fingerprint="fixed-test")

    def task(self,mode="C",**extra):
        p=dict(symbols=["AMD"],mode=mode,max_rounds=4)
        p.update(extra)
        return journal.create(mandate.create(**p))

    def positive(self):
        self.frame = bars(500)
        times = self.frame.index
        self.frame["open"]=self.frame["close"]=100.
        self.frame["high"]=101.1
        self.frame["low"]=99.9
        self.frame.loc[(times.hour==9)&(times.minute==40),"open"]=101.
        return self.task("A",basis="formula",entry="minute == 575",exit="minute == 580")


class WorkflowTests(Case):
    def test_a_is_immutable_no_shortcut_to_final_and_no_paid_calls(self):
        rid=self.task("A")
        result=research.run(rid)
        self.assertEqual(result["state"],"completed",result["decision"])
        self.assertEqual(len(result["attempts"]),1)
        self.assertFalse(result["execution_authorized"])
        self.assertIsNone(result["final"])
        self.assertNotIn("opened",result)
        self.assertNotIn("method_report",result)
        self.assertEqual(result["decision"]["status"],"rejected")
        self.assertEqual(research.run(rid)["updated"],result["updated"])
        self.send.assert_not_called()

    def test_repeated_c_uses_only_development_negatives_and_new_structure(self):
        first=research.run(self.task("C",max_rounds=4))
        self.assertTrue(first.get("shortlist"),first.get("decision"))
        self.assertTrue(first["validations"])
        second=research.run(self.task("C",max_rounds=3))
        memo=second["experience"]
        self.assertEqual(memo["studies"],[first["id"]])
        self.assertTrue(memo["lessons"])
        self.assertTrue(all(set(x)=={"method","outcome","issues"} for x in memo["lessons"]))
        self.assertNotIn("validation",json.dumps(memo))
        self.assertNotIn("final",json.dumps(memo))
        self.assertIn("partitions",second["attempts"][0])
        self.assertTrue(second["attempts"][0].get("train"))
        self.assertNotIn(second["attempts"][0]["shape"],memo["rejected"])
        changed=research.run(self.task("C",goal="不同題目",max_rounds=1))
        self.assertFalse(changed["experience"]["studies"])
        self.assertFalse(research.run(self.task("A"))["experience"])
        self.send.assert_not_called()

    def test_positive_fixture_exactly_one_sealed_use(self):
        rid=self.positive()
        d=research.run(rid)
        self.assertEqual(d["state"],"completed",d["decision"])
        self.assertEqual(d["decision"]["status"],"passed",d.get("review"))
        self.assertGreater(d["final"]["lower_daily_bps"],0)
        self.assertTrue(d["seal"])
        self.assertEqual(len([m for m in journal.memories(rid) if m["category"]=="success"]),1)
        other=self.positive()
        second=research.run(other)
        self.assertEqual(second["state"],"blocked",second["decision"])
        self.assertIsNone(second["final"])
        self.assertIn("重疊",second["decision"]["reasons"][0])

    def test_failed_final_is_not_retrained_or_reopened(self):
        rid=self.positive()
        span=judge.periods({"AMD":self.frame})["final"]
        self.frame.loc[span["start"]:, "open"]=100.
        doc=research.run(rid)
        self.assertEqual(doc["state"],"completed",doc["decision"])
        self.assertEqual(doc["decision"]["status"],"rejected")
        self.assertFalse(doc["final"]["passed"])
        self.assertTrue(doc["opened"])
        self.assertEqual(len(doc["attempts"]),1)
        with self.assertRaisesRegex(ValueError,"回流"):
            journal.register(self.task(),["AMD"],span,"train")

    def test_pause_then_resume_reuses_completed_trials(self):
        rid=self.task("B")
        def stop(rid,stage):
            if stage=="已評估第 1 版":
                journal.request(rid,"pause")
        a=research.run(rid,observer=stop)
        self.assertEqual(a["state"],"paused",a["decision"])
        self.assertEqual(len(a["attempts"]),1)
        before=deepcopy(a["attempts"][0])
        journal.request(rid,"resume")
        b=research.run(rid)
        self.assertEqual(b["state"],"completed",b["decision"])
        self.assertEqual(len(b["attempts"]),4)
        self.assertEqual(before,b["attempts"][0])
        self.assertGreater(b["elapsed"],a["elapsed"])
        self.assertEqual(set(b["method_report"]["probes"]),{"base","inv1","dom1","c1"})
        self.assertEqual(len(set(x["shape"] for x in b["attempts"])),4)

    def test_pause_pending_and_cancel_without_loading(self):
        rid=self.task()
        def stop(rid,stage):
            if "隔離" in stage:
                journal.request(rid,"pause")
        d=research.run(rid,observer=stop)
        self.assertEqual(d["state"],"paused")
        self.assertIn("pending",d)
        journal.request(rid,"cancel")
        self.get.reset_mock()
        self.assertEqual(research.run(rid)["state"],"cancelled")
        self.get.assert_not_called()

    def test_expired_stops_before_execution(self):
        doc=journal.load(self.task())
        doc["elapsed"]=10000
        done=research.Session(doc).run()
        self.assertEqual(done["state"],"expired")
        self.get.assert_not_called()

    def test_snapshot_cannot_drift_on_resume(self):
        rid=self.task()
        def pause(rid,phase):
            if phase=="資料已鎖定":
                journal.request(rid,"pause")
        research.run(rid,observer=pause)
        journal.request(rid,"resume")
        self.get.side_effect=lambda *a,**k:(self.frame.copy(),dict(symbol="AMD",coverage=.9,fingerprint="drift"))
        d=research.run(rid)
        self.assertEqual(d["state"],"blocked",d["decision"])
        self.assertFalse(d["attempts"])

    def test_method_evaluation_only_receives_development_trials(self):
        phases=[]
        rid=self.task()
        d=research.run(rid,observer=lambda _,x:phases.append(x))
        self.assertEqual(d["state"],"completed",d["decision"])
        self.assertLess(phases.index("檢驗研究方法"),phases.index("獨立驗證"))
        self.assertFalse(any("最終" in p for p in phases))
        self.assertGreater(d["discovery"]["tested"],500)
        self.assertGreaterEqual(len(set(a.get("behavior") for a in d["attempts"])),2)
        self.assertTrue(any(a.get("responds_to") for a in d["attempts"]))
        for a in d["attempts"]:
            self.assertNotIn("validation",a)
        self.assertEqual(d["attempts"][0]["parent"],None)
        self.assertEqual(d["attempts"][-1]["parent"],2)
        self.send.assert_not_called()

    def test_overlap_racing_reservation(self):
        ids=[self.task() for _ in range(3)]
        span={"start":"2023-01-01","end":"2023-11-30"}
        with ThreadPoolExecutor(3) as pool:
            results=list(pool.map(lambda rid:journal.register(rid,["MSFT","AMD"],span,"final","f"*64),ids))
        self.assertEqual(results.count(""),1)
        self.assertTrue(journal.register(self.task(),["AMD"],span,"final","b"*64))
        self.assertFalse(journal.register(self.task(),["GOOGL"],span,"final","b"*64))

    def test_prior_intraday_exposure_and_manual_data_lookup(self):
        with closing(sqlite3.connect(intraday_store._location())) as db,db:
            db.execute("CREATE TABLE research(symbol TEXT,first_day TEXT,last_day TEXT)")
            db.execute("INSERT INTO research VALUES('AMD','2026-01-11','2026-02-01')")
        span=dict(start="2026-01-01",end="2026-01-30")
        self.assertIn("重疊",journal.register(self.task(),["AMD"],span,"final","1"*64))
        journal.register("manual-exposure",["ON"],span,"explored")
        self.assertIn("重疊",journal.register(self.task(),["ON"],span,"final","2"*64))

    def test_artifact_tamper_protection(self):
        d=research.run(self.task("A"))
        self.assertTrue(journal.read_file(d,"program-v1.py").startswith(b"def strategy"))
        with self.assertRaises(ValueError):
            journal.read_file(d,"../secret")
        (journal.folder(d["id"])/"program-v1.py").write_bytes(b"changed")
        with self.assertRaises(ValueError):
            journal.read_file(d,"program-v1.py")
        d["plan"]["max_dd"]=49.
        with self.assertRaises(ValueError):
            journal.save(d,"tampered")


class MethodsTests(Case):
    def sample(self,s,plan=None):
        key=self.task(symbols=[s])
        doc=journal.load(key)
        doc.update(periods={"train":dict(start="2022-01-03",end="2023-02-03")},policy=methods.active(doc["plan"]))
        doc["attempts"]=[dict(method=name,train=dict(trades=50,return_pct=x,drawdown_pct=1,
                            cost_pct=1,positive_blocks=2),diagnosis=dict(issues=[dict(code="cost")]))
                            for name,x in zip(["interaction","sequence","regime"],[-10,-8,2])]
        journal.save(doc,"test")
        return doc

    def test_unmodified_recursion_candidate_independent_challenges_and_rollback(self):
        doc=self.sample("AMD")
        report=methods.reflect(doc["attempts"],doc["policy"])
        self.assertEqual(report["status"],"challenger")
        self.assertEqual(len(report["stages"]),3)
        self.assertEqual(report["candidate"]["rules"]["cost"][0],"regime")
        key=methods.compare(doc,report)["registered"]
        self.assertIsNotNone(key)
        with journal.connection() as db:
            db.execute("UPDATE methods SET born='2020' WHERE id=?",(key,))
        self.assertFalse(methods.compare(self.sample("AMD"),dict(candidate=None))["tests"])
        for s in ("BAC","MSFT"):
            info=methods.compare(self.sample(s),dict(candidate=None))
            self.assertFalse(info["promoted"])
        self.assertFalse(methods.compare(self.sample("BAC"),dict(candidate=None))["tests"])
        self.assertEqual(methods.active(doc["plan"])["id"],"base")
        info=methods.compare(self.sample("JPM"),dict(candidate=None))
        self.assertEqual(info["promoted"],key)
        self.assertEqual(methods.active(doc["plan"])["id"],key)
        self.assertEqual(methods.rollback(key),"base")
        self.assertEqual(methods.active(doc["plan"])["id"],"base")
        self.assertEqual(methods.registry()[0]["tests"],3)

    def test_method_cannot_write_scoring_or_risk(self):
        tree=methods._tree(dict(rules={"cost":["regime"]}))
        for change in ({"judge.py":"pass"},{"memory.md":'{"risk":0}'},{"systemprompt.md":"change"},
                       {"memory.md":'{"rules":{"cost":["shell"]}}'}):
            with self.assertRaises(ValueError):
                methods._method({**tree,**change})


KEY="unit-test-synthetic-session-only"
MODEL="gpt-6.2-sol"


def response(source):
    obj=dict(method="new_theory",title="均價變動假設",change="每日限定時段",falsifier="成本侵蝕",source=source)
    return dict(model=MODEL,service_tier="default",status="completed",
                usage={"input_tokens":100,"output_tokens":20},output=[dict(type="message",role="assistant",
                       content=[dict(type="output_text",text=json.dumps(obj,ensure_ascii=False))])])


class CloudWorkflowTests(Case):
    def paid(self,**opts):
        return self.task(**{**dict(cloud=True,model=MODEL,max_usd=2.,max_rounds=1),**opts})

    def test_per_task_consent_and_budget_cannot_be_implicit(self):
        doc=journal.load(self.paid())
        with self.assertRaises(CloudError):
            cloud.connect(doc,KEY)
        with self.assertRaises(CloudError):
            cloud.connect(journal.load(self.task()),KEY,consent=True)
        with self.assertRaises(CloudError):
            cloud.connect(journal.load(self.paid(goal="本題不要付費")),KEY,consent=True)
        self.send.assert_not_called()

    def test_program_repair_uses_its_own_stage_no_unseen_data_or_key_in_logs(self):
        rid=self.paid()
        self.send.side_effect=[response(py("1 / 0 > bar.close")),response(py("bar.minute==600"))]
        d=research.run(rid,key=KEY,consent=True)
        self.assertEqual(d["state"],"completed",d.get("decision"))
        self.assertEqual(len(d["attempts"][0]["repairs"]),1)
        self.assertIn("除數",d["attempts"][0]["repairs"][0]["error"])
        self.assertEqual(len(d["receipt"]["calls"]),2)
        self.assertEqual(self.send.call_count,2)
        self.assertNotIn(KEY,json.dumps(journal.load(rid)))
        for args,kw in self.send.call_args_list:
            packet=json.loads(args[1]["input"])
            self.assertFalse(set(packet)&{"final","validation","periods","broker","holdout"})
            self.assertNotIn(KEY,args[1]["input"])
        with closing(sqlite3.connect(self.ledger)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM daily_budget_ledger WHERE state='settled'").fetchone()[0],2)
            self.assertEqual(db.execute("SELECT status FROM jobs").fetchone()[0],"completed")

    def test_completed_task_cannot_pay_for_another_round(self):
        rid=self.paid()
        writer=cloud.connect(journal.load(rid),KEY,consent=True)
        self.send.return_value=response(py("bar.minute==600"))
        doc=research.run(rid,key=KEY,consent=True)
        self.assertEqual(doc["state"],"completed")
        with self.assertRaises(CloudError):
            writer.propose({"ok":True},1)
        self.assertEqual(self.send.call_count,1)
        with closing(sqlite3.connect(self.ledger)) as db:
            options,original=map(json.loads,db.execute("SELECT options,requested_options FROM jobs").fetchone())
            self.assertFalse(options["allow_paid"] or options["strategy_rsi_cloud"])
            self.assertTrue(original["allow_paid"] and original["strategy_rsi_cloud"])

    def test_no_duplicate_send_on_existing_attempt_or_revocation(self):
        rid=self.paid()
        doc=journal.load(rid)
        writer=cloud.connect(doc,KEY,consent=True)
        self.send.return_value=response(py("bar.daily_up"))
        writer.propose({"ok":True},0)
        with self.assertRaises(CloudError):
            writer.propose({"ok":True},0)
        with closing(sqlite3.connect(self.ledger)) as db,db:
            db.execute("UPDATE jobs SET options=json_set(options,'$.strategy_rsi_cloud',json('false'))")
        with self.assertRaises(CloudError):
            writer.propose({"ok":True},1)
        self.assertEqual(self.send.call_count,1)

    def test_ceiling_never_falls_back_to_another_writer(self):
        rid=self.paid(max_usd=.00001)
        d=research.run(rid,key=KEY,consent=True)
        self.assertEqual(d["state"],"failed")
        self.assertFalse(d["attempts"])
        self.send.assert_not_called()
