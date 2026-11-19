from contextlib import closing
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

from winter_agents import native_research as native


class NativeInvestmentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.runs = root / "investments"
        db = root / "knowledge.db"
        db.touch()
        self.enterContext(patch.multiple(native, RUNS=self.runs, KNOWLEDGE=db))
        engine = Path(native.__file__).resolve().parents[1] / "engine"
        self.enterContext(patch.object(sys, "path", [str(engine / "src"), str(engine),
                                                   str(engine / "vendor/ndxbots/src"), *sys.path]))
        self.task = {"job_id": "job-abc", "conversation_id": "chat-1", "question": "你最近有什麼投資方向",
                     "research_api_key": "local-fixture-only", "as_of": datetime.now(native._HK).date().isoformat(),
                     "options": {"research_mode": native.MODE, "allow_paid": True, "max_usd": 3.0}}
        self.enterContext(patch("early_winter.yahoo_mcp.get_yahoo_mcp_status", return_value={"available": True}))

    def run_task(self):
        return native.run_native_research(self.task, lambda message: None)

    def test_original_loop_tracks_incomplete_and_never_resubmits(self):
        def transport(url, payload, headers):
            self.assertEqual(url, "https://api.openai.com/v1/responses")
            self.assertEqual(payload["model"], native.MODEL)
            self.assertIn("query_yahoo", [d["name"] for d in payload["tools"]])
            return {"id": "resp_test", "status": "completed", "output": [
                {"type": "function_call", "call_id": "call_no_data", "name": "finish_incomplete",
                 "arguments": json.dumps({"reason": "缺少足以比較公司的資料。"}, ensure_ascii=False)}],
                "usage": {"input_tokens": 30, "output_tokens": 10}}

        with patch("early_winter.investment_agent_model.post_responses_stream", side_effect=transport) as service:
            first = self.run_task()
            second = self.run_task()
        self.assertEqual(first, second)
        self.assertEqual(service.call_count, 1)
        self.assertEqual(first["status"], "incomplete")
        self.assertEqual(first["costs"]["requests"], 1)
        self.assertGreater(first["costs"]["estimated_upper_usd"], 0)
        public = native.project_native_artifact(first)
        self.assertIn("缺少足以比較公司的資料", public["markdown"])
        self.assertFalse(public["evidence"])
        self.task["question"] = "A different question"
        with self.assertRaisesRegex(ValueError, "不可更換"):
            self.run_task()

    def test_replaying_completed_result_shows_sources_and_revocation(self):
        answer = {"summary": "製造業需求尚待確認。", "scope": "晶圓代工", "horizon": "六個月",
                  "no_opportunity_reason": "", "recommendations": [
                    {"rank": 1, "direction": "製造業", "instrument": "某公司", "action": "wait",
                     "reason": "有訂單增長。", "comparison": "同業仍在去庫存。", "counterargument": "庫存回升。",
                     "invalidation": "訂單轉跌。", "entry_condition": "下一期毛利率改善。",
                     "review_at": "2099-01-01T09:00:00+08:00", "key_evidence": ["E1"]}]}
        answer["recommendations"][0]["instrument"] = "AAA"
        conclusion = dict(answer, evidence_ids=["E1"], applied_skills=[],
                          memory_application={"memory_ids": ["K575"], "finding": "需驗證訂單變化。"})
        steps = iter([
            ("query_yahoo", {"tool": "get_company_info", "arguments_json": '{"symbol":"AAA"}'}),
            ("prepare_conclusion", {"memory_query": "訂單和利潤", "skill_ids": []}),
            ("submit_conclusion", conclusion),
        ])
        def transport(url, payload, headers):
            method, args = next(steps)
            self.assertIn(method, [d["name"] for d in payload["tools"]])
            return {"id": "resp_" + method, "status": "completed", "output": [
                {"type": "function_call", "call_id": "call_" + method, "name": method,
                 "arguments": json.dumps(args)}], "usage": {"input_tokens": 100, "output_tokens": 20}}

        quote = {"status": "ok", "captured_at": datetime.now(native._HK).isoformat(),
                 "data": {"symbol": "AAA", "longBusinessSummary": "Manufacturing company.", "forwardPE": 18}}
        memory = {"status": "ok", "receipts": [], "memories": [
            {"id": "K575", "role": "methods", "title": "需求", "text": "INTERNAL_METHOD_TRACE", "revision": 1}]}
        with patch("early_winter.investment_agent_model.post_responses_stream", side_effect=transport) as http, \
             patch("early_winter.yahoo_mcp.YahooFinanceMCP.call", return_value=quote) as lookup, \
             patch("early_winter.investment_agent.search_investment_memory", return_value=memory) as retrieve:
            ref = self.run_task()
            self.assertEqual(self.run_task(), ref)
            self.assertEqual(http.call_count, 3, json.loads(
                (self.runs / ref["native_run_id"] / "progress.json").read_text(encoding="utf-8")
                ).get("submission_attempts"))
            lookup.assert_called_once()
            self.assertTrue(retrieve.called)
            self.assertEqual(ref["status"], "completed", native.project_native_artifact(ref)["summary"])
        self.assertNotIn("庫存", str(ref))
        public = native.project_native_artifact(ref)
        for expected in ("訂單", "同業", "庫存", "毛利率", "2099-01-01", "E1"):
            self.assertIn(expected, public["markdown"])
        self.assertEqual(public["evidence_ids"], ["E1"])
        self.assertNotIn("INTERNAL_METHOD_TRACE", str(public))
        with patch("early_winter.investment_agent._receipts_valid", return_value=False):
            self.assertNotIn("訂單", str(native.project_native_artifact(ref)))

    def test_interrupted_or_unapproved_job_never_starts_automatic_paid_retry(self):
        with patch("early_winter.investment_agent.run_investment_research", side_effect=RuntimeError()) as loop:
            self.task["options"]["allow_paid"] = False
            with self.assertRaises(ValueError):
                self.run_task()
            loop.assert_not_called()
            self.task["options"]["allow_paid"] = True
            ref = self.run_task()
            self.assertEqual(ref["status"], "incomplete")
            self.assertEqual(self.run_task(), ref)
            self.assertIn("中斷", native.project_native_artifact(ref)["markdown"])
            loop.assert_called_once()

    def test_followup_uses_same_conversation_and_inherits_revocation(self):
        from early_winter.investment_agent import search_investment_memory
        from memory_training.knowledge_store import KnowledgeStore

        store = KnowledgeStore(native.KNOWLEDGE)
        source = store.import_source("earnings.txt", b"Review earnings demand.", "Earnings demand")
        store.add_memory(source["id"], "Verify earnings demand.", "Earnings demand method")
        previous_receipts = search_investment_memory(
            "earnings demand", knowledge_db=native.KNOWLEDGE,
            as_of=datetime.now(native._HK).isoformat())["receipts"]
        self.assertTrue(previous_receipts)
        previous_id = "first-research"
        prior_dir = self.runs / ("winter-" + sha256(previous_id.encode()).hexdigest())
        prior_dir.mkdir(parents=True)
        result = {"status": "completed", "as_of": self.task["as_of"],
                  "answer": {"summary": "上次排名第一是 AAA", "recommendations": [
                      {"rank": 1, "instrument": "AAA", "reason": "需求回升"}]},
                  "sources": [{"id": "E1", "title": "AAA earnings", "raw": "PRIVATE_RAW"}],
                  "events": [{"internal": "PRIVATE_TRACE"}], "knowledge_receipts": previous_receipts}
        body = json.dumps(result).encode("utf-8")
        (prior_dir / "result.json").write_bytes(body)
        ref = {"native_run_id": prior_dir.name, "revision_id": sha256(body).hexdigest(), "source_mode": native.MODE}
        root = Path(self.tmp.name)
        previous_question = self.task["question"]
        followup = "剛才第一個方向有甚麼風險？"
        self.task.update(question=followup, data_root=root, prior_research_job_id=previous_id,
                         prior_research_question=previous_question)
        with closing(sqlite3.connect(root / "winter_a5.sqlite3")) as db, db:
            db.execute("CREATE TABLE jobs (id, conversation_id, status, result, question)")
            db.executemany("INSERT INTO jobs VALUES (?,?,?,?,?)", [
                (previous_id, "chat-1", "completed", json.dumps({"a1": ref}), previous_question),
                (self.task["job_id"], "chat-1", "running", "{}", followup),
                ("other", "chat-2", "running", "{}", followup),
                ("after-revoke", "chat-1", "running", "{}", followup)])
        self.assertIsNone(native._prior_research(dict(self.task, job_id="other", conversation_id="chat-2")))

        states = []
        def transport(url, payload, headers):
            state = json.loads(next(item["content"] for item in payload["input"] if item["role"] == "user"))
            states.append(state)
            return {"id": "fixture", "status": "completed", "output": [
                {"type": "function_call", "call_id": "fixture-call", "name": "finish_incomplete",
                 "arguments": json.dumps({"reason": "上次排名第一是 AAA，此輪未取得新資料。"})}],
                "usage": {"input_tokens": 100, "output_tokens": 10}}
        with patch("early_winter.investment_agent_model.post_responses_stream", side_effect=transport):
            dependent = self.run_task()
            state = states[0]
            self.assertEqual(state["question"], followup)
            context = state["prior_conversation_research"]
            self.assertEqual(context["summary"], result["answer"]["summary"])
            self.assertEqual(context["sources"], [{"id": "E1", "title": "AAA earnings"}])
            self.assertNotIn("PRIVATE_", str(state))
            self.assertIn("AAA", native.project_native_artifact(dependent)["markdown"])
            store.delete_source(source["id"])
            self.assertNotIn("AAA", native.project_native_artifact(dependent)["markdown"])
            self.task["job_id"] = "after-revoke"
            self.run_task()
            self.assertEqual(states[1]["prior_conversation_research"], {"question": previous_question})
