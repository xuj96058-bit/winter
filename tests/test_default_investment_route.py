import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from winter_agents.coordinator import Coordinator, _SCHEMA


class DefaultInvestmentRouteTests(unittest.TestCase):
    question = "你最近有什麽投資方向"

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.calls = []

    def open(self):
        def research(task, _progress):
            self.calls.append(task)
            return {"type": "report", "title": "投資方向", "summary": "測試結果"}

        c = Coordinator(self.folder, a1_runner=research, start_worker=False)
        self.addCleanup(c.close)
        return c

    def test_ordinary_consultation_sets_durable_mode_and_returns_to_same_chat(self):
        c = self.open()
        cid = c.create_conversation()["id"]
        approved = {"allow_paid": True}
        job = c.submit(cid, self.question, request_id="one", research_api_key="test-only", options=approved)
        self.assertEqual(job["route"], "a1")
        expected = {"research_mode": "investment_research", "allow_paid": True, "max_usd": 3.0}
        self.assertEqual(job["options"], expected)
        c.run_once()
        self.assertEqual(self.calls[0]["options"], expected)
        self.assertEqual(self.calls[0]["question"], self.question)
        self.assertEqual(self.calls[0]["research_api_key"], "test-only")
        req, res = c.get_trace(job["trace_id"])["messages"]
        self.assertEqual((req["recipient"], req["payload"]["research_mode"]), ("A1", "investment_research"))
        self.assertEqual((req["payload"]["conversation_id"], res["correlation_id"]), (cid, req["msg_id"]))
        self.assertEqual(c.list_messages(cid)[-1]["content"], "測試結果")
        self.assertEqual(c.submit(cid, self.question, request_id="one", options=approved)["id"], job["id"])
        with self.assertRaisesRegex(ValueError, "內容不同"):
            c.submit(cid, self.question, request_id="one", options={**approved, "max_usd": 4})
        with self.assertRaisesRegex(ValueError, "內容不同"):
            c.submit(cid, self.question, request_id="one")
        self.assertNotIn("test-only", json.dumps(c.get_trace(job["trace_id"])))

    def test_followup_reference_is_scoped_even_after_lookup(self):
        c = self.open()
        cid = c.create_conversation()["id"]
        first = c.submit(cid, self.question)
        c.run_once()
        c.submit(cid, "用了哪些來源？")
        c.run_once()
        query = "那如果利率下調呢？"
        second = c.submit(cid, query, options={"max_usd": 1.25})
        self.assertEqual(second["options"]["max_usd"], 1.25)
        c.run_once()
        self.assertEqual(self.calls[-1]["prior_research_job_id"], first["id"])
        self.assertEqual(self.calls[-1]["prior_research_question"], self.question)
        other = c.create_conversation()["id"]
        c.submit(other, "你覺得中芯國際如何？")
        c.run_once()
        self.assertNotIn("prior_research_job_id", self.calls[-1])
        self.assertEqual(self.calls[-1]["conversation_id"], other)

    def test_free_only_never_invokes_model_or_substitutes_summary(self):
        c = self.open()
        cid = c.create_conversation()["id"]
        job = c.submit(cid, self.question, options={"allow_paid": False, "research_mode": "investment_research"},
                       research_api_key="test-only")
        c.run_once()
        outcome = c.get_job(job["id"])
        self.assertEqual(outcome["options"]["research_mode"], "investment_research")
        self.assertEqual(outcome["status"], "failed")
        self.assertIn("模型費用", outcome["error"])
        self.assertFalse(self.calls)

    def test_default_offline_mode_with_key_and_cap_after_consented_turn(self):
        c = self.open()
        cid = c.create_conversation()["id"]
        c.submit(cid, self.question, options={"allow_paid": True, "max_usd": 0.25}, research_api_key="test-only")
        self.assertTrue(c.run_once())
        self.assertEqual(self.calls[0]["research_api_key"], "test-only")
        for options in (None, {"max_usd": 1.0}, {"allow_paid": False}):
            with self.subTest(options=options):
                job = c.submit(cid, self.question, options=options, research_api_key="test-only")
                self.assertEqual(job["route"], "a1")
                self.assertIs(job["options"]["allow_paid"], False)
                self.assertEqual(job["options"]["research_mode"], "archive")
                self.assertTrue(c.run_once())
                self.assertEqual(c.get_job(job["id"])["status"], "completed")
                self.assertEqual(self.calls[-1]["options"], job["options"])
                self.assertNotIn("research_api_key", self.calls[-1])
        self.assertEqual(len(self.calls), 4)

    def test_explicit_archive_and_nonresearch_routes(self):
        c = self.open()
        cid = c.create_conversation()["id"]
        for options in ({"report_id": "edition"}, {"week_end": "2026-11-13"}, {"research_mode": "archive"}):
            with self.subTest(options=options):
                self.assertEqual(c.submit(cid, self.question, options=options)["options"]["research_mode"], "archive")
        self.assertEqual(c.submit(cid, "請根據封存週報分析能源")["options"]["research_mode"], "archive")
        for question, route in (("回測 XLE", "a3"), ("可以聯絡新聞 Agent 嗎？", "chat"), ("你好", "chat")):
            job = c.submit(cid, question)
            self.assertEqual(job["route"], route)
            self.assertNotIn("research_mode", job["options"])

    def test_recurring_investment_and_index_consultations_route_to_a1(self):
        c = self.open()
        cases = (
            "納斯達克現在開始定投怎麼樣",
            "现在开始定投纳斯达克怎么样",
            "現在開始定期定額合適嗎？",
            "標普500跟納指相比哪個好？",
            "SPY和QQQ哪個好？",
            "Should I dollar-cost average into an index fund?",
            "Should I DCA into my fund?",
        )
        for question in cases:
            with self.subTest(question=question):
                for options, mode in (({}, "archive"), ({"allow_paid": True}, "investment_research")):
                    job = c.submit(c.create_conversation()["id"], question, options=options)
                    self.assertEqual(job["route"], "a1")
                    self.assertEqual(job["options"]["research_mode"], mode)
                    self.assertIs(job["options"]["allow_paid"], mode == "investment_research")

    def test_recurring_investment_does_not_override_a3_or_order_routing(self):
        c = self.open()
        for question, route in (
            ("回測每月定投QQQ", "a3"),
            ("幫我買入10股QQQ", "chat"),
            ("幫我下單定投QQQ", "chat"),
            ("我決定投票", "chat"),
            ("Can you spy on my cat?", "chat"),
        ):
            with self.subTest(question=question):
                job = c.submit(c.create_conversation()["id"], question)
                self.assertEqual(job["route"], route)
                self.assertNotIn("research_mode", job["options"])

    def test_preupgrade_queued_request_and_retry_keep_original_mode(self):
        old_schema = _SCHEMA.replace("requested_options TEXT, ", "")
        with closing(sqlite3.connect(self.folder / "winter_a5.sqlite3")) as db, db:
            db.executescript(old_schema)
            stamp = "2026-11-11T00:00:00+00:00"
            db.execute("INSERT INTO conversations VALUES ('c', 'title', ?, ?)", (stamp, stamp))
            db.execute("""INSERT INTO jobs
                (id,trace_id,conversation_id,request_id,question,requested_route,route,options,as_of,status,created_at)
                VALUES ('j','t','c','old',?,'auto','a1','{}','2026-11-11','queued',?)""", (self.question, stamp))
        c = self.open()
        self.assertEqual(c.submit("c", self.question, request_id="old")["options"], {})
        self.assertTrue(c.run_once())
        self.assertEqual(self.calls[0]["options"], {})
        self.assertNotIn("research_api_key", self.calls[0])
