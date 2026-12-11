"""Weekly report handoffs through the real workbench without a network request."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "modules/news")]
from streamlit.testing.v1 import AppTest
from early_winter.weekly_archive import save_report
from early_winter.weekly_editor import publish_edited_article
from early_winter.workbench.store import WorkbenchStore


class WeeklyHandoffTests(unittest.TestCase):
    def setUp(self):
        stack = self.enterContext(ExitStack())
        directory = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.archive = directory / "weekly.sqlite3"
        self.workbench = directory / "workbench.sqlite3"
        kb = directory / "knowledge.db"
        stack.enter_context(patch.dict(os.environ, {
            "EARLY_WINTER_WEEKLY_DB": str(self.archive), "EARLY_WINTER_WORKBENCH_DB": str(self.workbench),
            "EARLY_WINTER_KNOWLEDGE_DB": str(kb), "EARLY_WINTER_SECTOR_DB": str(directory / "sector.db"),
            "NEWS_DATA_DIR": str(directory / "news"), "LLM_PROVIDER": "deepseek",
        }))
        stack.enter_context(patch("dotenv.load_dotenv", return_value=False))
        stack.enter_context(patch("early_winter.workbench.data.list_experiments", return_value=[]))
        stack.enter_context(patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("external request")))
        stack.enter_context(patch("requests.sessions.Session.request", side_effect=AssertionError("external request")))
        self.send = stack.enter_context(patch("early_winter.workbench.chat.complete_chat",
            return_value={"text": "測試回覆", "provider": "deepseek", "model": "deepseek-v4-pro"}))
        self.run_research = stack.enter_context(patch("early_winter.investment_agent.run_investment_research"))
        self.idea = {"title": "收益率差距值得跟進嗎？", "symbol": "LT", "benchmark": "ST",
                     "pricing": "信用因素有待核查", "catalyst": "比較財報", "invalidation": "利差收窄",
                     "horizon": "下期週報", "thesis": "兩者走勢不同", "evidence_ids": ["rates"]}
        self.report = {"title": "利率研究", "week_end": "2025-04-04", "summary": "長端走勢",
                       "markdown": "當週分析", "themes": [], "opportunities": [self.idea],
                       "evidence": [{"id": "rates", "label": "十年收益率", "symbol": "LT", "start_date": "2025-03-28",
                                     "end_date": "2025-04-04", "previous": 3.9, "value": 4.0, "change": 10,
                                     "unit": "%", "change_unit": "bp", "source_url": "https://example.org/rates"}]}
        self.version = save_report(self.report, db_path=self.archive)
        self.other = save_report({**self.report, "title": "另一期測試", "week_end": "2025-04-11"}, db_path=self.archive)

    def app(self, page):
        app = AppTest.from_file(str(ROOT / "workbench_app.py"), default_timeout=30)
        app.session_state["workspace"] = page
        app.session_state["ai_api_key"] = "offline-placeholder"
        app.run()
        self.assertFalse(app.exception)
        return app

    def test_chat_attachment_survives_followups_and_reopen_only_within_the_bound_thread(self):
        app = self.app("Agent 對話")
        self.assertFalse(self.send.called)
        app.selectbox(key="weekly_chat_report").set_value(self.version).run()
        app.chat_input(key="chat_prompt").set_value("利率變動了多少？").run()
        self.assertFalse(app.exception)
        self.assertEqual(self.send.call_count, 1)
        args = self.send.call_args.args
        self.assertIn(self.version, args[4]["weekly_report"])
        self.assertIn("https://example.org/rates", args[4]["weekly_report"])
        chat_id = WorkbenchStore(self.workbench).list_chats()[0]["id"]
        saved = WorkbenchStore(self.workbench).get_messages(chat_id)
        self.assertTrue(all(json.loads(m["context"])["weekly_report_id"] == self.version for m in saved))
        app.chat_input(key="chat_prompt").set_value("另一個解釋呢？").run()
        self.assertEqual(len(self.send.call_args.args[3]), 3)
        reopened = self.app("Agent 對話")
        reopened.selectbox(key="chat_selection").set_value(chat_id).run()
        self.assertTrue(any(self.report["title"] == s.value for s in reopened.subheader))
        next(button for button in reopened.button if button.label == "新對話").click().run()
        self.assertEqual(reopened.selectbox(key="weekly_chat_report").value, "")
        reopened.chat_input[0].set_value("解釋分散的意義").run()
        self.assertFalse(reopened.exception)
        self.assertNotIn(self.version, str(self.send.call_args))
        self.assertNotIn("另一個解釋呢", str(self.send.call_args))

    def test_opportunity_prefill_is_explicit_editable_and_linked_to_selected_version(self):
        app = self.app("板塊機會")
        app.selectbox(key="weekly_sector_report").set_value(self.version).run()
        self.assertFalse(self.run_research.called)
        app.button(key="weekly_prefill").click().run()
        self.assertFalse(app.exception)
        question = app.text_area(key="sector_agent_question").value
        for part in (self.version, "LT", "ST", "2025-04-04", "利差收窄", "https://example.org/rates", "比較財報"):
            self.assertIn(part, question)
        self.assertNotIn(self.other, question)
        self.assertLessEqual(len(question), 2000)
        self.assertFalse(self.run_research.called)
        app.selectbox(key="weekly_sector_report").set_value(self.other).run()
        self.assertNotIn(self.version, app.text_area(key="sector_agent_question").value)

    def test_a_question_can_reach_an_asset_beyond_the_general_digest(self):
        from early_winter.workbench.weekly_bridge import weekly_question_context
        rows = [{"id": f"obs-{i}", "title": "存檔新聞", "published_at": "2025-04-01",
                 "summary": "x" * 300} for i in range(80)]
        report = {**self.report, "themes": [], "opportunities": [], "evidence": [*rows, *self.report["evidence"]]}
        self.assertNotIn("example.org/rates", weekly_question_context(report, "整體市場如何？"))
        self.assertIn("example.org/rates", weekly_question_context(report, "請比較 LT 的升幅"))

    def test_release_acronyms_and_chinese_market_names_reach_late_primary_sources(self):
        from early_winter.workbench.weekly_bridge import weekly_question_context
        filler = [{"id": f"obs-{i}", "title": "舊有觀測", "summary": "x" * 300} for i in range(80)]
        tail = [{"id": "R-C", "title": "十月價格調查發布", "summary": "季度附註。CPI 按月升 0.4%。",
                 "url": "https://example.org/cpi-release"},
                {"id": "R-P", "title": "十月生產物價指數", "summary": "最終需求 PPI 按月升 0.3%。",
                 "url": "https://example.org/ppi-release"},
                {"id": "M-G", "symbol": "GC=F", "label": "黃金近月期貨", "unit": "USD",
                 "value": 900, "change": -1, "source_url": "https://example.org/gold-series"}]
        report = {**self.report, "themes": [], "opportunities": [], "evidence": [*filler, *tail]}
        context = weekly_question_context(report, "CPI 和 PPI 比預期高嗎？")
        self.assertIn("example.org/cpi-release", context)
        self.assertIn("example.org/ppi-release", context)
        self.assertNotIn("example.org/gold-series", context)
        self.assertLess(len(context), 14100)
        self.assertIn("example.org/gold-series", weekly_question_context(report, "金價為何下跌？"))

    def test_weekly_page_handoffs_carry_the_exact_selected_revision(self):
        for label, destination, widget in [
                ("在 Agent 對話追問", "Agent 對話", "weekly_chat_report"),
                ("到「發現機會」核查", "板塊機會", "weekly_sector_report")]:
            with self.subTest(destination=destination):
                app = self.app("每週市場研報")
                app.selectbox(key="weekly_saved_edition").set_value(self.version).run()
                next(button for button in app.button if button.label == label).click().run()
                self.assertFalse(app.exception)
                self.assertEqual(app.session_state["workspace"], destination)
                self.assertEqual(app.selectbox(key=widget).value, self.version)
        self.assertFalse(self.send.called)
        self.assertFalse(self.run_research.called)

    def test_deep_link_to_edited_article_renders_figure_and_keeps_selected_revision(self):
        chart = {"title":"期限比較", "unit":"bp", "points":[{"label":"十年期", "value":10}],
                 "caption":"按收益率變化比較。", "evidence_ids":["rates"]}
        article = {"title":"期限研究", "summary":"長端收益率上升。", "opportunities":[self.idea],
                   "sections":[{"heading":"曲線變化", "analysis":"需要分開比較期限。", "charts":[chart],
                                "evidence_ids":["rates"]}]}
        edition = publish_edited_article({"id": self.version}, article, db_path=self.archive)
        app = self.app("Agent 對話")
        app.query_params.update(view="weekly", edition=edition["id"])
        app.run()
        self.assertFalse(app.exception, [e.message for e in app.exception])
        self.assertEqual(app.selectbox(key="weekly_saved_edition").value, edition["id"])
        self.assertTrue(any("需要分開比較期限" in m.value for m in app.markdown))
        self.assertTrue(any("長端收益率上升" in m.value for m in app.markdown))
        self.assertTrue(app.get("vega_lite_chart"))
        next(b for b in app.button if b.label == "到「發現機會」核查").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.selectbox(key="weekly_sector_report").value, edition["id"])
        app.button(key="weekly_prefill").click().run()
        self.assertIn(edition["id"], app.text_area(key="sector_agent_question").value)
        self.assertFalse(self.run_research.called)
