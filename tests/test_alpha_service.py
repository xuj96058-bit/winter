"""Synthetic end-to-end and isolation tests. No installed hub, old outcomes, credentials or internet."""
from datetime import date
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

import runtime
from tests.test_alpha_data import Archive, member, synthetic
from winter_agents.alpha_lab import (checks, events, hub, independent, insights, protocol,
                                     registry, service, study, worker)
from winter_agents.alpha_lab.intraday import edges
from winter_agents.strategy_rsi import journal


class LocalResearch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.days = list(hub.exchange_sessions("XNYS",date(2020,1,2),date(2022,12,30)))
        cls.names = ["AA"+chr(65+i) for i in range(12)]
        cls.cfg = dict(start=str(cls.days[192]),end=str(cls.days[510]),limit=12,
                       horizon=5,top_k=4,folds=3,train_days=120,rounds=1)

    def setUp(self):
        root=Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ,WINTER_ISOLATED_TEST="1",WINTER_TEST_ROOT=str(root)))
        self.assertEqual(runtime.storage_root(),root.resolve())
        directory=service.market_root()
        directory.mkdir(parents=True)
        self.arc=Archive(directory)
        self.arc.write("us_history",[synthetic(d,i+j*9,k) for j,k in enumerate(self.names) for i,d in enumerate(self.days)])
        self.arc.write("us_universe",[member(d,k) for k in self.names for d in self.days])

    def queue(self,**opts):
        with patch.object(service,"_launch"):
            return service.start({**self.cfg,**opts})

    def test_read_status_no_access_or_start_settings_checked(self):
        self.assertTrue(service.status()["ready"])
        self.assertFalse(registry.path().exists())
        self.assertFalse(service._ledger().exists())
        for extra in (dict(allow_paid=True),dict(cloud=True),dict(train_days=2),dict(limit=True),
                      dict(extras=["/tmp"]),dict(folds=0),dict(cost_bps=-1),dict(horizon=2),
                      dict(mode="bad"),dict(start="2020-01-01"),dict(end="2020-10-16"),
                      dict(top_k=21),dict(rounds=5),dict(use_agenda=True)):
            with self.assertRaises(ValueError):
                self.queue(**extra)
        self.assertFalse(registry.path().exists())

    def test_stop_concurrency_and_stale_action(self):
        rid=self.queue()
        with self.assertRaises(ValueError):
            self.queue()
        with self.assertRaises(ValueError):
            service.stop("al-"+"0"*32)
        service.stop(rid)
        worker.run(rid,debug=True)
        self.assertEqual("stopped",service.status()["state"])
        self.assertFalse(service._ledger().exists())
        new=self.queue()
        with self.assertRaises(ValueError):
            service.stop(rid)
        self.assertEqual(service.status()["active_id"],new)
        service.stop(new)

    def test_killed_worker_recovery_never_steals_live_lock(self):
        rid=self.queue()
        with registry.db(True) as con:
            con.execute("UPDATE jobs SET updated=0 WHERE id=?",(rid,))
        with runtime.try_file_lock(registry.folder()/"worker.lock") as mine:
            self.assertTrue(mine)
            self.assertEqual("queued",service.status()["state"])
        self.assertEqual("failed",service.status()["state"])
        self.assertNotEqual(self.queue(),rid)

    def test_development_auto_advance_exposures_chronology_and_hash(self):
        rid=self.queue(rounds=2)
        worker.run(rid,debug=True)
        result=service.report(rid)
        self.assertEqual("completed",result["state"])
        self.assertFalse(result["execution_authorized"])
        self.assertFalse(result["cloud"])
        self.assertEqual(16,len(result["portfolio"]))
        self.assertTrue({"xgb_basic","xgb_filtered","xgb_shuffled","xgb_filtered_shuffled"}<=result["portfolio"].keys())
        self.assertIn("filtered_shuffled",result["portfolio"])
        self.assertEqual(2,len(result["rounds"]))
        self.assertTrue(result["gate"]["previous_trials"]>0)
        self.assertTrue(result["protocol_hash"])
        self.assertEqual(180,result["coverage"]["warmup_sessions"])
        with journal.connection() as con:
            self.assertEqual(12,con.execute("SELECT count(*) FROM a3_external WHERE role='alpha_dev'").fetchone()[0])
            self.assertEqual(0,con.execute("SELECT count(*) FROM seen").fetchone()[0])
        for row in result["learning"]["folds"]:
            self.assertLess(row["label_end"],row["embargo"])
            self.assertLess(row["embargo"],row["test_start"])
        self.assertEqual(len(result["sensitivity"]),2)
        self.assertEqual(199,len(result["trace"]["days"]))
        with registry.db(True) as con:
            con.execute("UPDATE stages SET body='{}' WHERE id=? AND n=1",(rid,))
        with self.assertRaises(ValueError):
            service.report(rid)
        self.assertEqual([], service.proposals())

    def test_fresh_xgb_and_a_signed_single_change_replay(self):
        from winter_agents.continuous import alpha_exchange
        import json
        rid=self.queue(model="xgboost",fresh_only=True,policy="combined")
        worker.run(rid,debug=True)
        first=registry.read(rid)
        self.assertEqual((first["agenda"]["primary"],first["agenda"]["control"]),("xgboost","xgb_basic"))
        self.assertEqual(first["coverage"]["reused_symbols"],0)
        self.assertTrue(first["coverage"]["fresh_only"])
        self.assertEqual(first["diagnostics"]["trials"],29)
        self.assertEqual(len(first["diagnostics"]["policies"]),4)
        self.assertEqual(set(first["learning"]["xgb_effects"][0]) & {"feature","importance"},{"feature","importance"})
        self.assertTrue(alpha_exchange.usable(first))
        reply=json.dumps(dict(action="add_factors",source=first["protocol_hash"]))
        with patch.object(service,"_launch"):
            child=alpha_exchange.submit(rid,reply)
        worker.run(child,debug=True)
        result=registry.read(child)
        self.assertEqual(result["registration"]["witness"],first["registration"]["witness"])
        self.assertEqual(result["registration"]["names"],first["registration"]["names"])
        self.assertNotEqual(result["coverage"]["event_signature"],first["coverage"]["event_signature"])
        self.assertEqual(result["coverage"]["comparison_signature"],first["coverage"]["comparison_signature"])
        ext=result["diagnostics"]["extension"]
        self.assertEqual(result["diagnostics"]["trials"],30)
        self.assertTrue(ext["control_unchanged"] and ext["aligned"] and ext["matched"])
        self.assertAlmostEqual(ext["delta"]["net"],ext["delta"]["gross"]-ext["delta"]["cost"])
        self.assertEqual(ext["days"],199)
        broken={**result,"coverage":{**result["coverage"],"comparison_signature":"1"*64}}
        with self.assertRaises(ValueError):
            study.diagnostics.extension(first,broken,result["gate"]["trials"])
        self.assertEqual(result["coverage"]["reused_symbols"],12)
        self.assertEqual(result["coverage"]["cohort_source"],rid)
        self.assertFalse(result["coverage"]["fresh_only"])
        self.assertEqual(len(result["coverage"]["factor_catalog"]),11)
        self.assertEqual(result["gate"]["previous_trials"],first["gate"]["trials"])
        self.assertEqual(result["learning"]["score_sha256"]["xgb_basic"],first["learning"]["score_sha256"]["xgb_basic"])
        self.assertEqual(result["kind"],"development")
        seal=result["registration"]["seal"]
        with self.assertRaises(ValueError):
            protocol.replay_source({**result["config"],"horizon":20},seal)
        with self.assertRaises(ValueError):
            protocol.replay_source(result["config"],{**seal,"cohort_signature":"0"*64})
        wrong=self.queue(fresh_only=True)
        with patch.object(hub,"panel",side_effect=AssertionError("unexpected price read")):
            with self.assertRaises(ValueError):
                worker.run(wrong,debug=True)
        with journal.connection() as db:
            db.execute("DELETE FROM a3_external WHERE run=? AND symbol=?",(rid,self.names[0]))
        with patch.object(service,"_launch"):
            missing=alpha_exchange.submit(rid,reply)
        with patch.object(hub,"panel",side_effect=AssertionError("unexpected price read")):
            with self.assertRaisesRegex(ValueError,"用途登記"):
                worker.run(missing,debug=True)
        with journal.connection() as db:
            self.assertEqual(0,db.execute("SELECT count(*) FROM a3_external WHERE role='final'").fetchone()[0])

    def test_xgb_frozen_regime_and_filter_history_in_synthetic_validation(self):
        rid=self.queue(model="xgboost",hypothesis="liquidity",extras=["factors"],policy="regime")
        original=checks.gate
        with patch.object(checks,"gate",side_effect=lambda *a,**k:{**original(*a,**k),"passed":True,"reasons":[]}):
            worker.run(rid,debug=True)
        with patch.object(service,"_launch"):
            other=service.validate(rid)
        wire=study.controls
        def guard(*args,**kwargs):
            self.assertEqual(len(kwargs["reference"]),64)
            self.assertLess(kwargs["reference"].index[-1],args[1].day.min())
            return wire(*args,**kwargs)
        with patch.object(study,"controls",side_effect=guard):
            worker.run(other,debug=True)
        doc=service.report(other)
        self.assertEqual(doc["kind"],"validation")
        self.assertEqual(set(doc["portfolio"]),{"xgb_filtered","formula"})
        self.assertNotIn("diagnostics",doc)
        self.assertEqual(doc["coverage"]["warmup_start"],service.report(rid)["coverage"]["protected_from"])
        self.assertEqual(doc["learning"]["refits"],0)
        self.assertEqual(doc["portfolio"]["formula"]["policy"],"regime")

    def test_freeze_and_spend_exactly_once_only_synthetic_admission_fixture(self):
        rid=self.queue()
        original=checks.gate
        def force_fixture(*args,**kw):
            # Only synthetic data and only this test. No such switch in the worker.
            return {**original(*args,**kw),"passed":True,"reasons":[]}
        with patch.object(checks,"gate",side_effect=force_fixture):
            worker.run(rid,debug=True)
        with patch.object(service,"_launch"):
            validation=service.validate(rid)
        with self.assertRaises(ValueError):
            service.validate(rid)
        observer=hub.panel
        def ensure_before_read(*args,**kwargs):
            if args[2]>self.cfg["end"]:
                with registry.db() as con:
                    self.assertEqual(1,con.execute("SELECT count(*) FROM protocols WHERE id=?",(validation,)).fetchone()[0])
                with journal.connection() as con:
                    self.assertEqual(len(self.names),con.execute("SELECT count(*) FROM a3_external WHERE run=? AND role='final'",
                                                              (validation,)).fetchone()[0])
            return observer(*args,**kwargs)
        with patch.object(hub,"panel",side_effect=ensure_before_read):
            worker.run(validation,debug=True)
        final=service.report(validation)
        self.assertEqual(final["kind"],"validation")
        self.assertEqual(0,final["learning"]["refits"])
        self.assertEqual(126,len(final["trace"]["days"]))
        self.assertEqual(2,len(final["portfolio"]))
        self.assertEqual([],insights.proposals(final))
        self.assertEqual(validation,service.report(rid)["validated_by"])
        with self.assertRaises(ValueError):
            service.validate(rid)
        reused=self.queue(end=str(self.days[660]))
        with patch.object(hub,"panel", side_effect=AssertionError("opened protected data")):
            worker.run(reused)
        self.assertEqual(service.status()["state"],"failed")
        self.assertIn("不足",service.status()["message"])

    def test_changed_snapshot_and_lock_block_reads(self):
        rid=self.queue()
        self.arc.data["new"]="changed"
        self.arc.save()
        with patch.object(hub,"panel", side_effect=AssertionError("read")):
            worker.run(rid)
        self.assertEqual("failed",service.status()["state"])
        self.assertFalse(service._ledger().exists())
        rid=self.queue()
        with journal.research_slot() as acquired:
            self.assertTrue(acquired)
            worker.run(rid)
        self.assertEqual("failed",service.status()["state"])
        self.assertFalse(service._ledger().exists())

    def test_structured_agenda_accepts_only_known_proxy(self):
        with journal.connection() as con:
            con.execute("CREATE TABLE cr_topics(id INTEGER, plan TEXT, status TEXT,updated REAL)")
            con.execute("INSERT INTO cr_topics VALUES(1,?,'queued',0)",
                        (protocol.encode(dict(anchor="vol12",generator="openai",question="UNTRUSTED")),))
        cfg,origin=service.reference(protocol.checked({**self.cfg,"use_agenda":True}))
        self.assertEqual(cfg["hypothesis"],"liquidity")
        self.assertNotIn("UNTRUSTED",origin)
        self.assertNotIn("UNTRUSTED",str(cfg))

    def test_offline_child_process_uses_only_fixture_and_exits(self):
        rid=service.start(self.cfg)
        deadline=time.monotonic()+105
        while time.monotonic()<deadline:
            state=service.status()
            if state["state"] not in registry.BUSY:
                break
            time.sleep(.25)
        self.assertEqual(state["state"],"completed",state["message"])
        result=service.report(rid)
        self.assertTrue(all(x in result["portfolio"] for x in ("ridge","elastic","basic","xgboost")))
        self.assertEqual(result["coverage"]["selected_symbols"],12)
        self.assertTrue(result["research_only"])

    def test_intraday_uses_prior_features_and_does_not_trade_unpublished_day(self):
        days=pd.DatetimeIndex(self.days[190:196])
        start,end=edges(days)
        names=self.names[:2]
        bars=[]
        for name in names:
            for i,d in enumerate(days):
                for j in range(int((end[i]-start[i])//300000)):
                    op=100+.1*j
                    bars.append(dict(symbol=name,day=d.date(),available_on=d.date(),
                                end_ms=int(start[i]+(j+1)*300000),open=op,high=op+.2,low=op-.03,close=op+.1,volume=500))
        self.arc.write("us_sip_5m",bars)
        self.arc.write("us_intraday_checks",[
            dict(day=d.date(),symbol=s,complete=True,upstream_flag=False,available_on=d.date(),
                 close_gap_bps=999. if d==days[2] and s==names[0] else 0.) for s in names for d in days])
        cfg=protocol.checked({**self.cfg,"mode":"breakout","hypothesis":"momentum"})
        panel,usage=hub.panel(service.market_root(),names,str(days[0].date()),str(days[-1].date()))
        frame,fx,_,audit=study.prepare(service.market_root(),panel,cfg,usage,lambda:None)
        issue=frame.loc[frame.day.eq(days[2]) & frame.symbol.eq(names[0])]
        self.assertTrue(len(issue)>0 and issue.eligible.all() and issue.quality_issue.all())
        self.assertTrue(issue.target.isna().all())
        self.assertNotIn("quality_issue",fx)
        self.assertEqual(audit["intraday_audit"]["gap"],len(issue))
        self.assertFalse(frame.loc[frame.day==days[0],"eligible"].any())
        for j in range(1,len(days)):
            actual=frame.loc[(frame.day==days[j]) & frame.symbol.eq(names[0])]
            self.assertTrue(len(actual)>0)
            self.assertTrue(np.allclose(actual.f_mom20,panel.f_mom20.iloc[(j-1)*2]))
            self.assertTrue((actual.label_end==days[j]).all())

    def test_worker_vetoes_network(self):
        for key in ("socket.getaddrinfo","socket.connect","socket.sendto","socket.bind"):
            with self.assertRaises(PermissionError):
                worker._offline(key,())
