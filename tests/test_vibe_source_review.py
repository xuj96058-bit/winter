from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from winter_agents import a1, vibe_daily_store as briefs, vibe_news, vibe_source_review as review
from winter_agents.coordinator import Coordinator


class SourceReviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.enterContext(patch.object(a1,"PRIVATE",self.root))
        stamp = "2026-05-07T13:00:00+00:00"
        rows = []
        for i,(title,phrase,host) in enumerate([
                ("AAPL revenue grew","Apple revenue grew in its fourth quarter.","apple.com"),
                ("AAPL revenue fell","Apple revenue fell one year earlier.","example.org"),
                ("Reuters reports on AAPL","Reuters reports on AAPL.","example.org"),
                ("Reuters reports on markets","Reuters reports on markets.","example.net"),
                ("Private SOURCE","private content","example.net")]):
            r = vibe_news._record("public_feed","feed"+str(i),title,phrase,"https://"+host+"/item"+str(i),host,
                                   stamp,stamp,stamp,stamp,(str(i+1)*64))
            if i==4: r["visibility"]="private"
            rows.append(r)
        self.brief = briefs.save(dict(day="2026-05-07",as_of=stamp,mode="retrospective",cutoff_kind="now",
                                      evidence=rows,candidates=[],model={"status":"not_requested"}))
        self.ids=[r["id"] for r in rows]
        self.key=review.save(self.brief["id"],self.ids[:2])["id"]

    def test_selection_public_provenance_and_comparison(self):
        p=review.load(self.key)
        self.assertEqual(p["pairs"][0]["possible_disagreements"],["revenue"])
        self.assertEqual(p["pairs"][0]["independence"],"unverified")
        self.assertEqual(p["pairs"][0]["shared_symbols"],["AAPL"])
        self.assertEqual(review.compare(self.brief["id"],self.ids[2:4])["pairs"][0]["independence"],"shared_attribution")
        for ids in ([self.ids[0]],self.ids[:1]*2,self.ids[3:5],["N-"+"0"*24,self.ids[0]]):
            with self.assertRaises(ValueError):
                review.save(self.brief["id"],ids)
        self.assertEqual(review.save(self.brief["id"],self.ids[1::-1])["id"],self.key)
        self.assertEqual(review.history(self.brief["id"]),[self.key])
        text=review.question(review.save(self.brief["id"],self.ids[:4]))
        self.assertLessEqual(len(text),2000)
        for k in self.ids[:4]: self.assertIn(k,text)
        self.assertNotIn("private content",text)
        with closing(sqlite3.connect(self.root/"vibe_source_reviews.sqlite3")) as c:
            c.execute("UPDATE packets SET body=replace(body,'Apple','Forged') WHERE id=?",(self.key,))
            c.commit()
        with self.assertRaises(ValueError): review.load(self.key)

    def test_queued_replay_and_revoked_manager_result(self):
        c=Coordinator(self.root/"manager",start_worker=False)
        self.addCleanup(c.close)
        create=Mock(side_effect=lambda title:c.create_conversation(title)["id"])
        a=review.reserve(self.key,0.7,"en",create)
        self.assertEqual(review.reserve(self.key,2,"zh-Hant",create,research_model="gpt-6.2-sol"),a)
        create.assert_called_once()
        job=c.submit(**a)
        self.assertEqual(review.recover(self.key,c.list_jobs),job["id"])
        retry=c.submit(**a)
        self.assertEqual(retry["id"],job["id"])
        with self.assertRaises(ValueError): review.remember(self.key,dict(job,request_id="other"))
        self.assertEqual(review.projected(self.key,c.get_job)["status"],"queued")
        r=dict(source_mode="investment_research",status="completed",revision_id="a"*64,summary="visible answer")
        def fetch(_):
            return dict(job,status="completed",result={"a1":r})
        self.assertEqual(review.projected(self.key,fetch)["summary"],"visible answer")
        r.update(status="incomplete",summary="sensitive omitted material")
        self.assertEqual(review.projected(self.key,fetch)["summary"],"")
        with closing(sqlite3.connect(self.root/"vibe_source_reviews.sqlite3")) as db:
            dump="\n".join(db.iterdump())
        self.assertNotIn("visible answer",dump)
        self.assertNotIn("sensitive omitted",dump)
        self.assertEqual(len(c.list_jobs()),1)

    def test_app_explicit_handoff(self):
        from streamlit.testing.v1 import AppTest
        from winter_agents import chat_ui
        runner=Mock(return_value=dict(type="report", summary="offline result"))
        c=Coordinator(self.root/"manager",a1_runner=runner,start_worker=False)
        self.addCleanup(c.close)
        posts=[]
        def transport(path,payload=None,**unused):
            if payload is not None:
                posts.append(path)
                if path.endswith("/conversations"): return c.create_conversation(payload["title"])
                if path.endswith("/jobs"): return c.submit(**payload,research_api_key=unused.get("research_key"))
            if path=="/api/v1/conversations": return c.list_conversations()
            if path.endswith("/messages"): return c.list_messages(path.split("/")[-2])
            if path.endswith("/jobs"): return c.list_jobs(path.split("/")[-2])
            if path.endswith("/events"): return []
            if "/jobs/" in path: return c.get_job(path.split("/")[-1])
            self.fail(path)
        script=("import streamlit as st\nfrom winter_agents.vibe_source_review_ui import show_review\n"
                "from winter_agents.chat_ui import show_commander\n"
                "if st.session_state.get('workspace')=='Agent 對話': show_commander(openai_key='inert-local-test',research_model='gpt-6.2-sol')\n"
                "else: show_review()")
        with patch.object(chat_ui,"_api",side_effect=transport), patch.object(a1,"list_editions",return_value=[]):
            app=AppTest.from_string(script,default_timeout=40).run()
            self.assertEqual(len(app.exception),0)
            app.button(key="xr_stage_"+self.key).click().run()
            self.assertEqual(len(app.exception),0)
            self.assertEqual(posts,[])
            app.run()
            self.assertEqual(posts,[])
            app.number_input(key="winter_native_cap").set_value(0.8).run()
            app.button(key="xr_confirm_"+self.key).click().run()
            self.assertEqual(len(app.exception),0)
            self.assertEqual(posts,["/api/v1/conversations","/api/v1/jobs"])
            app.run()
            job=c.list_jobs()[0]
            self.assertEqual(job["options"]["max_usd"],0.8)
            self.assertIs(job["options"]["allow_paid"], True)
            self.assertEqual(job["options"]["research_model"],"gpt-6.2-sol")
            self.assertEqual(review.assignment(self.key)["options"]["research_model"],"gpt-6.2-sol")
            self.assertEqual(review.receipt(self.key),job["id"])
            c.run_once()
            runner.assert_called_once()
            self.assertEqual(runner.call_args.args[0]["research_api_key"],"inert-local-test")
            self.assertEqual(posts,["/api/v1/conversations","/api/v1/jobs"])

