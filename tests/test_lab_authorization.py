"""End-to-end checks for consent, role boundaries, immutable holdout and cost tracking."""
from contextlib import closing
import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tests.test_lab_cloud import MODEL, TEST_KEY, response
from tests.test_lab_research import quotes,metadata
from tests.test_strategy_document import pdf
from early_winter import task_documents
from winter_agents.coordinator import Coordinator
from winter_agents import lab_data
from types import SimpleNamespace


class AuthorizedLabTests(TestCase):
    question="自主研究 SPY QQQ，研究想法「五日動能」，每週，最多 3 輪"

    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()))
        self.store=self.root/"knowledge.db"
        self.c=Coordinator(self.root,start_worker=False,workbench_sources=SimpleNamespace(knowledge_db=self.store))
        self.addCleanup(self.c.close)
        self.cid=self.c.create_conversation()["id"]
        self.enterContext(patch("winter_agents.coordinator._environment_connection",side_effect=AssertionError("no implicit connection")))
        self.enterContext(patch("winter_agents.model_tools.choose_fields",side_effect=AssertionError("news provider")))
        self.enterContext(patch("requests.Session.request",side_effect=AssertionError("real connection")))
        self.load=self.enterContext(patch.object(lab_data,"load",return_value=(quotes(),metadata())))
        self.send=self.enterContext(patch("early_winter.workbench.chat._send_json",side_effect=self.transport))
        self.options=dict(research_provider="openai",research_model=MODEL,lab_cloud=True,allow_paid=True,
                          max_usd=3.,autonomous_research=True)
        self.values=dict(formula_1=dict(status="formula",expression="roc(close,5)"),
                         design=dict(decision="consistent",focus="sampling"),
                         diagnosis=dict(tool="smooth",reason="cost_sensitive"),
                         challenge=dict(decision="diagnostic",concern="selection_bias"))
        self.calls=[]

    def transport(self,endpoint,payload,headers):
        self.assertEqual(endpoint,"https://api.openai.com/v1/responses")
        self.assertFalse(payload["store"])
        self.assertEqual(headers["Authorization"],"Bearer "+TEST_KEY)
        self.assertEqual(self.options["research_model"],payload["model"])
        name=payload["text"]["format"]["name"].removeprefix("lab_")
        self.calls.append(name)
        self.assertNotIn(TEST_KEY,json.dumps(payload))
        for token in ("2024-04-29","available_at","warmup","dataset_id","bars_sha256","funding_bps","initial_cash"):
            self.assertNotIn(token,payload["input"])
        reply=response(model=payload["model"])
        reply["output"][-1]["content"][0]["text"]=json.dumps(self.values[name])
        return reply

    def task(self,question=None,opts=None,key=TEST_KEY):
        job=self.c.submit(self.cid,question or self.question,options=opts or self.options,
                          research_api_key=key,request_id="one",as_of="2025-01-01")
        self.assertTrue(self.c.run_once())
        out=self.c.get_job(job["id"])
        self.assertEqual(out["status"],"completed",out.get("error"))
        self.assertNotIn(TEST_KEY,json.dumps(out))
        self.assertNotIn(job["id"],self.c._research_keys)
        return out

    def test_paid_handoff_and_lock(self):
        out=self.task()
        self.assertEqual(self.calls,["formula_1","design","diagnosis","challenge"])
        audit=out["result"]["a3"]["lab"]
        self.assertEqual(audit["cloud"]["model"],MODEL)
        self.assertEqual(len(audit["cloud"]["calls"]),4)
        self.assertFalse(out["result"]["risk"]["checks"])
        self.assertGreater(out["research_budget"]["charged_upper_usd"],0)
        self.assertAlmostEqual(out["research_budget"]["charged_upper_usd"],audit["cloud_usd"],places=5)
        self.assertEqual(out["research_budget"]["reserved_usd"],0)
        self.c.submit(self.cid,self.question,options=self.options,research_api_key=TEST_KEY,
                      request_id="one",as_of="2025-01-01")
        self.assertFalse(self.c.run_once())
        self.assertEqual(self.send.call_count,4)
        with closing(sqlite3.connect(self.c.db_path)) as db:
            self.assertGreater(db.execute("SELECT count(*) FROM envelopes WHERE body LIKE '%research.handoff%'").fetchone()[0],5)
            dump="\n".join(db.iterdump())
            self.assertNotIn(TEST_KEY,dump)

    def test_no_consent_no_model(self):
        out=self.task(opts={"autonomous_research":True,"allow_paid":True,"research_model":MODEL})
        self.assertEqual(out["result"]["a1"]["type"],"historical_data_gap")
        self.assertIn("授權",out["result"]["a1"]["markdown"])
        self.send.assert_not_called()

    def test_consent_must_be_explicit(self):
        for changes in (dict(allow_paid=False),dict(research_provider="local_qwen"),dict(max_usd=0),dict(lab_cloud=1)):
            with self.assertRaises(ValueError):
                self.c.submit(self.cid,self.question,options=dict(self.options,**changes),research_api_key=TEST_KEY)
        with self.assertRaises(ValueError):
            self.c.submit(self.cid,self.question,options=self.options)
        self.send.assert_not_called()

    def test_simple_formula_does_not_consume_authorization(self):
        out=self.task("回測 SPY QQQ，因子公式=roc(close,5)")
        self.assertEqual(out["result"]["a3"]["type"],"lab_report")
        self.send.assert_not_called()

    def test_failure_no_downgrade(self):
        self.send.side_effect=TimeoutError("no network")
        out=self.task()
        self.assertEqual(out["result"]["a1"]["type"],"historical_data_gap")
        self.assertGreater(out["research_budget"]["charged_upper_usd"],0)
        self.assertEqual(self.send.call_count,1)
        self.load.assert_not_called()

    def test_counterexample_stops_holdout(self):
        self.values["challenge"]["decision"]="halt"
        out=self.task()
        a=out["result"]["a3"]
        self.assertNotIn("lock",a["lab"])
        self.assertEqual(a["type"],"historical_data_gap")
        self.assertIn("未開啟",a["markdown"])
        self.assertNotIn("risk",out["result"])

    def test_cloud_formula_feedback(self):
        self.values["formula_2"]=self.values["formula_1"]
        self.values["formula_1"]=dict(status="formula",expression="lag(close,-1)")
        out=self.task()
        self.assertEqual(self.calls[:2],["formula_1","formula_2"])
        self.assertEqual(len(out["result"]["a3"]["lab"]["generation"]["attempts"]),2)

    def test_pdf_excerpts_and_consent(self):
        docs=task_documents.prepare([pdf("paper.pdf","Symbol: SPY\nscore = P_t / P_{t-5} - 1\nBuy when score > 0\nExit when score < 0\nPrivateAppendixHidden")])
        task_documents.save(self.store,self.cid,docs)
        opts=dict(self.options,strategy_pdf=docs[0][1])
        with self.assertRaises(ValueError):
            self.c.submit(self.cid,"請根據這份 PDF 生成策略並回測",options=opts,research_api_key=TEST_KEY)
        self.load.return_value=({"SPY":quotes()["SPY"]},metadata())
        out=self.task("自主研究，最多 2 輪",opts=opts)
        self.assertEqual(out["result"]["a3"]["type"],"lab_report")
        self.assertIn("printed_rules",self.send.call_args_list[0].args[1]["input"])
        self.assertNotIn("PrivateAppendixHidden",str(self.send.call_args_list))

    def test_insufficient_funds(self):
        out=self.task(opts=dict(self.options,max_usd=0.00001))
        self.assertEqual(out["result"]["a1"]["type"],"historical_data_gap")
        self.send.assert_not_called()
