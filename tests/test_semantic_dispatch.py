"""Offline integration tests for A5's semantic decisions and actual job handoffs."""
import json
import tempfile
import unittest
from unittest.mock import Mock

from winter_agents.coordinator import Coordinator
from winter_agents.intent import IntentUnavailable, ROUTER_RESERVE_USD


KEY = "synthetic-router-connection"


def decision(intent, *, reference="", followup=False, question=""):
    return {
        "intent": intent,
        "reason": "依本輪目的及本段對話派工。",
        "question": question,
        "reference_job_id": reference,
        "followup": followup,
        "cost_usd": 0.0001,
    }


class SemanticDispatchTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.classifier = Mock()
        self.a1 = Mock(side_effect=lambda task, _: {
            "type": "report", "source_report_id": task["job_id"], "title": task["question"],
            "summary": "已交回研判。", "evidence_ids": ["ev1"],
            "costs": {"cost_usd": 0.001 if task["options"].get("allow_paid") else 0.0},
            "internal_notes": "private-artifact-field-should-not-go-to-router",
        })
        self.a3 = Mock(return_value={"type": "backtest", "title": "模擬結果", "summary": "歷史驗證完成。"})
        self.c = Coordinator(folder.name, a1_runner=self.a1, a3_runner=self.a3,
                             intent_classifier=self.classifier, start_worker=False)
        self.addCleanup(self.c.close)
        self.cid = self.c.create_conversation()["id"]

    def send_authorized(self, question, *, cid=None, options=None, **kwargs):
        job = self.c.submit(cid or self.cid, question, research_api_key=KEY,
                            options={**(options or {}), "allow_paid": True}, **kwargs)
        self.assertTrue(self.c.run_once())
        result = self.c.get_job(job["id"])
        self.assertEqual(result["status"], "completed", result["error"])
        return result

    def test_key_and_positive_cap_do_not_authorize_a_semantic_call(self):
        question = "納斯達克現在開始定投怎麽樣"
        self.classifier.return_value = decision("research")
        for options in ({"max_usd": 0.5}, {"max_usd": 0.5, "allow_paid": False}):
            with self.subTest(options=options):
                job = self.c.submit(self.cid, question, research_api_key=KEY, options=options)
                self.assertNotIn(job["id"], self.c._research_keys)
                self.assertTrue(self.c.run_once())
                self.assertEqual(self.c.get_job(job["id"])["status"], "completed")
                self.classifier.assert_not_called()
                task = self.a1.call_args.args[0]
                self.assertIs(task["options"]["allow_paid"], False)
                self.assertEqual(task["options"]["research_mode"], "archive")
                self.assertNotIn("research_api_key", task)
        self.assertEqual(self.a1.call_count, 2)
        self.a3.assert_not_called()
        with self.c._db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM daily_budget_ledger").fetchone()[0], 0)
            self.assertNotIn(KEY, "\n".join(db.iterdump()))

    def test_paraphrased_consultation_reaches_a1_and_same_chat_only_once(self):
        ask = "每次出糧抽兩成一路儲全球大盤，十年後先用，宜家起步夾唔夾？"
        self.classifier.return_value = decision("research")
        job = self.send_authorized(ask, request_id="same-turn")
        self.assertEqual(job["route"], "a1")
        task, _ = self.a1.call_args.args
        self.assertEqual(task["question"], ask)
        self.assertEqual(task["options"]["research_mode"], "investment_research")
        self.assertIs(task["options"]["allow_paid"], True)
        self.assertEqual(task["research_api_key"], KEY)
        self.assertEqual(task["conversation_id"], self.cid)
        self.assertEqual(self.c.list_messages(self.cid)[-1]["agent"], "A1")
        same = self.c.submit(self.cid, ask, request_id="same-turn", research_api_key=KEY,
                             options={"allow_paid": True})
        self.assertEqual(same["id"], job["id"])
        self.assertFalse(self.c.run_once())
        self.classifier.assert_called_once()
        self.a1.assert_called_once()
        with self.c._db() as db:
            self.assertNotIn(KEY, "\n".join(db.iterdump()))

    def test_research_then_backtest_uses_the_new_report(self):
        self.classifier.return_value = decision("research_then_backtest")
        job = self.send_authorized("先睇清楚呢個做法長揸值唔值，再擺返落舊數字逐月試。")
        self.assertEqual(job["route"], "a1_a3")
        self.assertEqual(self.a3.call_args.args[0]["report"], job["result"]["a1"])
        assistants = [m["agent"] for m in self.c.list_messages(self.cid) if m["role"] == "assistant"]
        self.assertEqual(assistants, ["A1", "A3"])

    def test_standalone_backtest_needs_no_report_foreign_key(self):
        self.classifier.return_value = decision("backtest")
        job = self.send_authorized("用舊日線逐筆計扣費表現", options={"max_usd": 0.12})
        self.assertEqual((job["route"], job["report_job_id"]), ("a3", None))
        self.assertIsNone(self.a3.call_args.args[0]["report"])
        self.assertEqual(job["routing"]["source"], "model")

    def test_semantic_reference_pins_older_report_without_leaking_other_conversations(self):
        other = self.c.create_conversation()["id"]
        foreign = self.send_authorized("另一段對話的私人研究問題", route="a1", cid=other)
        first = self.send_authorized("第一份指數配置方案", route="a1")
        second = self.send_authorized("第二份債券配置方案", route="a1")
        self.classifier.return_value = decision("backtest", reference=first["id"], followup=True)
        done = self.send_authorized("最先嗰個擺返落舊數字逐月行，結果會點？")
        self.assertEqual(done["route"], "a3")
        self.assertEqual(done["report_job_id"], first["id"])
        self.assertEqual(self.a3.call_args.args[0]["report"], first["result"]["a1"])
        history = json.dumps(self.classifier.call_args.args[1], ensure_ascii=False)
        for job in (first, second):
            self.assertIn(job["id"], history)
        for text in (foreign["id"], foreign["question"], KEY, "private-artifact-field-should-not-go-to-router"):
            self.assertNotIn(text, history)

    def test_semantic_sources_uses_saved_report_and_never_restarts_research(self):
        first = self.send_authorized("第一份配置方案", route="a1")
        self.send_authorized("第二份配置方案", route="a1")
        self.classifier.return_value = decision("sources", reference=first["id"], followup=True)
        result = self.send_authorized("頭先最早嗰份入面提及嘅數字，喺邊一頁可以查返？")
        self.assertEqual(result["route"], "chat")
        reply = self.c.list_messages(self.cid)[-1]
        self.assertEqual(reply["agent"], "A5")
        self.assertIn(first["id"], reply["content"])
        self.assertEqual(self.a1.call_count, 2)
        self.a3.assert_not_called()

    def test_reference_from_another_chat_cannot_supply_artifacts(self):
        other = self.c.create_conversation()["id"]
        foreign = self.send_authorized("私人的另一份配置假設", route="a1", cid=other)
        self.classifier.return_value = decision("sources", reference=foreign["id"], followup=True)
        result = self.send_authorized("頭先嗰幾個數，係邊度可以搵返？")
        self.assertEqual(result["route"], "chat")
        visible = self.c.list_messages(self.cid)[-1]["content"]
        self.assertNotIn(foreign["question"], visible)
        self.assertNotIn(foreign["id"], visible)
        self.a1.assert_called_once()
        self.a3.assert_not_called()

    def test_unqualified_research_followup_preserves_the_report_selected_for_source_lookup(self):
        first = self.send_authorized("第一份全球配置方案", route="a1")
        self.send_authorized("第二份公用事業配置方案", route="a1")
        self.classifier.return_value = decision("sources", reference=first["id"], followup=True)
        self.send_authorized("最早嗰份提及嘅數字，喺邊度查返？")
        self.classifier.return_value = decision("research", followup=True)
        self.send_authorized("改做二十年後先用，又點睇？")
        task = self.a1.call_args.args[0]
        self.assertEqual(task.get("prior_research_job_id"), first["id"])
        self.assertEqual(task.get("prior_research_question"), first["question"])

    def test_clarification_and_reply_preserve_original_question(self):
        original = "我想用月尾剩低嘅錢慢慢儲，幫我睇下點樣？"
        clarifier = "你打算供邊個標的，想我評估入場還是驗證歷史表現？"
        self.classifier.return_value = decision("clarify", question=clarifier)
        first = self.send_authorized(original)
        self.assertEqual(first["route"], "chat")
        self.assertIn(clarifier, self.c.list_messages(self.cid)[-1]["content"])
        self.a1.assert_not_called()
        self.classifier.return_value = decision("research", followup=True)
        answer = "環球大盤嗰個，先睇合唔合適。"
        done = self.send_authorized(answer)
        self.assertEqual(done["route"], "a1")
        history = json.dumps(self.classifier.call_args.args[1], ensure_ascii=False)
        self.assertIn(original, history)
        self.assertIn(clarifier, history)
        task = self.a1.call_args.args[0]
        self.assertIn(original, str(task))
        self.assertIn(answer, str(task))

    def test_explicit_controls_and_orders_do_not_use_semantic_classification(self):
        for prompt in ("你好", "取消", "你可以聯絡新聞 Agent 嗎？", "幫我下單買十股"):
            with self.subTest(prompt=prompt):
                self.assertEqual(self.send_authorized(prompt)["route"], "chat")
        self.assertEqual(self.send_authorized("照做一次", route="a3")["route"], "a3")
        self.classifier.assert_not_called()
        self.a1.assert_not_called()
        self.a3.assert_called_once()

    def test_classified_execution_intent_cannot_create_a_research_or_backtest_task(self):
        self.classifier.return_value = decision("order")
        result = self.send_authorized("用我個戶口真係幫我掃十手，搞掂同我講。")
        self.assertEqual(result["route"], "chat")
        self.classifier.assert_called_once()
        self.a1.assert_not_called()
        self.a3.assert_not_called()
        self.assertRegex(self.c.list_messages(self.cid)[-1]["content"], r"委託|下單|執行|交易|買賣|回測")

    def test_provider_outage_keeps_an_unknown_request_with_a5(self):
        self.classifier.side_effect = RuntimeError("private-provider-detail")
        job = self.send_authorized("呢筆錢擺五六年先郁得，點行好？")
        self.assertEqual(job["route"], "chat")
        self.classifier.assert_called_once()
        self.a1.assert_not_called()
        self.a3.assert_not_called()
        reply = self.c.list_messages(self.cid)[-1]["content"]
        self.assertNotIn("我是 Winter 的本機協調 Agent", reply)
        with self.c._db() as db:
            self.assertNotIn("private-provider-detail", "\n".join(db.iterdump()))

    def test_routing_and_research_share_one_budget_on_success_and_fallback(self):
        cap = 0.5
        question = "納斯達克現在開始定投怎麽樣"

        def check_ledger(job, routing_cost):
            with self.c._db() as db:
                rows = db.execute(
                    "SELECT stage, reserved_usd, charged_usd FROM daily_budget_ledger WHERE job_id=? ORDER BY attempt",
                    (job["id"],),
                ).fetchall()
            self.assertEqual([row["stage"] for row in rows], ["routing", "a1"])
            self.assertAlmostEqual(rows[0]["charged_usd"], routing_cost)
            self.assertAlmostEqual(rows[1]["reserved_usd"], cap - routing_cost)
            self.assertAlmostEqual(rows[1]["charged_usd"], 0.001)

        self.classifier.return_value = decision("research")
        job = self.send_authorized(question, options={"max_usd": cap})
        self.assertEqual(job["routing"]["source"], "model")
        self.assertAlmostEqual(job["routing"]["cost_usd"], 0.0001)
        self.assertAlmostEqual(self.a1.call_args.args[0]["options"]["max_usd"], cap - 0.0001)
        check_ledger(job, 0.0001)

        self.classifier.side_effect = IntentUnavailable("模擬服務中斷", cost_usd=0.0123)
        job = self.send_authorized(question, options={"max_usd": cap})
        self.assertEqual(job["routing"]["source"], "fallback")
        self.assertAlmostEqual(job["routing"]["cost_usd"], 0.0123)
        self.assertAlmostEqual(self.a1.call_args.args[0]["options"]["max_usd"], cap - 0.0123)
        check_ledger(job, 0.0123)

    def test_crash_after_router_reservation_never_repeats_the_external_call(self):
        class WorkerInterrupted(BaseException):
            pass

        cap = 0.5
        self.classifier.side_effect = WorkerInterrupted
        job = self.c.submit(self.cid, "納斯達克現在開始定投怎麽樣", options={"max_usd": cap, "allow_paid": True},
                            research_api_key=KEY, request_id="interrupted")
        with self.assertRaises(WorkerInterrupted):
            self.c.run_once()
        interrupted = self.c.get_job(job["id"])
        self.assertEqual(interrupted["routing"]["source"], "classifying")
        self.assertEqual(interrupted["status"], "running")
        # Simulate lease expiry without a real-time delay. A second coordinator has no in-memory key.
        with self.c._db(write=True) as db:
            db.execute("UPDATE jobs SET lease_until=0 WHERE id=?", (job["id"],))
        recovered = Coordinator(self.c.data_root, a1_runner=self.a1, a3_runner=self.a3,
                                intent_classifier=self.classifier, start_worker=False)
        self.addCleanup(recovered.close)
        self.assertTrue(recovered.run_once())
        saved = recovered.get_job(job["id"])
        self.assertEqual(saved["status"], "completed")
        self.assertEqual(saved["routing"]["source"], "fallback")
        self.assertAlmostEqual(saved["routing"]["cost_usd"], ROUTER_RESERVE_USD)
        self.assertAlmostEqual(self.a1.call_args.args[0]["options"]["max_usd"], cap - ROUTER_RESERVE_USD)
        self.classifier.assert_called_once()
        self.a1.assert_called_once()

