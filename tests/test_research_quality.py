import runtime
runtime.configure(preserve_test_env=True)
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import json
import sqlite3
import unittest
from unittest.mock import patch

from early_winter.workbench import chat
from winter_agents import evidence_quality as quality, research_exam as exam
from winter_agents import research_exam_cloud as cloud, research_exam_reports as report
from winter_agents import research_budget as budget, news_signal_channels as sources

class Quality(unittest.TestCase):
    def setUp(self):
        self.path=Path(self.enterContext(TemporaryDirectory()))/"audit.sqlite3"
        self.at=datetime(2026,1,8,1,tzinfo=timezone.utc)

    def add(self, status, selected, usable, *, offset=0, gap=0, limited=0):
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("CREATE TABLE IF NOT EXISTS collection_runs(id INTEGER PRIMARY KEY,source_id,run_at,status,selected,usable_text,gap,limited)")
            db.execute("INSERT INTO collection_runs VALUES(NULL,'hkex',?,?,?,?,?,?)",
                       ((self.at+timedelta(hours=offset)).isoformat(),status,selected,usable,gap,limited))

    def read(self):
        return quality.snapshot(self.path,cutoff=self.at,sources=['hkex'])['sources'][0]

    def test_no_receipts_never_opens_a_writer(self):
        self.assertEqual(quality.snapshot(self.path)['status'],'no_receipts')
        self.assertFalse(self.path.exists())

    def test_future_receipts_never_repair_a_historical_failure(self):
        self.add('error',0,0)
        self.add('ok',1,1,offset=2)
        self.assertEqual(self.read()['state'],'failed')
        self.assertIsNone(self.read()['last_text'])

    def test_empty_response_cannot_refresh_text(self):
        self.add('ok',1,1,offset=-72)
        self.add('empty',0,0)
        row=self.read()
        self.assertEqual(row['state'],'empty')
        self.assertEqual(row['unobserved_days'],['2026-01-06','2026-01-07'])
        self.assertEqual(row['last_text'],(self.at-timedelta(days=3)).isoformat())

    def test_metadata_and_partial_are_not_full_coverage(self):
        for status,rows,usable,limit,expected in [('ok',1,0,0,'notice_only'),('ok',3,2,0,'mixed'),
                                                ('ok',3,3,2,'partial'),('partial',1,1,0,'partial')]:
            self.add(status,rows,usable,limited=limit)
            self.assertEqual(self.read()['state'],expected)

    def test_window_boundary_is_hong_kong_eight(self):
        self.add('ok',2,2,offset=-2)
        self.assertEqual(self.read()['state'],'overdue')

    def test_missing_and_failed_are_distinct_and_addressable_as_of(self):
        self.add("ok",2,2,offset=-72)
        self.add("error",0,0,offset=-24)
        self.add("ok",2,2,offset=24)
        audit = quality.snapshot(self.path,cutoff=self.at,days=3)
        self.assertEqual((audit["checked_windows"],audit["finished_windows"]),(1,2))
        self.assertEqual(audit["sources"][0]["unobserved_days"],["2026-01-06"])
        self.assertEqual(audit["receipt_rate_pct"],50)
        self.add('ok',2,2,offset=-1)
        self.assertEqual(self.read()['state'],'text')

    def test_notice_and_ocr_alerts(self):
        note=quality.annotation(dict(status="checked",sources=[]),[dict(excerpt_kind='filing_notice'),
             dict(excerpt_kind='issuer_ocr_excerpt')],lambda z,e:z)
        self.assertIn('OCR',note)
        self.assertIn('不能推斷',note)

    def test_bounded_catchup_respects_explicit_user_cap(self):
        sid=type("Source",(),dict(id="example"))
        last="2026-01-01T01:00:00+00:00"
        self.assertEqual(sources._catch_up_limit(sid,last,self.at,6,{}),42)
        self.assertEqual(sources._catch_up_limit(sid,last,self.at,15,{}),60)
        self.assertEqual(sources._catch_up_limit(sid,last,self.at,6,{"limit_per_source":3}),3)
        self.assertEqual(sources._catch_up_limit(sid,None,self.at,6,{}),6)
        self.assertEqual(sources._catch_up_limit(sid,"invalid",self.at,6,{}),6)


class Exam(unittest.TestCase):
    def setUp(self):
        self.cases,self.docs=exam.load_pack()
        self.dir=Path(self.enterContext(TemporaryDirectory()))
        self.db=self.dir/'ledger.sqlite3'
        self.enterContext(patch.dict("os.environ",WINTER_BUDGET_DB=str(self.db)))

    def test_blind_inputs_and_both_reviews(self):
        self.assertEqual(len(self.cases),100)
        for case in self.cases:
            plain=exam.public_input(case,self.docs)
            self.assertEqual(set(plain),{"question","as_of","unit","evidence"})
            self.assertTrue(all(exam.utc(d["available_at"])<=exam.utc(case["as_of"]) for d in plain["evidence"]))
        draft=dict(refs=["1"],value="2+2")
        first=cloud.prepare(self.cases[0],self.docs,"team",draft)["q1"]
        second=cloud.prepare(self.cases[0],self.docs,"team_no_memory",draft)["q1"]
        self.assertTrue(first.pop("method_notes"))
        self.assertEqual(first,second)
        self.assertEqual(first['checks']['arithmetic'],'4')

    def test_formulae_do_not_execute_code(self):
        self.assertEqual(str(exam.arithmetic('300 ÷ (6×2)')),'25')
        for expression in ("(3).__class__","exec('no')","1/0","2**40","1e10","NaN","True","1"*129):
            with self.assertRaises((ValueError,ArithmeticError)):
                exam.arithmetic(expression)

    def test_refusal_and_invalid_or_duplicate_citation(self):
        abstain=next(c for c in self.cases if c["answer"] is None)
        self.assertTrue(exam.grade(abstain,dict(value="NA",refs=[]))["strict"])
        for pred in (None,dict(value="",refs=[]),dict(value="NA",refs=["1"]),
                     dict(value="NA",refs=["99"]),dict(value="NA",refs=["1","1"])):
            self.assertFalse(exam.grade(abstain,pred)["strict"])

    def test_out_of_scope_or_after_cutoff_invalidates_pack(self):
        for invalid in (dict(as_of="1990-01-01T00:00:00Z"),dict(gold=['missing'])):
            (self.dir/'cases.json').write_text(json.dumps([dict(self.cases[0],**invalid)]))
            (self.dir/'sources.json').write_text(json.dumps(list(self.docs.values())))
            with self.assertRaises(ValueError):exam.load_pack(self.dir,partial=True)

    @staticmethod
    def transport(url,payload,headers):
        return dict(status='completed',model=cloud.MODEL,usage=dict(input_tokens=500,output_tokens=60),
                    output=[dict(type='message',role='assistant',content=[dict(type='output_text',
                    text='{"q1":{"refs":[],"value":"NA"}}')])])

    def run_mock(self,count=1):
        return cloud.run_cloud(self.dir,'offline-verification',Event(),lambda state:None,limit=count)

    def test_resume_charged_once_and_audit_no_credentials(self):
        with patch.object(chat,"_send_json",side_effect=self.transport) as send:
            self.assertEqual(self.run_mock(4)["done"],12)
            self.assertEqual(self.run_mock(4)["done"],12)
            self.assertEqual(send.call_count,12)
        m=report.collect(self.dir)
        self.assertEqual(m['metrics']['sol']['unanswered'],96)
        self.assertEqual(m['paired']['team vs sol']['matched'],4)
        self.assertTrue(all("offline-verification" not in f.read_text(encoding="utf8") for f in self.dir.rglob('*.json')))
        self.assertAlmostEqual(budget.daily_budget_summary()['settled_usd'],.0372)

    def test_no_budget_no_request(self):
        budget.set_task_limit(0)
        with patch.object(chat,"_send_json") as send:
            self.assertEqual(self.run_mock()["issue"],"budget")
            send.assert_not_called()

    def test_score_panel_without_key_is_read_only(self):
        from streamlit.testing.v1 import AppTest
        from winter_agents import research_exam_ui as ui
        from early_winter.workbench import settings
        with patch.object(ui, "directory", return_value=self.dir), patch.object(
                settings,"connection_values",return_value=("openai",cloud.MODEL,"",False,None)), patch.object(
                chat,"_send_json") as send:
            app=AppTest.from_string("from winter_agents.research_exam_ui import show_exam\nshow_exam()").run()
            self.assertFalse(app.exception)
            self.assertTrue(app.button(key="winter_exam_go").disabled)
            app.button(key="winter_exam_scores").click().run()
            self.assertFalse(app.exception)
            self.assertEqual(len(app.dataframe[0].value),4)
            send.assert_not_called()

    def test_isolated_cases_and_blind_review(self):
        from scripts.run_research_exam import review_report, extra_cases
        cases, docs = exam.load_pack()
        with self.assertRaisesRegex(ValueError, "fresh context"):
            exam.store_result(self.dir, "sol", cases[:2], {"q1":{}, "q2":{}}, {}, {})
        # Archived, manually graded answers remain readable without a local engine.
        self.assertFalse(hasattr(exam, "local_run"))
        for case in cases[:2]:
            exam.store_result(self.dir,"qwen",[case],{"q1":exam.public_input(case,docs)},
                              {"q1":{"value":"NA","refs":[]}},{"model":"fake","usd":0,"seconds":1})
        out = report.collect(self.dir)
        dest = self.dir/"review.csv"
        review_report(out,template=dest)
        text = dest.read_text(encoding="utf-8-sig")
        self.assertNotIn("qwen",text.lower())
        review_report(out,decisions=dest)
        self.assertIsNone(out["metrics"]["qwen"]["manual_corrections"])
        dest.write_text(text.replace(",\n",",edit\n"),encoding="utf-8-sig")
        review_report(out,decisions=dest)
        self.assertEqual(out["metrics"]["qwen"]["manual_corrections"],2)
        groups,_ = extra_cases()
        self.assertEqual(len(groups["retrieval_5"]),85)
        self.assertEqual(len(groups["etf"]),5)

    def test_uncertain_does_not_retry(self):
        with patch.object(chat,"_send_json",side_effect=chat.ChatError("timeout")) as send:
            self.assertEqual(self.run_mock(3)["issue"],"transport")
            self.assertEqual(send.call_count,1)
        self.assertGreater(budget.daily_budget_summary()["conservative_estimated_usd"],0)
        self.assertFalse(list(self.dir.rglob("*.json")))

    def test_unsupported_model_not_scored(self):
        with patch.object(chat,"_send_json",return_value=dict(self.transport(None,None,None),model="other")):
            self.assertEqual(self.run_mock()['issue'],'unverified_reply')
        self.assertEqual(report.collect(self.dir)['metrics']['sol']['completed'],0)
