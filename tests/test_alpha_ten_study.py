"""System-level local replay with production code and synthetic daily data only."""
from __future__ import annotations

from datetime import date
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import runtime
from tests.test_alpha_data import Archive,member,synthetic
from winter_agents.alpha_lab import hub,protocol,registry,service,worker
from winter_agents.alpha_lab.phase10 import artifacts,console,design,runner,ten_execution
from winter_agents.continuous import alpha_exchange


def setup_hub():
    days=list(hub.exchange_sessions("XNYS",date(2019,1,2),date(2020,12,31)))
    names=["ZZ"+chr(65+i) for i in range(24)]
    d=service.market_root()
    assert d.is_relative_to(runtime.storage_root()) and runtime.storage_root()!=runtime.ROOT
    d.mkdir(parents=True)
    arc=Archive(d)
    arc.write("us_history",[dict(synthetic(day,i+j*9,k),volume=1500000) for j,k in enumerate(names)
                            for i,day in enumerate(days)])
    arc.write("us_universe",[member(day,k) for k in names for day in days])
    return design.checked(dict(start=str(days[193]),end=str(days[433]),limit=len(names),
                               top_k=4,train_days=104,folds=2,extras=[]))


class Queue(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ,WINTER_ISOLATED_TEST="1",WINTER_TEST_ROOT=str(self.root)))
        self.assertEqual(self.root.resolve(),runtime.storage_root())

    def test_no_cross_worker_claim_and_no_automatic_validation(self):
        other=registry.submit({},"old",dict(engine="older"))
        runner.run(other,debug=True)
        self.assertEqual(registry.summary()[0]["state"],"queued")
        registry.stop(other)
        with patch.object(service,"report",return_value=dict(state="completed",kind=design.KIND,gate={"passed":True})):
            with self.assertRaises(ValueError):
                service.validate(other)
        self.assertFalse(service._ledger().exists())

    def test_can_stop_without_opening_the_hub(self):
        rid=registry.submit({},"ten",dict(kind=design.KIND))
        with self.assertRaises(ValueError):registry.submit({},"duplicate",dict(kind=design.KIND))
        registry.stop(rid)
        runner.run(rid,debug=True)
        self.assertEqual(registry.summary()[0]["state"],"stopped")
        self.assertFalse(service._ledger().exists())

    def test_file_scope_and_overwrite_guard(self):
        rid="al-"+"2"*32
        for k in ("../bad","C:/other","~","E_0","random"):
            with self.assertRaises(ValueError):artifacts._path(rid,"xgboost",k)
        with self.assertRaises(ValueError):artifacts._path("../other","lightgbm","D")
        with self.assertRaises(ValueError):artifacts._path(rid,"../other","D")
        artifacts.save(rid,"lightgbm","D","f",dict(abc=2))
        with self.assertRaises(ValueError):artifacts.save(rid,"lightgbm","D","f",dict(abc=3))

    def test_precommitted_code_drift_causes_no_exposure(self):
        cfg=setup_hub()
        with patch.object(runner,"_launch"):
            rid=runner.start(cfg)
        with patch.object(design,"engine_hash",return_value="f"*64),self.assertRaises(ValueError):
            runner.run(rid,debug=True)
        self.assertEqual(registry.summary()[0]["state"],"failed")
        with registry.db() as db:
            self.assertEqual(0,db.execute("select count(*) from protocols").fetchone()[0])
        if service._ledger().exists():
            from winter_agents.strategy_rsi import journal
            with journal.connection() as db:
                self.assertEqual(0,db.execute("select count(*) from a3_external").fetchone()[0])

    def test_narrow_subprocess_environment(self):
        rid="al-"+"b"*32
        with patch.dict(os.environ,WINTER_PRIVATE_CANARY="should not pass"), \
                patch.object(runner.subprocess,"Popen") as proc,patch.object(runner.threading,"Thread"):
            runner._launch(rid)
            env=proc.call_args.kwargs["env"]
            self.assertNotIn("WINTER_PRIVATE_CANARY",env)
            self.assertEqual(Path(env["WINTER_TEST_ROOT"]),self.root.resolve())
            self.assertIn("winter_agents.alpha_lab.phase10.runner",proc.call_args.args[0])
            self.assertEqual(env["OMP_NUM_THREADS"],"1")


class EndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root=Path(cls.enterClassContext(TemporaryDirectory()))
        cls.enterClassContext(patch.dict(os.environ,WINTER_ISOLATED_TEST="1",WINTER_TEST_ROOT=str(cls.root)))
        cls.cfg=setup_hub()
        with patch.object(service,"_launch"):
            cls.old=service.start(cls.cfg)
        worker.run(cls.old,debug=True)
        cls.original=registry.read(cls.old)
        with patch.object(runner,"_launch"):
            cls.rid=runner.start(cls.cfg,cls.old)
        runner.run(cls.rid,debug=True)
        cls.doc=registry.read(cls.rid)

    def test_old_job_unchanged_and_still_isolated(self):
        self.assertEqual(registry.read(self.old),self.original)
        self.assertEqual(self.doc["kind"],design.KIND)
        self.assertEqual(self.doc["state"],"completed")
        self.assertEqual(self.doc["registration"]["names"],self.original["registration"]["names"])
        self.assertEqual(self.doc["registration"]["witness"],self.original["registration"]["witness"])
        self.assertFalse(self.doc["independent_release"] or self.doc["cloud"] or self.doc["execution_authorized"])
        self.assertTrue(self.doc["research_only"])
        self.assertFalse(alpha_exchange.usable(self.doc))
        self.assertTrue(self.doc["coverage"]["label_audit"]["verified"])
        with self.assertRaises(ValueError):service.validate(self.rid)
        with self.assertRaises(ValueError):design.prepare(self.cfg,self.rid)
        with self.assertRaises(ValueError):design.prepare({**self.cfg,"top_k":3},self.old)
        self.assertEqual(len(registry.summary()),2)

    def test_all_seeds_and_books(self):
        gate=self.doc["gate"]
        self.assertFalse(gate["primary_registered"])
        self.assertEqual(gate["new_trials"],sum(gate["by_model"].values()))
        for model in design.METHODS:
            m=self.doc["results"][model]
            self.assertTrue(m["diagnosis"]["qlib"]["verified"])
            self.assertTrue(m["reproduction"]["matches"])
            self.assertEqual(m["permutations"]["n"],64)
            self.assertTrue(m["models_verified"])
            self.assertEqual(m["trial_detail"]["independent"],72)
            self.assertGreaterEqual(m["balances"]["checked"],97)
            self.assertLess(m["balances"]["max_abs_error"],1e-9)
            self.assertEqual(m["balances"]["unsettled"],0)
            self.assertEqual(m["trial_detail"]["attribution"],30)
            self.assertGreater(m["matched_draws"]["usable_dates"],0)
            memo=artifacts.load(self.rid,model,"ranking")
            self.assertEqual(len(memo["models"]["folds"]),2)
            for k in design.ACTIONS:
                full=artifacts.load(self.rid,model,k)
                self.assertEqual(ten_execution.public(full),m["accounts"][k])
                self.assertEqual(protocol.digest(full["ledger"]),full["trades_sha256"])
                self.assertEqual(protocol.digest(full["daily"]),full["curve_sha256"])
                self.assertTrue(ten_execution.template(full))

    def test_tamper_and_wrong_body_rejected(self):
        filename=artifacts._path(self.rid,"xgboost","C")
        original=filename.read_bytes()
        try:
            filename.write_bytes(original[:-1]+bytes([original[-1]^1]))
            with self.assertRaises(ValueError):artifacts.load(self.rid,"xgboost","C")
            filename.write_bytes(b"")
            with self.assertRaises(ValueError):artifacts.load(self.rid,"xgboost","C")
        finally:
            filename.write_bytes(original)
        self.assertTrue(artifacts.load(self.rid,"xgboost","C"))

    def test_app_views_are_read_only_and_launch_is_explicit(self):
        from streamlit.testing.v1 import AppTest
        app=AppTest.from_string("from winter_agents.alpha_lab import ui\nui.render()",default_timeout=20)
        records=registry.summary()
        with patch.object(runner,"start",return_value="al-"+"d"*32) as launch:
            app.run()
            self.assertFalse(app.exception)
            self.assertFalse(app.error)
            app.selectbox(key="alpha_record").set_value(self.rid).run()
            for key in console.SECTIONS:
                app.segmented_control(key="ten_view_"+self.rid).set_value(key).run()
                self.assertFalse(app.exception)
                self.assertFalse(app.error)
                self.assertTrue(app.dataframe)
            app.segmented_control(key="alpha_view").set_value("選股驗證").run()
            self.assertFalse(app.exception)
            self.assertFalse(app.error)
            launch.assert_not_called()
            next(b for b in app.button if "登記並開始選股驗證" in b.label).click().run()
            self.assertFalse(app.exception)
            self.assertFalse(app.error)
            launch.assert_called_once()
            self.assertTrue(design.checked(launch.call_args.args[0])["fresh_only"])
        self.assertEqual(records,registry.summary())
