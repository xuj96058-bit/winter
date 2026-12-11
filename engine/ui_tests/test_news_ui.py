"""Integrated news navigation and session credential UI regressions."""
from __future__ import annotations

from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "modules/news")]

from ui_tests.workbench_navigation import open_page
from early_winter.workbench.news import NEWS_PAGES, export_report_to_knowledge
from early_winter_news.research_store import ResearchConflictError, ResearchStore
from memory_training.knowledge_store import KnowledgeStore


def news_page(page):
    from early_winter.workbench.news import consume_news_navigation, render_news
    import streamlit as st
    if target := consume_news_navigation():
        page = target
    st.session_state["test_active_news_page"] = page
    render_news(page, "deepseek", "deepseek-v4-pro", "", False)


class NewsUiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.reports = self.folder / "reports.db"
        self.knowledge = self.folder / "knowledge.db"
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch("early_winter_news.research_store.DEFAULT_DB_PATH", self.reports))
        self.stack.enter_context(patch("early_winter_news.telegram_source.DEFAULT_DB_PATH", self.folder / "telegram.db"))
        self.saved_investat = self.stack.enter_context(patch("early_winter_news.investat_credentials.saved_token", return_value=""))
        self.stack.enter_context(patch.dict(os.environ, {"EARLY_WINTER_KNOWLEDGE_DB": str(self.knowledge),
                                                        "INVESTAT_MCP_TOKEN": "",
                                                        "EARLY_WINTER_WEEKLY_DB": str(self.folder / "weekly.db"),
                                                        "PYTHON_DOTENV_DISABLED": "1"}))
        self.network = self.stack.enter_context(patch(
            "requests.sessions.Session.request", side_effect=AssertionError("Unexpected network")))

    def create_report(self):
        with ResearchStore() as store:
            return store.create_report(
                topic="來源核對", title="測試研究報告", body="來源支持的研究判斷。[S1]",
                sources=[{"id": "S1", "title": "原始消息", "url": "https://example.org/source",
                          "text": "可追溯的來源快照"}],
                provider="synthetic", model="offline", as_of="2026-10-30",
                metadata={"review_status": "pending"},
            )

    def test_all_seven_pages_render_without_network_or_paid_calls(self):
        from streamlit.testing.v1 import AppTest
        from early_winter_news.news_store import NewsStore
        from early_winter_news.chartbook import ChartbookStore
        news_init, chart_init = NewsStore.__init__, ChartbookStore.__init__
        with patch.object(NewsStore, "__init__", lambda instance, path=None: news_init(instance, self.folder / "news.db")), \
             patch.object(ChartbookStore, "__init__", lambda instance, path=None: chart_init(instance, self.folder / "charts.db")), \
             patch("early_winter_news.telegram_source.DEFAULT_DB_PATH", self.folder / "telegram.db"), \
             patch("early_winter_news.collector.EVENTS_FILE", self.folder / "events.jsonl"):
            for page in NEWS_PAGES:
                with self.subTest(page=page):
                    app = AppTest.from_function(news_page, args=(page,), default_timeout=30).run()
                    self.assertFalse(app.exception, [str(item.value) for item in app.exception])
                    self.assertEqual(app.session_state["test_active_news_page"], page)
        self.network.assert_not_called()

    def test_clear_session_restores_saved_investat_for_news_operations(self):
        from streamlit.testing.v1 import AppTest
        self.saved_investat.return_value = "synthetic-vault-token"
        with patch("early_winter_news.integrated_pages.render_sources") as sources, \
             patch("early_winter_news.investat_credentials.forget_token") as forget:
            app = AppTest.from_function(news_page, args=("新聞來源",), default_timeout=30).run()
            self.assertEqual(sources.call_args.kwargs["effective_investat_token"], "synthetic-vault-token")
            self.assertEqual(app.text_input(key="ew_news_investat_token").value, "")
            self.assertNotIn("synthetic-vault-token", str(app.session_state.to_dict()))
            app.text_input(key="ew_news_investat_token").input("synthetic-session-override").run()
            self.assertEqual(sources.call_args.kwargs["effective_investat_token"], "synthetic-session-override")
            app.button(key="ew_news_clear_connections").click().run()
            self.assertEqual(sources.call_args.kwargs["effective_investat_token"], "synthetic-vault-token")
            self.assertEqual(app.text_input(key="ew_news_investat_token").value, "")
            self.assertFalse(app.exception)
            forget.assert_not_called()
        self.network.assert_not_called()

    def test_report_gallery_cross_link_enters_editor_and_preserves_selection(self):
        from streamlit.testing.v1 import AppTest
        report = self.create_report()
        app = AppTest.from_function(news_page, args=("報告展示",), default_timeout=30).run()
        self.assertFalse(app.exception)
        app.button(key="report_gallery_new").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state["test_active_news_page"], "研究報告")
        self.assertEqual(app.session_state["research_report_view"], "生成新報告")
        self.network.assert_not_called()

    def test_entering_telegram_credentials_does_not_connect_or_persist_them(self):
        from streamlit.testing.v1 import AppTest
        fake_token = "1234567:synthetic-credential-never-use-this-123456"
        with patch("early_winter_news.telegram_source.DEFAULT_DB_PATH", self.folder / "telegram.db"):
            app = AppTest.from_function(news_page, args=("實時新聞",), default_timeout=30).run()
            app.text_input(key="ew_news_telegram_token").set_value(fake_token).run()
            app.text_input(key="ew_news_telegram_chat").set_value("-1001234567890").run()
            self.assertFalse(app.exception)
            self.assertFalse(app.session_state.get("ew_news_receiving", False))
            for path in self.folder.rglob("*"):
                if path.is_file():
                    self.assertNotIn(fake_token.encode(), path.read_bytes())
            app.button(key="ew_news_clear_connections").click().run()
            self.assertEqual(app.text_input(key="ew_news_telegram_token").value, "")
        self.network.assert_not_called()



    def test_root_navigation_preserves_report_generation_inputs_and_selected_articles(self):
        from datetime import date, datetime, timezone
        from streamlit.testing.v1 import AppTest
        from early_winter_news.news_store import NewsStore
        from early_winter_news.chartbook import ChartbookStore
        news_path = self.folder / "news.db"
        with NewsStore(news_path) as inbox:
            inbox.ingest([{"source_id": "cnbc_top", "source_name": "Synthetic news", "source_kind": "media",
                          "region": "US", "title": "Synthetic AI research item",
                          "url": "https://example.org/news-draft", "published_at": datetime.now(timezone.utc).isoformat(),
                          "summary": "Synthetic AI research source text.", "content": "Source evidence for the draft.",
                          "content_scope": "provided_text", "external_id": "draft-regression"}])
            article_id = inbox.search_articles(limit=1)["items"][0]["id"]
        news_init, chart_init = NewsStore.__init__, ChartbookStore.__init__
        with patch.object(NewsStore, "__init__", lambda instance, path=None: news_init(instance, news_path)), \
             patch.object(ChartbookStore, "__init__", lambda instance, path=None: chart_init(instance, self.folder / "charts.db")), \
             patch.dict(os.environ, {"EARLY_WINTER_WORKBENCH_DB": str(self.folder / "workbench.db")}):
            app = AppTest.from_file(str(ROOT / "workbench_app.py"), default_timeout=30).run()
            open_page(app, "研究報告")
            app.text_input(key="research_topic").set_value("Unique unsaved topic").run()
            app.text_input(key="research_keywords").set_value("AI, draft").run()
            app.date_input(key="research_start").set_value(date(2026, 1, 2)).run()
            app.multiselect(key="research_news_sources").set_value(["cnbc_top"]).run()
            app.checkbox(key="research_show_all_articles").set_value(True).run()
            app.multiselect(key="research_article_ids").set_value([article_id]).run()
            app.radio(key="research_report_mode").set_value("資料缺口簡報").run()
            app.text_area(key="research_instructions").set_value("Unsaved instructions survive navigation.").run()
            self.assertFalse(app.exception)
            open_page(app, "圖表庫")
            open_page(app, "研究報告")
            self.assertFalse(app.exception, [item.message for item in app.exception])
            self.assertEqual(app.text_input(key="research_topic").value, "Unique unsaved topic")
            self.assertEqual(app.text_input(key="research_keywords").value, "AI, draft")
            self.assertEqual(app.date_input(key="research_start").value, date(2026, 1, 2))
            self.assertEqual(app.multiselect(key="research_news_sources").value, ["cnbc_top"])
            self.assertEqual(app.multiselect(key="research_article_ids").value, [article_id])
            self.assertEqual(app.radio(key="research_report_mode").value, "資料缺口簡報")
            self.assertEqual(app.text_area(key="research_instructions").value, "Unsaved instructions survive navigation.")
        self.network.assert_not_called()

    def test_root_navigation_preserves_event_reader_and_unsaved_report_editor(self):
        from streamlit.testing.v1 import AppTest
        from early_winter_news.news_store import NewsStore
        from early_winter_news.chartbook import ChartbookStore
        report = self.create_report()
        news_init, chart_init = NewsStore.__init__, ChartbookStore.__init__
        with patch.object(NewsStore, "__init__", lambda instance, path=None: news_init(instance, self.folder / "news.db")), \
             patch.object(ChartbookStore, "__init__", lambda instance, path=None: chart_init(instance, self.folder / "charts.db")), \
             patch("early_winter_news.news_store.DEFAULT_DB_PATH", self.folder / "news.db"), \
             patch.dict(os.environ, {"EARLY_WINTER_WORKBENCH_DB": str(self.folder / "workbench.db")}):
            app = AppTest.from_file(str(ROOT / "workbench_app.py"), default_timeout=30).run()
            open_page(app, "新聞查詢")
            app.text_area(key="event_news_text").set_value("尚未送出分析的新聞草稿").run()
            app.text_input(key="event_topic").set_value("未完成的事件問題").run()
            open_page(app, "研究閱讀")
            app.text_input(key="reader_query").set_value("semiconductor draft").run()
            app.text_input(key="reader_search_name").set_value("未保存的關注清單").run()
            open_page(app, "研究報告")
            app.session_state["research_report_view"] = "報告庫與編輯"
            app.run()
            body_key = f"research_editor_body_{report['id']}"
            app.text_area(key=body_key).set_value("尚未保存的報告修改").run()
            app.text_input(key=f"research_edit_note_{report['id']}").set_value("尚未保存的修改說明").run()
            open_page(app, "圖表庫")
            open_page(app, "研究報告")
            self.assertFalse(app.exception, [item.message for item in app.exception])
            self.assertEqual(app.session_state["research_report_view"], "報告庫與編輯")
            self.assertEqual(app.text_area(key=body_key).value, "尚未保存的報告修改")
            self.assertEqual(app.text_input(key=f"research_edit_note_{report['id']}").value, "尚未保存的修改說明")
            open_page(app, "新聞查詢")
            self.assertEqual(app.text_area(key="event_news_text").value, "尚未送出分析的新聞草稿")
            self.assertEqual(app.text_input(key="event_topic").value, "未完成的事件問題")
            open_page(app, "研究閱讀")
            self.assertEqual(app.text_input(key="reader_query").value, "semiconductor draft")
            self.assertEqual(app.text_input(key="reader_search_name").value, "未保存的關注清單")
            with ResearchStore() as store:
                self.assertEqual(store.get_report(report["id"])["body"], report["body"])
        self.network.assert_not_called()

if __name__ == "__main__":
    unittest.main()
