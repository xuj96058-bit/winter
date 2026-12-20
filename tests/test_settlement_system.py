"""End-to-end receipt, append-only review and UI tests on synthetic local data."""
from copy import deepcopy
from datetime import date
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import runtime
from tests.test_alpha_data import Archive, member, synthetic
from tests.test_settlement_quotes import synthetic as bars
from winter_agents.alpha_lab import hub,protocol,registry,service
from winter_agents.alpha_lab.phase10 import design,runner,ten_models
from winter_agents.continuous import alpha_exchange
from winter_agents.settlement_review import core,run


def make_archive():
    days=list(hub.exchange_sessions("XNYS",date(2019,1,2),date(2020,12,31)))
    names=["ZZ"+chr(65+i) for i in range(24)]
    root=service.market_root()
    assert root.is_relative_to(runtime.storage_root()) and runtime.storage_root()!=runtime.ROOT
    root.mkdir(parents=True)
    arc=Archive(root)
    # A known harmless hole on a late holding date. Make this day absent for all
    # names so the review can select an ordinary name without peeking at returns.
    current=date(2020,7,8)
    stocks=[dict(synthetic(day,i+j*9,k),volume=1500000) for j,k in enumerate(names)
            for i,day in enumerate(days) if day!=current]
    arc.write("us_history",stocks)
    arc.write("us_universe",[member(day,k) for k in names for day in days])
    _,aux,_=bars("2020-07-07","2020-07-08")
    for key,record in aux.items():
        arc.write(key,[dict(record,symbol=k) for k in names])
    return design.checked(dict(start=str(days[193]),end=str(days[433]),limit=len(names),top_k=4,
                               train_days=104,folds=2,extras=[])),current.isoformat()


def review_plan(doc,requests):
    entry=dict(id=doc["id"],signature=doc["signature"],protocol_hash=doc["protocol_hash"],
               selection=doc["coverage"]["selection"],role="local",requests=requests)
    return dict(kind=core.KIND,research_only=True,execution_authorized=False,post_hoc=True,
                model_fitting=False,independent_release=False,promotion_allowed=False,cloud=False,
                studies=dict(local=entry))


class EndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root=Path(cls.enterClassContext(TemporaryDirectory()))
        cls.enterClassContext(patch.dict(os.environ,WINTER_ISOLATED_TEST="1",WINTER_TEST_ROOT=str(cls.root)))
        cfg,cls.gap=make_archive()
        with patch.object(runner,"_launch"):
            cls.parent=runner.start(cfg)
        runner.run(cls.parent,debug=True)
        cls.original=registry.read(cls.parent)
        reg=cls.original["registration"]
        cls.name=next(n for n in reg["names"] if n not in reg["witness"])
        cls.plan=review_plan(cls.original,[[cls.name,cls.gap]])
        cls.raw=protocol.encode(cls.plan).encode()
        with patch.object(ten_models,"predict",side_effect=AssertionError("must not refit")):
            cls.review_id=run.review(cls.parent,cls.raw)
        cls.report=registry.read(cls.review_id)

    def test_no_promotion_no_retraining_and_original_preserved(self):
        self.assertEqual(registry.read(self.parent),self.original)
        self.assertEqual(len(registry.summary()),2)
        self.assertFalse(alpha_exchange.usable(self.report))
        self.assertFalse(self.report["gate"]["passed"])
        self.assertFalse(self.report["model_fitting"] or self.report["execution_authorized"])
        self.assertTrue(self.report["post_hoc"] and self.report["original_unchanged"])
        self.assertFalse(self.report["promotion_allowed"] or self.report["independent_release"])
        self.assertTrue(self.report["quotes"]["unchanged_open"])
        self.assertEqual(self.report["quotes"]["changed_rows"],1)
        for m in design.METHODS:
            results=self.report["results"][m]
            self.assertEqual(len(results["ranking"]["offsets"]),11)
            self.assertEqual(set(results["replay"]),set(design.ACTIONS))
            for row in results["replay"].values():
                self.assertTrue(row["original_verified"])
                self.assertEqual(set(row["cases"]),set(core.CASES))
                self.assertTrue(all(v["same_intents"] and not v["new_entries"] for v in row["cases"].values()))
        with self.assertRaises(ValueError):service.validate(self.review_id)
        with self.assertRaises(ValueError):run.review(self.parent,self.raw)
        with self.assertRaises(ValueError):run.review(self.parent,self.raw,expected_hash="0"*64)
        self.assertEqual(len(registry.summary()),2)

    def test_scope_rejects_tampered_witness_new_days_and_duplicate(self):
        witness=self.original["registration"]["witness"][0]
        row=[self.name,self.gap]
        for req in ([row,row],[[witness,self.gap]],[["ABC",self.gap]],[[self.name,"2015-06-02"]],[["bad"]],True):
            with self.assertRaises(ValueError):core.check_source(self.original,req)
        for key,value in dict(cloud=True,research_only=False,post_hoc=1,model_fitting=True,
                              independent_release=True,promotion_allowed=True,execution_authorized=True).items():
            with self.assertRaises(ValueError):core.normalize_plan(self.original,protocol.encode({**self.plan,key:value}).encode())
        for key in ("signature","protocol_hash","selection","role"):
            bad=deepcopy(self.plan)
            bad["studies"]["local"][key]="tampered"
            with self.assertRaises(ValueError):core.normalize_plan(self.original,protocol.encode(bad).encode())
        with self.assertRaises(ValueError):core.check_source(self.report,[])

    def test_read_only_navigation(self):
        from streamlit.testing.v1 import AppTest
        records=registry.summary()
        ui=AppTest.from_string("from winter_agents.alpha_lab import ui\nui.render()",default_timeout=25)
        with patch.object(run,"review",side_effect=AssertionError),patch.object(runner,"start",side_effect=AssertionError):
            ui.run()
            self.assertFalse(ui.exception or ui.error)
            for k in design.METHODS:
                ui.segmented_control(key="supp_model_"+self.review_id).set_value(k).run()
                for v in core.CASES:
                    ui.selectbox(key="supp_case_"+self.review_id).set_value(v).run()
                    self.assertFalse(ui.exception or ui.error)
                    self.assertGreaterEqual(len(ui.dataframe),3)
            ui.button(key="supp_source_"+self.review_id).click().run()
            self.assertFalse(ui.exception or ui.error)
            self.assertEqual(ui.selectbox(key="alpha_record").value,self.parent)
            ui.button(key="supp_next_"+self.parent).click().run()
            self.assertEqual(ui.selectbox(key="alpha_record").value,self.review_id)
            self.assertFalse(ui.exception or ui.error)
        self.assertEqual(records,registry.summary())
