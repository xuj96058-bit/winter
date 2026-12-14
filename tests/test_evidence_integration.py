import unittest, json, sqlite3, sys, tempfile, time
from datetime import datetime, UTC
from pathlib import Path
from unittest.mock import patch,Mock
from contextlib import closing

import runtime
from winter_agents import evidence_feed as feed, evidence_ops as ops,evidence_eval as ev
from winter_agents import evidence_data as data,evidence_quotes as quotes, evidence_ui as ui


class Lab(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory()
        self.root=Path(t.name)
        self.addCleanup(t.cleanup)
        self.client=Mock()
        self.client._token='dummyCredentialValue'
        self.item=dict(id=123,tickers=["NVDA"],title="Example",publishedAt=1680307200000,instruction="UNTRUSTED",summary="A")
        self.client.list_articles.return_value=[self.item]
        self.client.get_article.return_value=dict(id=123,body="Research only",instruction="UNTRUSTED")

    def test_feed_safe(self):
        r=feed.sync(self.root,client=self.client,ticker="NVDA",details=1)
        self.assertEqual(r["inserted"],1)
        row=data.history(self.root)[0]
        self.assertNotIn('UNTRUSTED',str(row))
        self.assertEqual(row["level"],"excerpt")
        self.assertEqual(row["security_id"],"US.NVDA")
        self.assertEqual(feed.sync(self.root,client=self.client,ticker="NVDA",details=1)["duplicates"],1)

    def test_reject_leaks(self):
        for key in ("title","summary","id"):
            self.client.list_articles.return_value=[dict(self.item,**{key:self.client._token})]
            self.assertEqual(feed.search(ticker="NVDA",client=self.client)["skipped"],1)
        with self.assertRaises(ValueError):feed.search(keyword="https://example.org/a",client=self.client)
        with self.assertRaises(ValueError):feed.search(keyword="bearer test",client=self.client)

    def test_reject_future_or_mismatch(self):
        for values in (dict(publishedAt=4102444800000),dict(tickers=["INTC"]),dict(publishedAt="2025-01-01")):
            self.client.list_articles.return_value=[dict(self.item,**values)]
            self.assertEqual(feed.search(ticker="NVDA",client=self.client)["skipped"],1)
        self.client.list_articles.return_value=[dict(self.item,summary="")]
        feed.sync(self.root,client=self.client,ticker="NVDA")
        self.assertEqual(data.history(self.root)[0]["level"],"title")

    def test_no_automatic_side_effects(self):
        ops.tick(self.root)
        self.assertFalse(ops.home(self.root).exists())
        with self.assertRaises(ValueError):ops.settings(self.root,["execute"])
        ops.settings(self.root,["health"])
        ops.tick(self.root)
        self.assertEqual(ops.snapshot(self.root)["events"][0]["state"],"ok")

    def test_recovery_cas(self):
        ops.settings(self.root,["inbox"])
        owner=ops.claim(self.root,"inbox",10)
        self.assertIsNone(ops.claim(self.root,"inbox",20))
        new=ops.claim(self.root,"inbox",915)
        self.assertNotEqual(new,owner)
        self.assertFalse(ops.finish(self.root,"inbox",owner,920,{}))
        self.assertTrue(ops.finish(self.root,"inbox",new,920,{}))
        self.assertIsNone(ops.claim(self.root,"inbox",921))
        self.assertEqual(ops.snapshot(self.root)["events"][1]["state"],"recovered")

    def test_partial_and_pause(self):
        ops.settings(self.root,["quotes","investat"])
        owner=ops.claim(self.root,"quotes",1)
        ops.finish(self.root,"quotes",owner,2,{"failed":1})
        self.assertEqual(ops.snapshot(self.root)["events"][0]["state"],"partial")
        owner=ops.claim(self.root,"investat",3)
        ops.finish(self.root,"investat",owner,4,{},error="authentication")
        self.assertIsNone(ops.claim(self.root,"investat",50000))
        self.assertEqual(ops.snapshot(self.root)["events"][0]["state"],"paused")

    def test_backup_recovery(self):
        feed.sync(self.root,client=self.client,ticker="NVDA")
        receipt=ops.backup(self.root)
        target=self.root/"restore"
        archive=ops.home(self.root)/"backups"/receipt["file"]
        self.assertEqual(ops.restore_check(archive,target),1)
        with closing(sqlite3.connect(target/"data.sqlite3")) as db:
            self.assertEqual(db.execute("select count(*) from evidence").fetchone()[0],1)
        with self.assertRaises(FileExistsError):ops.restore_check(archive,target)

    def test_time_and_split(self):
        v,t=ev.read(ui.LAB,"validation")[0],ev.read(ui.LAB,"holdout")[0]
        self.assertFalse((ui.LAB/"holdout.answers.json").exists())
        self.assertEqual((len(v["inputs"]),len(t["inputs"])),(150,100))
        def symbols(p):
            self.assertNotIn("gold",str(ev.blind_packet(p)))
            for c in p["inputs"].values():
                self.assertTrue(all(ev.exam.utc(r["available_at"])<=ev.exam.utc(c["as_of"]) for r in c["evidence"]))
            return {c["question"].split()[0] for c in p["inputs"].values()}
        self.assertFalse(symbols(v)&symbols(t))

    def test_false_submission(self):
        with self.assertRaises(ValueError):ev.submit(self.root,ui.LAB,"holdout",{})
        with self.assertRaises(ValueError):ev.submit(self.root,ui.LAB,"validation",{"gpt":{"packet":"bad","answers":{}}})
        self.assertFalse(ev.history(self.root))

    def test_human_rubric(self):
        out=ev.human_score(dict.fromkeys(ev.RUBRIC,5),True)
        self.assertEqual(out["score"],100)
        self.assertFalse(out["eligible"])
        reports,ids=ev.blind({"qwen":"A","gpt":"B"})
        self.assertEqual(set(reports),set(ids))
        self.assertNotIn("qwen",reports)

    def test_synthetic_seal(self):
        # Only a tiny fake holdout is scored here. Never evaluate the real reserved file in CI.
        p=dict(inputs={"x":{}},tag="holdout")
        k=dict(cases=[dict(id="x",scope=["z"],category="risk",gold=["z"],answer=42,tolerance=.01)])
        folder=self.root/"test"
        ev.freeze(folder,[(p,k)],self.root/"other")
        raw=(self.root/"other"/"holdout.answers.json").read_bytes()
        runs={"qwen":{"packet":ev.digest(p),"answers":{"x":{"value":"42","refs":["1"]}}}}
        self.assertEqual(ev.submit(self.root,folder,"holdout",runs,raw)[0]["strict"],1)
        with self.assertRaises(ValueError):ev.submit(self.root,folder,"holdout",runs,raw)

    def test_chart_rejects_missing(self):
        with self.assertRaises(ValueError):quotes.parse_chart({"chart":{"result":[]}},"QQQ",["2025-01-02"])
        with self.assertRaises(ValueError):quotes.download("AAPL",["2025-01-02"])

    def test_monthly_same_snapshot_disallowed(self):
        with self.assertRaises(ValueError):ev.read(ui.LAB,"../unsafe")

    def test_ten_case_bounded(self):
        from winter_agents import evidence_compare as cmp
        db=self.root/"budget.sqlite3"
        calls=[]
        def fake(key,job,arm,prompt):
            self.assertNotIn("gold",str(prompt))
            self.assertNotIn("answer",str(prompt))
            calls.append(prompt)
            return {"q1":{"value":"NA","refs":[]}},{"job_id":job,"usd":.008}
        with patch.object(cmp.budget,"_file",return_value=db),patch.object(cmp.cloud,"call",fake):
            cmp.run(self.root,"sk-"+"dummy-local-key",lambda i:None)
            self.assertEqual(len(calls),10)
            cmp.run(self.root,"sk-"+"dummy-local-key",lambda i:None)
            self.assertEqual(len(calls),10)
            with closing(sqlite3.connect(db)) as con:
                self.assertAlmostEqual(con.execute("SELECT SUM(charged_usd) FROM daily_budget_ledger").fetchone()[0],.08)

    def test_ceiling_stops_before_transport(self):
        from winter_agents import evidence_compare as cmp
        db=self.root/"budget.sqlite3"
        fake=Mock(return_value=({"q1":{"value":"NA","refs":[]}},{"job_id":cmp.JOB,"usd":.07}))
        with patch.object(cmp.budget,"_file",return_value=db),patch.object(cmp.cloud,"call",fake):
            with self.assertRaises(cmp.paid_calls.PaidBudgetError):
                cmp.run(self.root,"sk-"+"dummy-local-key",lambda i:None)
            self.assertLessEqual(fake.call_count*.07,.50)
            self.assertLess(fake.call_count,10)

    def test_orphaned_log(self):
        ops.home(self.root).mkdir(parents=True)
        (ops.home(self.root)/"observations.jsonl").write_text('{"heads":{"broken":"x"}}\n')
        with self.assertRaises((ValueError,sqlite3.Error)):ops._run(self.root,"health")

    def test_streamlit_pages(self):
        from streamlit.testing.v1 import AppTest
        feed.sync(self.root,client=self.client,ticker="NVDA")
        text=("from pathlib import Path\nimport streamlit as st\nfrom winter_agents import evidence_ui\n"
              "evidence_ui.render(st,Path("+repr(str(self.root))+"))")
        at=AppTest.from_string(text,default_timeout=20).run()
        for page in ui.PAGES:
            at.selectbox(key="evidence-view").select(page).run()
            self.assertFalse(list(at.exception),page)
            self.assertFalse([e.value for e in at.error],page)
        at.selectbox(key="evidence-view").select("獨立驗證").run()
        at.segmented_control(key="evidence-eval-mode").set_value("研究盲審").run()
        self.assertFalse(list(at.exception))

if __name__=="__main__":unittest.main()
