"""Temporary tasks with artificial prices, no user account, service, network or orders."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from unittest.mock import patch
from io import BytesIO
from zipfile import ZipFile
import json
import numpy as np

from tests.test_continuous_research import Fixture,SYMS
from tests.test_strategy_rsi_core import bars
from tests.test_science_papers import FEED
from winter_agents.continuous import design,forward,planner,service,store,protocol,samples
from winter_agents.quant_science import algebra,authoring,catalog,ledger,mandate,observation,papers
from winter_agents.strategy_rsi import author,cloud,journal,machine,report


def positive(s,j,n):
    f=bars(n)
    t=f.index
    r=np.random.default_rng(237+j)
    idx=t.normalize().factorize()[0]
    a=100*np.exp(r.normal(0,.011,n).cumsum())
    cue=r.normal(0,.02,n)
    o=np.r_[100.,a[:-1]]*np.exp(cue)
    pay=np.where(np.roll(cue,1)>0,.025,-.006)
    minute=t.hour*60+t.minute
    px=np.where(minute>=900,a[idx],o[idx]*np.where(minute>=590,1+pay[idx],1.))
    f["open"]=f["close"]=px
    f["high"]=px*1.0005
    f["low"]=px*.9995
    f["volume"]=r.integers(800000,2000000,len(t))
    return f


def oracle(doc,topic,frames,index):
    forms=["gap","gap-0.001","tanh(gap)-0.002","clip(gap)-0.003","lag(gap,1)*0.01+gap-0.004",
           "gap+ret*0.01-0.005","gap-avg(ret,3)*0.01-0.006","gap+delta(gap,3)*0.001-0.007"]
    src=author._body("enter = bar.minute == 575 and bar.required and valid(bar.qs_score) and bar.qs_score > 0",
                     "return enter, bar.minute == 595, 0, bar.position")
    item=author.hypothesis("new_theory","人工訊號","只測已知關係","不允許放寬任何標準",src)
    item.update(formula=forms[index])
    return item


class FullWorkflow(Fixture):
    def test_resume_reuses_identical_study_no_relearning_from_validation(self):
        self.frame=bars(310,3)
        frames={s:bars(310,i+1) for i,s in enumerate(SYMS)}
        self.get.side_effect=lambda s,src,**kw:(frames[s],dict(symbol=s,coverage=1.,fingerprint="fixed-test"))
        store.configure(dict(zoo_enabled=False))
        papers._store(papers.parse_feed(FEED),None,None)
        rid=self.new()
        def pause(_,phase):
            if phase=="已評估第 4 版":
                store.command("pause")
        self.run_job(pause)
        part=journal.load(rid)
        self.assertEqual(part["state"],"paused")
        self.assertEqual(len(part["attempts"]),4)
        self.assertTrue(part["science"]["prefix"]["passed"])
        self.assertEqual(set(p["role"] for p in samples.snapshot() if p["role"]=="train"),{"train"})
        self.assertEqual(len(part["science"]["search"]["orders"]),3)
        store.command("resume")
        with patch("winter_agents.quant_science.discovery.discover",side_effect=AssertionError("reran search")):
            def again(_,phase):
                if phase=="獨立開發稽核":
                    store.command("pause")
            self.run_job(again)
            closed=journal.load(rid)
            self.assertEqual(closed["state"],"paused")
            self.assertIn("shortlist",closed)
            self.assertNotIn("model_audit",closed)
            self.assertEqual(part["science"],closed["science"])
            store.command("resume")
            from winter_agents.quant_science import lab
            original=lab._worker
            def never_refit(req,**kwargs):
                self.assertNotEqual(req.get("op"),"learn")
                return original(req,**kwargs)
            with patch.object(lab,"_worker",side_effect=never_refit):
                self.run_job()
        d=journal.load(rid)
        self.assertEqual(d["state"],"completed",d.get("decision"))
        self.assertEqual(part["science"],d["science"])
        self.assertEqual(part["attempts"],d["attempts"][:4])
        self.assertEqual([a.get("intervention") for a in d["attempts"][2:5]],["model_A","model_B","model_AB"])
        self.assertTrue(any(a.get("lineage",{}).get("origin")=="redesign" for a in d["attempts"]))
        self.assertTrue(all(a.get("independent",{}).get("passed") for a in d["attempts"] if a.get("model")))
        self.assertTrue(d["model_audit"]["crosscheck"]["passed"])
        self.assertEqual(d["model_audit"]["simulation"]["evaluations"],14*len(d["model_audit"]["diagnostics"]))
        counts=d["model_audit"]["attempts"]
        self.assertGreater(counts["total"],len(d["attempts"]))
        self.assertEqual(counts["conditions"],sum(counts["condition_breakdown"].values()))
        self.assertEqual(counts["condition_breakdown"]["adverse"],sum(
            r["tested"] for a in d["attempts"] for r in a.get("condition_searches",{}).values() if r["kind"]=="adverse"))
        self.assertNotIn("pending_searches",d)
        self.assertIsNone(d.get("final"))
        self.assertTrue(d["review"]["screen_only"])
        self.assertFalse(d["validations"])
        self.assertEqual(set(r["role"] for r in samples.snapshot()),{"train"})
        self.assertTrue(all(a["independent"]["replayed_cells"]>0 for a in d["attempts"] if a.get("model")))
        self.assertFalse(d["execution_authorized"])
        self.assertEqual(d["decision"]["status"],"rejected")
        self.assertIn("每日模型公式",report.page([d]).decode("utf-8"))
        with ZipFile(BytesIO(report.bundle(d))) as z:
            self.assertTrue({"method-science.json","method-audit.json","SHA256SUMS.txt"}<=set(z.namelist()))
        with store.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM cr_trials WHERE run=?",(rid,)).fetchone()[0],8)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM cr_formula_trials").fetchone()[0],6)
            self.assertEqual(ledger.development(db,"2001-01-01")["issues"],{})
            self.assertTrue(ledger.records(db))
        from streamlit.testing.v1 import AppTest
        app=AppTest.from_string("from winter_agents.continuous.ui import show\nshow(standalone=True)",default_timeout=20).run()
        app.pills(key="cr_page").set_value("science").run()
        self.assertFalse(app.exception,[x.value for x in app.exception])
        self.assertFalse(app.error,[x.value for x in app.error])
        self.assertTrue(any("z(" in x.value or "tanh" in x.value for x in app.code))
        for page in ("模型履歷","期刊與預印本","數學模型庫"):
            app.segmented_control(key="qs_view").set_value(page).run()
            self.assertFalse(app.exception,[x.value for x in app.exception])
            self.assertFalse(app.error,[x.value for x in app.error])
        app.text_input(key="qs_find").set_value("HMM").run()
        self.assertTrue({"hmm","hmm_fit"}<=set(app.dataframe[0].value["代號"]))
        self.assertTrue(any("固定版" in t.value.columns for t in app.dataframe))
        self.assertFalse(app.exception,[x.value for x in app.exception])
        self.send.assert_not_called()

    def test_data_wait_reads_once_and_never_creates_spurious_studies(self):
        store.configure(dict(paper_search=True))
        store.command("start")
        self.assertTrue(store.status()["config"]["science"])
        with patch.object(papers,"refresh") as fetch,patch.object(service,"_agenda",return_value=None):
            self.assertEqual(self.run_job(),"data")
            fetch.assert_called_once()
        with store.connect() as db:
            self.assertFalse(db.execute("SELECT 1 FROM cr_jobs").fetchone())
        self.send.assert_not_called()

    def test_positive_control_passes_every_real_gate_then_decays_in_forward(self):
        self.frames={s:positive(s,j,600) for j,s in enumerate(SYMS)}
        self.frame=self.frames["AMD"]
        def market(s,src,**kw):
            f=self.frames[s].loc[kw.get("start"):kw.get("end")]
            return f,dict(symbol=s,coverage=1.,fingerprint="fixed-test")
        self.get.side_effect=market
        store.configure(dict(zoo_enabled=False))
        original=self.selection()
        original.update(source="hub")
        with patch.object(self,"selection",return_value=original):
            rid=self.new()
        with patch.object(forward,"datetime") as clock,patch.object(design,"propose",side_effect=oracle):
            clock.now.return_value=datetime(2022,1,1)
            self.run_job()
        d=journal.load(rid)
        self.assertEqual(d["decision"]["status"],"passed",d["decision"])
        self.assertTrue(d["robustness"]["model"]["passed"])
        self.assertTrue(d["robustness"]["model"]["risk"]["crosscheck"]["passed"])
        self.assertTrue(d["final"]["model"]["crosscheck"]["passed"])
        self.assertEqual(len(d["robustness"]["folds"]),3)
        self.assertEqual(d["final"]["multiplicity"]["trials"],d["model_audit"]["attempts"]["total"])
        self.assertFalse(d["execution_authorized"])
        item=d["attempts"][d["final"]["index"]]
        observation.verify(d,item)
        bad=deepcopy(d)
        bad["attempts"][d["final"]["index"]]["formula"]="ret"
        self.assertRaises(ValueError,observation.verify,bad,bad["attempts"][d["final"]["index"]])
        for key,val in (("seal","unverified"),("attempt_count",1),("robustness",dict(passed=True))):
            with self.subTest(field=key),self.assertRaises(ValueError):
                observation.verify({**d,key:val},item)
        with store.connect() as db:
            initial=ledger._read(db,ledger._key(item["model"]))
            self.assertEqual(initial["state"],"validated")
            memory=ledger.development(db,"2026-01-01")
        last=d["periods"]["final"]["end"]
        for s,f in self.frames.items():
            new=bars(690)
            new=new.loc[new.index.tz_localize(None).normalize()>last].copy()
            new["volume"]=1000000
            new["open"]=new["close"]=100.
            new["high"]=100.02
            new["low"]=99.98
            import pandas as pd
            self.frames[s]=pd.concat([f,new])
        with patch.object(forward.data,"index",return_value={"us_sip_5m":{"end":"2025-12-31"}}),patch.object(forward,"datetime") as clock:
            clock.now.return_value=datetime(2025,12,31)
            forward.check()
            forward.check()
        with store.connect() as db:
            row=db.execute("SELECT status,body FROM cr_forward WHERE run=?",(rid,)).fetchone()
            self.assertEqual(row[0],"observed",row[1][:200])
            self.assertEqual(len(json.loads(row[1])["curve"]),63)
            self.assertFalse(ledger.eligible(db,item["model"]))
            self.assertEqual(ledger._read(db,ledger._key(item["model"]))["state"],"quarantined")
            self.assertEqual(memory,ledger.development(db,"2026-01-01"))
            self.assertEqual(db.execute("SELECT count(*) FROM seen WHERE run=? AND role='final'",(rid,)).fetchone()[0],4)
        self.send.assert_not_called()

    def test_science_toggle_and_original_short_mandate(self):
        self.assertFalse(mandate.enabled(store.DEFAULTS,self.selection()))
        self.frame=bars(200)
        store.configure(dict(science=False,paper_search=True))
        rid=self.new()
        self.assertNotIn("science",journal.load(rid)["assignment"])

    def test_only_schema_can_supply_formula_and_public_controlled_fields(self):
        source=author._body("return valid(bar.qs_score) and bar.qs_score > 0 and bar.required, bar.day_end, 0, 0")
        class Fake:
            def ask(self,k,prompt,packet,schema,**kwargs):
                self.schema=schema
                return dict(method="new_theory",title="假設",change="新模型",falsifier="比較對照",source=source,formula="ret")
        fake=Fake()
        trial=cloud.Writer.propose(fake,{"science":{"models":{}}},7)
        self.assertEqual(trial["formula"],"ret")
        self.assertIn("formula",fake.schema["required"])
        self.assertNotIn("formula",cloud.SCHEMA["required"])
        self.assertEqual(trial["origin"],"openai")
        from winter_agents.quant_science import lab
        self.assertRaises(ValueError,lab.describe,{},trial)

    def test_untrusted_versions_cannot_change_research_policy(self):
        self.frame=bars(198)
        rid=self.new()
        s=journal.load(rid)
        s["assignment"]["science"]["screen_cap"]=20000
        with journal.connection() as db:
            db.execute("UPDATE tasks SET doc=? WHERE id=?",(store.encode(s).encode(),rid))
            db.commit()
        self.run_job()
        d=journal.load(rid)
        self.assertEqual(d["state"],"blocked")
        self.assertFalse(d.get("opened"))
        self.send.assert_not_called()
