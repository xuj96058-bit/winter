"""Synthetic and isolated. The offline reply language only selects a local template."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from streamlit.testing.v1 import AppTest

import runtime
from tests.test_alpha_ui import study
from winter_agents.alpha_lab import registry, protocol, service, insights
from winter_agents.continuous import alpha_exchange as exchange


def sample():
    doc=study()
    doc.update(id="al-"+"f"*32, version=protocol.VERSION,engine=protocol.engine_hash(),
               protocol_hash="a"*64, signature="b"*64, cloud=False, execution_authorized=False,
               research_only=True,comments="DONT-ECHO-THIS",origin="UNSAFE-QUOTE",
               rounds=[dict(hypothesis="discovery",horizon=10)])
    doc["config"].update(extras=["1m","13f"], rounds=2)
    doc["coverage"]["extras"]["13f"].update(rows=70,features=["f_13f_activity"])
    for row in doc["learning"]["folds"]:
        row["views"]={"all":{"features":["f_13f_activity"]}}
    for row in doc["portfolio"].values():
        row.update(matched=True,unresolved=0,stale_marks=0,rejected={},attribution={"ACMEX":.07})
    return doc


def reply(doc,action="omit_13f"):
    return json.dumps({"source":doc["protocol_hash"],"action":action})


class Exchange(unittest.TestCase):
    def setUp(self):
        root=Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ,WINTER_ISOLATED_TEST="1",WINTER_TEST_ROOT=str(root)))
        self.assertEqual(runtime.storage_root(),root.resolve())

    def test_diagnosis_projection_is_bounded_and_excludes_witness(self):
        d=sample()
        brief=exchange.brief(d)
        self.assertIn("omit_13f",brief["actions"])
        self.assertNotIn("omit_1m",brief["actions"])
        self.assertNotIn("hold_5",brief["actions"])
        self.assertNotIn("hold_10",brief["actions"])
        for text in ("DONT-ECHO","UNSAFE","ACMEX","0.035","0.07","-0.12",d["id"],d["config"]["start"]):
            self.assertNotIn(text,str(brief))
        d["portfolio"]["lightgbm"]["witness_net"]=-999.
        d["learning"]["witness_metrics"]={}
        self.assertEqual(brief,exchange.brief(d))
        self.assertFalse(registry.path().exists())

    def test_no_projection_or_import_for_held_failed_or_missing_trades(self):
        for change in (dict(kind="validation"),dict(state="failed"),dict(cloud=True),
                       dict(signature=None),dict(execution_authorized=True)):
            self.assertEqual(exchange.options(dict(sample(),**change)),{})
        for change in (dict(rejected={"no_fill":1}),dict(matched=False),dict(trades=0),
                       dict(unresolved=1),dict(stale_marks=1)):
            d=sample()
            d["portfolio"]["basic"].update(change)
            with self.assertRaises(ValueError):
                exchange.preview(d,reply(d))

    def test_no_omission_for_witness_only_or_unused_data(self):
        d=sample()
        d["coverage"]["extras"]["form4"]=dict(rows=9999,features=["f_insider_flow20"])
        d["config"]["extras"].append("form4")
        self.assertNotIn("omit_form4",exchange.options(d))
        for fold in d["learning"]["folds"]:
            fold["views"]["all"]["features"].append("f_insider_flow20")
        self.assertIn("omit_form4",exchange.options(d))
        d["config"].update(mode="breakout",extras=["minute_audit"])
        d["coverage"]["minute_audit"]={"status":"partial"}
        self.assertFalse(exchange.usable(d))

    def test_only_single_verified_change_can_pass(self):
        d=sample()
        for a in exchange.options(d):
            cfg=exchange.preview(d,reply(d,a))["config"]
            changed={k for k in cfg if cfg[k]!=d["config"][k]}-{"rounds","use_agenda"}
            self.assertEqual(len(changed),1)
            self.assertTrue(changed <= {"horizon","hypothesis","extras","model","policy"})
            if a.startswith("test_policy_"):
                self.assertEqual(changed,{"policy"})
            if a.startswith("switch_"):
                self.assertEqual(changed,{"model"})
            self.assertEqual((cfg["rounds"],cfg["use_agenda"]),(1,False))
        for text in (None,"[]","{}"," " * 600,reply(d,"eval"),reply(d,"hold_10"),
                     reply(d).replace("aa","ab"),reply(d)[:-1]+',"action":"hold_20"}',
                     reply(d)[:-1]+',"cloud":true}',reply(d)[:-1]+',"validation":1}',
                     reply(d)[:-1]+',"start":"2013-01-01"}',reply(d)[:-1]+',"cost_bps":0}'):
            with self.assertRaises(ValueError):
                exchange.preview(d,text)
        self.assertFalse(registry.path().exists())

    def test_specific_submit_rechecks_source_and_rejects_stale_or_validation(self):
        d=sample()
        with registry.db(True) as db:
            db.execute("INSERT INTO jobs (id,created,state) VALUES (?,1,'completed')",(d["id"],))
        with patch.object(registry,"read",return_value=d),patch.object(exchange,"_matches",return_value=False) as chk,patch.object(service,"_submit",return_value="ok") as send:
            with self.assertRaises(ValueError):
                exchange.submit(d["id"],reply(d))
            chk.return_value=True
            send.assert_not_called()
            self.assertEqual(exchange.submit(d["id"],reply(d)),"ok")
            cfg,origin=send.call_args.args
            self.assertEqual(cfg["extras"],["1m"])
            self.assertIn(d["protocol_hash"],origin)
            self.assertIn("omit_13f",origin)
            with registry.db(True) as db:
                db.execute("UPDATE jobs SET parent='old'")
            with self.assertRaises(ValueError):
                exchange.submit(d["id"],reply(d))
            send.assert_called_once()

    def test_local_planner_uses_latest_complete_not_highest_return(self):
        d=sample()
        later=sample()
        later["portfolio"]["basic"]["matched"]=False
        with registry.db(True) as db:
            for i in range(4):
                db.execute("INSERT INTO jobs (id,created,state,parent) VALUES (?,?,'completed',?)",
                           (str(i),i,"validation" if i==3 else None))
        with patch.object(registry,"read",side_effect=lambda i: {"2":later,"1":d}[i]) as load,patch.object(exchange,"_matches",return_value=True):
            self.assertEqual(service.proposals(),insights.proposals(d))
            self.assertEqual([t.args[0] for t in load.call_args_list],["2","1"])

    def test_ui_reply_preview_has_no_automatic_submit(self):
        d=sample()
        with patch.object(exchange,"submit",return_value="queued") as send:
            app=AppTest.from_string("""
from winter_agents.alpha_lab import ui
from tests.test_alpha_exchange import sample
ui._exchange(sample())
""").run(timeout=20)
            self.assertFalse(app.exception)
            self.assertEqual(len(app.button),0)
            app.text_area[0].input(reply(d,"arbitrary")).run()
            self.assertEqual(len(app.button),0)
            app.text_area[0].input(reply(d)).run()
            self.assertEqual(len(app.button),1)
            send.assert_not_called()
            app.button[0].click().run()
            self.assertFalse(app.exception)
            send.assert_called_once_with(d["id"],reply(d))
