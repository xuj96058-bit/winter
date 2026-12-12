import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch

from winter_agents.coordinator import Coordinator


SMA = "XLE 雙均線(5,20)，金叉買入，死叉賣出"
MACD = "XLE MACD 底背離買入，頂背離賣出"
CUTOFF = "2025-11-16"


class StrategyDispatchTests(unittest.TestCase):
    def setUp(self):
        from tests.strategy_prices import strategy_prices
        self.enterContext(strategy_prices())
        tmp = tempfile.TemporaryDirectory(prefix="winter-strategy-")
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.legacy = Mock(return_value={"summary": "Fixed rule ran"})
        self.classifier = Mock(side_effect=AssertionError("Custom rules must be routed locally"))
        self.c = self.worker()
        self.cid = self.c.create_conversation()["id"]
        self.run_engine = self.enter_patch("winter_agents.custom_backtest.run_custom_backtest")
        self.run_engine.return_value = {"id": "A3-example", "summary": "Confirmed backtest result"}

    def enter_patch(self, name):
        patcher = patch(name)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def worker(self, **kwargs):
        c = Coordinator(self.root, a1_runner=lambda *_: {"title": "Sector report"}, a3_runner=self.legacy,
                        start_worker=False, intent_classifier=self.classifier, **kwargs)
        self.addCleanup(c.close)
        return c

    def submit(self, text, **kwargs):
        return self.c.submit(self.cid, text, **kwargs)

    def finish(self, job):
        self.assertTrue(self.c.run_once())
        result = self.c.get_job(job["id"])
        self.assertEqual(result["status"], "completed", result["error"])
        return result

    def draft(self, text=SMA, **kwargs):
        job = self.finish(self.submit(text, **kwargs))
        self.assertEqual(job["departments"], ["strategy"])
        self.assertEqual(set(job["result"]), {"strategy_draft"})
        return job["result"]["strategy_draft"]

    def test_chat_draft_explicit_confirmation_exact_spec_and_durable_duplicate(self):
        draft = self.draft(as_of=CUTOFF, research_api_key="fake-routing-key")
        self.assertEqual(draft["status"], "ready")
        self.assertIn(CUTOFF, draft["markdown"])
        self.assertEqual(draft["revision"], 1)
        message = self.c.list_messages(self.cid)[-1]
        self.assertEqual((message["agent_label"], message["can_confirm"]), ("策略開發經理", True))
        events = self.c.list_events(draft["draft_job_id"])
        self.assertIn("助手 → 策略開發部 → 策略開發經理", [e["message"] for e in events])
        self.classifier.assert_not_called()
        self.run_engine.assert_not_called()
        with self.assertRaises(ValueError):
            self.submit("直接回測")

        rebound = self.worker()
        def confirm(worker):
            return worker.submit(self.cid, "確認並回測", options={"confirm_draft_id": draft["draft_job_id"]})
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, duplicate = list(pool.map(confirm, (self.c, rebound)))
        self.assertEqual(first["id"], duplicate["id"])
        finished = self.finish(first)
        self.assertEqual(finished["routing"]["intent"], "strategy_confirm")
        self.assertEqual(finished["as_of"], CUTOFF)
        self.assertEqual(self.submit("確認回測")["id"], first["id"])
        self.assertFalse(self.c.run_once())
        self.run_engine.assert_called_once()
        args, kwargs = self.run_engine.call_args
        self.assertEqual(args, (draft["spec"],))
        self.assertEqual((kwargs["as_of"], kwargs["draft_job_id"]), (CUTOFF, draft["draft_job_id"]))
        self.assertFalse(self.c.list_messages(self.cid)[1]["can_confirm"])
        self.legacy.assert_not_called()

    def test_edit_invalidates_old_button_before_worker_claims_edit(self):
        first = self.draft()
        edit = self.submit("改成10/40日")
        self.assertFalse(self.c.list_messages(self.cid)[1]["can_confirm"])
        with self.assertRaises(ValueError):
            self.submit("確認並回測", options={"confirm_draft_id": first["draft_job_id"]})
        with self.assertRaises(ValueError):
            self.submit("確認")
        second = self.finish(edit)["result"]["strategy_draft"]
        self.assertEqual((second["revision"], second["spec"]["entry"]["slow"]), (2, 40))
        self.assertEqual(first["spec"]["entry"]["slow"], 20)
        with self.assertRaises(ValueError):
            self.submit("確認並回測", options={"confirm_draft_id": first["draft_job_id"]})
        self.finish(self.submit("確認"))
        self.assertEqual(self.run_engine.call_args.args, (second["spec"],))

    def test_queued_draft_and_clarifying_reply_preserve_both_sides(self):
        first = self.submit("雙均線(5,20)，金叉買入，死叉賣出")
        reply = self.submit("XLE")
        preview = self.finish(first)["result"]["strategy_draft"]
        self.assertEqual(preview["status"], "clarify")
        self.assertIn("symbol", preview["missing"])
        fixed = self.finish(reply)["result"]["strategy_draft"]
        self.assertEqual(fixed["spec"]["symbol"], "XLE")
        self.assertEqual(fixed["status"], "ready")
        self.run_engine.assert_not_called()

    def test_manual_and_report_routes_do_not_ignore_added_filters(self):
        plain = "回測 XLE 相對 SPY 的十日動能"
        self.finish(self.submit(plain, route="a3", options={"target_pct": 20, "commission_bps": 5}))
        report = self.finish(self.submit("寫封存研報", route="a1", options={"research_mode": "archive"}))
        for text, options in [
            (plain + "，只在星期三買入", {}),
            (plain + "，只有 XLE 跑贏 SPY 超過 5 個百分點才入場", {}),
            (plain + "，遇到颱風保持現金", {}),
            ("回測這份研報，但只在星期三買入", {"report_job_id": report["id"]}),
        ]:
            with self.subTest(text=text):
                pending = self.draft(text, route="a3", options=options)
                self.assertEqual(pending["status"], "clarify")
                self.assertIsNone(pending["spec"])
                with self.assertRaises(ValueError):
                    self.submit("確認回測")
        self.legacy.assert_called_once()
        self.run_engine.assert_not_called()

    def test_no_cross_conversation_or_implicit_or_mutated_confirmation(self):
        ready = self.draft(MACD)
        other = self.c.create_conversation()["id"]
        with self.assertRaises(ValueError):
            self.c.submit(other, "確認回測", options={"confirm_draft_id": ready["draft_job_id"]})
        for options, when in (({"target_pct": 50}, None), ({}, "1999-12-31"), ({"rule_spec": {}}, None)):
            with self.subTest(options=options, when=when), self.assertRaises(ValueError):
                self.submit("確認回測", options=options, as_of=when)
        with self.assertRaises(ValueError):
            self.submit("確認回測，但加上星期三限制", options={"confirm_draft_id": ready["draft_job_id"]})
        message = self.draft("確認回測，但只在星期三買入")
        self.assertEqual(message["status"], "clarify")
        with self.assertRaises(ValueError):
            self.submit("確認回測")
        self.run_engine.assert_not_called()

    def test_cancel_or_intervening_chat_cannot_confirm_an_old_draft(self):
        self.draft()
        self.finish(self.submit("取消"))
        self.assertFalse(self.c.list_messages(self.cid)[1]["can_confirm"])
        with self.assertRaises(ValueError):
            self.submit("確認回測")
        self.run_engine.assert_not_called()

    def test_failed_run_retry_reuses_same_job_and_snapshot(self):
        ready = self.draft()
        self.run_engine.side_effect = [ValueError("test interrupted data read"), self.run_engine.return_value]
        failed = self.submit("確認回測", request_id="retry-confirm")
        self.assertTrue(self.c.run_once())
        self.assertEqual(self.c.get_job(failed["id"])["status"], "failed")
        self.assertTrue(self.c.list_messages(self.cid)[1]["can_confirm"])
        retry = self.submit("確認回測", request_id="retry-confirm")
        self.assertEqual((retry["id"], retry["status"]), (failed["id"], "queued"))
        self.finish(retry)
        self.assertFalse(self.c.run_once())
        self.assertEqual([call.args for call in self.run_engine.call_args_list], [(ready["spec"],)] * 2)

    def test_clarification_accepts_a_short_answer_and_keeps_research_separate(self):
        first = self.draft("XLE 放量就買入")
        self.assertEqual(first["status"], "clarify")
        answer = self.draft("過去五個交易日平均成交量的 1.5 倍")
        self.assertEqual(answer["previous_draft_id"], first["draft_job_id"])
        self.assertEqual(answer["status"], "clarify")  # no exit yet
        unrelated = self.submit("請分析 NVDA 的估值", options={"allow_paid": False})
        self.assertEqual(unrelated["route"], "a1")
        with self.assertRaises(ValueError):
            self.submit("確認回測")
        self.run_engine.assert_not_called()
        self.legacy.assert_not_called()

    def test_model_followup_uses_full_lineage_and_only_the_strategy_session_key(self):
        first_text = "XLE 當我的恐慌指標響起才買入"
        answer = "以過去三日跌幅作準"
        key = "unit-strategy-session-marker"
        observed = []
        def assist(q, previous, local, *, api_key, output_language):
            observed.append((list(local["source_turns"]), api_key, local["_draft_budget_usd"]))
            return dict(local, status="clarify", spec=None, draft_source="model", message="請補充賣出條件。")
        self.c = self.worker(strategy_assistant=assist)
        with patch("winter_agents.coordinator._environment_connection", side_effect=AssertionError("No ambient key")):
            initial = self.draft(first_text, strategy_api_key=key, options={"allow_paid":True,"max_usd":0.2}, as_of=CUTOFF)
            # Resumed on another process: no transient key remains on that worker.
            self.c = self.worker(strategy_assistant=assist)
            revised = self.draft(answer, research_api_key="other-session", options={"allow_paid":False})
        self.assertEqual(observed, [([first_text], key, 0.2), ([first_text, answer], None, 3.0)])
        self.assertEqual(revised["previous_draft_id"], initial["draft_job_id"])
        self.assertEqual(revised["as_of"], CUTOFF)
        self.assertNotIn("_draft_budget_usd", initial)
        self.assertNotIn("source_turns", revised)
        with self.assertRaises(ValueError):
            self.submit("確認回測")
        with self.c._db() as db:
            self.assertNotIn(key, "\n".join(db.iterdump()))
        self.run_engine.assert_not_called()

    def test_no_model_for_ready_rules_or_without_strategy_connection(self):
        stub = Mock(side_effect=AssertionError("Should be resolved locally"))
        self.c = self.worker(strategy_assistant=stub)
        self.assertEqual(self.draft(SMA, strategy_api_key="synthetic")["status"], "ready")
        self.draft("XLE 放量就買入", strategy_api_key="synthetic", options={"allow_paid":False})
        self.draft("我的自訂規則是銷量增長才買入", research_api_key="synthetic")
        stub.assert_not_called()
        self.run_engine.assert_not_called()

    def test_recent_return_strategy_is_not_a_past_performance_lookup(self):
        draft = self.draft("回測 XLE，最近三日回報高於百分之五時買入，星期三賣出")
        self.assertIn(draft["status"], ("ready", "clarify"))
        self.run_engine.assert_not_called()

    def test_colloquial_single_entry_idea_reaches_manager_and_requests_an_exit(self):
        text = "XLE 放量之後才入貨"
        model = Mock(side_effect=lambda q, previous, local, **kwargs: dict(local, draft_source="model",
                    open_questions=[{"slot": "model", "prompt": "如何定義放量？" if not previous else "何時沽出？"}]))
        self.c = self.worker(strategy_assistant=model)
        first = self.draft(text, strategy_api_key="synthetic", options={"allow_paid": True})
        self.assertEqual(first["status"], "clarify")
        updated = self.draft("用最近二十天的均量作準", strategy_api_key="synthetic", options={"allow_paid": True})
        self.assertEqual(updated["previous_draft_id"], first["draft_job_id"])
        self.assertEqual(model.call_count, 2)
        self.assertEqual(model.call_args.args[1]["open_questions"], [{"slot": "model", "prompt": "如何定義放量？"}])
        self.draft("連升三日", strategy_api_key="synthetic", options={"allow_paid": True})
        self.assertEqual(model.call_args.args[1]["manager_questions"], [
            {"turn": 1, "question": "如何定義放量？"}, {"turn": 2, "question": "何時沽出？"}])
        self.run_engine.assert_not_called()

    def test_an_incomplete_breakout_request_goes_to_the_manager(self):
        for text in ("回測 XLE，突破近期高點", "我有一個突破的投資想法，想找經理幫我整理", "我想在成交量飆升時撈底"):
            with self.subTest(text=text):
                self.cid = self.c.create_conversation()["id"]
                self.assertEqual(self.draft(text, options={"allow_paid":False})["status"], "clarify")
        self.run_engine.assert_not_called()
