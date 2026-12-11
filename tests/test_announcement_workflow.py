"""End-to-end assistant tests on dated public-source fixtures, without a cloud model."""
import runtime as _winter_runtime
_winter_runtime.configure(preserve_test_env=True)

import tempfile
import unittest
from unittest.mock import Mock, patch

from early_winter_news.journal import Journal
from winter_agents.coordinator import Coordinator


class AnnouncementWorkflowTests(unittest.TestCase):
    prompt = "比較 NVDA 和 AMD 的最新業績公告，如果有可測假設就交給策略部寫草稿，缺資料就問我。"
    options = {"allow_paid": False, "research_model": "gpt-6.2-sol"}

    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.journal = Journal(":memory:")
        self.addCleanup(self.journal.close)
        self.forbidden = Mock(side_effect=AssertionError("unexpected classifier, cloud request or backtest"))
        self.enterContext(patch("winter_agents.coordinator._environment_connection", self.forbidden))
        self.co = Coordinator(folder, news_journal=self.journal, a3_runner=self.forbidden,
                              intent_classifier=self.forbidden, start_worker=False)
        self.addCleanup(self.co.close)
        self.cid = self.co.create_conversation()["id"]

    def publish(self, symbol, body):
        domain = {"AMD": "ir.amd.com", "NVDA": "nvidianews.nvidia.com"}[symbol]
        self.journal.publish(dict(title=f"{symbol} quarterly earnings announcement and financial outlook",
            publisher=symbol, kind="primary", body=body, summary=body, ticker=symbol,
            event_key=f"quarterly-{symbol}", url=f"https://{domain}/news/quarterly-results",
            published_at="2026-11-10T14:00:00Z"))

    def turn(self, text, request_id=None):
        job = self.co.submit(self.cid, text, options=self.options, request_id=request_id)
        self.assertTrue(self.co.run_once())
        result = self.co.get_job(job["id"])
        self.assertEqual(result["status"], "completed", result.get("error"))
        return result

    def publish_guidance(self, symbol, pct):
        self.publish(symbol, f"{symbol} 公布新一季業績及展望。公司預計下一季營收較本季增長 {pct}%，以相同合併口徑計算。"
                     f" The company expects next-quarter revenue to grow {pct}% sequentially.")

    def test_case_runs_in_one_job_and_replay_preserves_draft_and_sources(self):
        self.publish_guidance("NVDA", 8)
        self.publish_guidance("AMD", 12)
        job = self.turn(self.prompt, "stable-comparison")
        self.assertEqual(job["departments"], ["news", "research", "strategy"])
        news, report, draft = [job["result"][step] for step in ("news","a1","strategy_draft")]
        self.assertEqual(job["id"], draft["report_context"]["job_id"])
        self.assertEqual(report["revision_id"], draft["report_context"]["revision_id"])
        self.assertEqual(set(news["evidence_ids"]), set(report["evidence_ids"]))
        self.assertEqual(set(news["evidence_ids"]), {row["id"] for row in draft["report_context"]["evidence"]})
        self.assertEqual({row["symbol"] for row in news["evidence"]}, {"NVDA", "AMD"})
        self.assertEqual(len(news["evidence"]), 2)
        self.assertEqual(draft["report_basis"], "event_study")
        self.assertFalse(draft["spec"])
        self.assertNotIn("a3", job["result"])
        self.assertEqual(self.co.submit(self.cid,self.prompt,options=self.options,request_id="stable-comparison")["id"], job["id"])
        self.assertFalse(self.co.run_once())
        self.forbidden.assert_not_called()

    def test_missing_company_and_one_sided_source_resumes_same_request(self):
        self.publish_guidance("NVDA", 8)
        first=self.turn("比較兩家公司的最新公告，有可測的假設就幫我寫成策略草稿。")
        self.assertEqual(first["result"]["clarification"]["gap"], "companies")
        second=self.turn("NVDA 和 AMD")
        self.assertEqual(second["routing"]["comparison_parent"], first["id"])
        self.assertEqual(second["result"]["clarification"]["gap"], "sources")
        self.assertIn("AMD", second["result"]["clarification"]["summary"])
        self.assertNotIn("a1", second["result"])
        self.publish_guidance("AMD", 12)
        final=self.turn("已新增")
        self.assertEqual(final["routing"]["comparison_parent"], second["id"])
        self.assertIn("strategy_draft", final["result"])
        self.forbidden.assert_not_called()

    def test_noncomparable_announcements_preserve_report_and_ask_one_question(self):
        self.publish("AMD", "AMD launched a developer programme for its new product family. The announcement gives no sales target or profit guidance.")
        self.publish("NVDA", "NVIDIA announced a research collaboration to study new packaging technology. No revenue forecast was disclosed.")
        job = self.turn(self.prompt)
        self.assertEqual(job["departments"], ["news", "research"])
        self.assertTrue(job["result"]["a1"]["summary"])
        self.assertEqual(job["result"]["clarification"]["gap"], "hypothesis")
        self.assertNotIn("strategy_draft", job["result"])
        self.assertEqual(self.co.list_messages(self.cid)[-1]["artifact"]["type"], "comparison_question")
        self.forbidden.assert_not_called()

    def test_research_only_instruction_keeps_strategy_out_of_the_task(self):
        self.publish_guidance("NVDA", 8)
        self.publish_guidance("AMD", 12)
        job=self.turn("只比較 NVDA 和 AMD 的最新公告，不要寫策略草稿。")
        self.assertEqual(job["departments"], ["news", "research"])
        self.assertEqual(set(job["result"]), {"news", "a1"})
        self.forbidden.assert_not_called()

    def test_source_and_draft_lookups_follow_the_current_revision(self):
        self.publish_guidance("NVDA", 8)
        self.publish_guidance("AMD", 12)
        first = self.turn(self.prompt)
        second = self.turn(self.prompt)
        self.assertNotEqual(first["id"], second["id"])
        revision = self.turn("觀察期改為10個交易日")
        sources = self.turn("用了哪些來源？")
        self.assertEqual(sources["routing"]["reference_job_id"], second["id"])
        self.assertEqual(sources["routing"]["draft_job_id"], revision["id"])
        for source in second["result"]["news"]["evidence"]:
            self.assertIn(source["url"], sources["result"]["chat"]["markdown"])
            self.assertIn(source["id"], sources["result"]["chat"]["markdown"])
        view = self.turn("剛才策略草稿的結果是什麼？")
        self.assertEqual(view["result"]["chat"]["markdown"], revision["result"]["strategy_draft"]["markdown"])
        self.assertNotIn("comparison_view", self.turn("最近工作好忙")["routing"])
        self.forbidden.assert_not_called()

    def test_source_lookup_does_not_interrupt_a_clarification(self):
        self.publish_guidance("AMD", 12)
        pending = self.turn(self.prompt)
        self.assertEqual(pending["result"]["clarification"]["gap"], "sources")
        sources = self.turn("用了哪些來源？")
        self.assertIn("ir.amd.com", sources["result"]["chat"]["markdown"])
        self.publish_guidance("NVDA", 8)
        resumed = self.turn("繼續")
        self.assertEqual(resumed["routing"]["comparison_parent"], pending["id"])
        self.assertIn("strategy_draft", resumed["result"])
        self.forbidden.assert_not_called()

    def test_task_details_open_the_selected_sources_report_and_draft_revision(self):
        from streamlit.testing.v1 import AppTest
        from winter_agents import chat_ui

        self.publish_guidance("AMD", 12)
        pending = self.turn(self.prompt)
        self.publish_guidance("NVDA", 8)
        original = self.turn("繼續")
        edited = self.turn("觀察期改為10個交易日")
        jobs = self.co.list_jobs(self.cid)
        messages = self.co.list_messages(self.cid)
        data = {f"/api/v1/conversations/{self.cid}/jobs": jobs,
                f"/api/v1/conversations/{self.cid}/messages": messages}
        data.update({f"/api/v1/jobs/{j['id']}/events": self.co.list_events(j["id"]) for j in jobs})
        with patch.object(chat_ui, "_api", side_effect=data.__getitem__):
            app = AppTest.from_string(f"from winter_agents.chat_ui import _messages\n_messages({self.cid!r})").run()
            self.assertFalse(app.exception)
            self.assertIn("NVDA", app.info[0].value)
            self.assertNotIn(f"disclosure-{pending['id']}-draft", [b.key for b in app.button])
            result = original["result"]
            for job, step, excerpt in (
                    (original, "news", result["news"]["evidence"][0]["url"]),
                    (original, "report", result["a1"]["summary"]),
                    (original, "draft", result["strategy_draft"]["markdown"]),
                    (edited, "draft", edited["result"]["strategy_draft"]["markdown"])):
                with self.subTest(step=step, job=job["id"]):
                    app.button(key=f"disclosure-{job['id']}-{step}").click().run()
                    self.assertFalse(app.exception)
                    self.assertTrue(any(excerpt in item.value for item in app.markdown))
                    if step == "report":
                        self.assertTrue(any(result["a1"]["revision_id"] in c.value for c in app.caption))
                    back = next(b for b in app.button if b.label == "返回原任務")
                    back.click().run()
                    self.assertFalse(app.exception)
                    self.assertFalse(any(b.label == "返回原任務" for b in app.button))
            self.assertEqual(len(self.co.list_jobs(self.cid)), 3)
            self.forbidden.assert_not_called()
