"""Draft provenance and navigation through the workbench and existing news editor."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "modules/news")]
from streamlit.testing.v1 import AppTest
from early_winter.weekly_archive import save_report
from early_winter.workbench.chat_market_drafts import draft_message_context, save_chat_market_draft
from early_winter.workbench.store import WorkbenchStore
from early_winter_news.research_store import ResearchStore


class ChatMarketDraftTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.library = self.directory / "reports.db"
        self.enterContext(patch.dict(os.environ, {
            "EARLY_WINTER_WORKBENCH_DB": str(self.directory / "workbench.sqlite3"),
            "EARLY_WINTER_WEEKLY_DB": str(self.directory / "week.sqlite3"),
            "EARLY_WINTER_KNOWLEDGE_DB": str(self.directory / "knowledge.db"),
            "NEWS_DATA_DIR": str(self.directory / "news")
        }))
        self.enterContext(patch("early_winter_news.research_store.DEFAULT_DB_PATH", self.library))
        self.enterContext(patch("early_winter.workbench.data.list_experiments", return_value=[]))
        self.enterContext(patch("dotenv.load_dotenv", return_value=False))
        self.enterContext(patch("requests.sessions.Session.request", side_effect=AssertionError("network")))
        self.enterContext(patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("network")))
        self.store = WorkbenchStore(os.environ["EARLY_WINTER_WORKBENCH_DB"])
        self.chat = self.store.create_chat("收益率")
        report = {"week_end": "2025-04-04", "title": "舊版週報", "markdown": "當週分析", "themes": [],
                  "evidence": [{"id": "M-RATES", "label": "十年收益率", "symbol": "TNX", "change": 1,
                                "previous": 3.99, "value": 4.0, "unit": "%", "source_url": "https://example.org/rates"}]}
        self.edition = save_report(report)
        self.other = save_report({**report, "title": "新版週報"})
        self.context = json.dumps({"weekly_report_id": self.edition, "weekly_scope": "archived"})
        self.store.add_message(self.chat, "user", "本週利率變化？", context=self.context)
        self.reply = self.store.add_message(self.chat, "assistant", "十年收益率上升 [M-RATES]。", "model", "test", self.context)

    def save(self, _=None):
        with ResearchStore() as library:
            return save_chat_market_draft(self.store, library, self.chat, self.reply)

    def test_retried_concurrent_save_keeps_one_report_and_preserves_later_edits(self):
        with ThreadPoolExecutor(max_workers=3) as pool:
            drafts = list(pool.map(self.save, range(3)))
        self.assertEqual(len({item["id"] for item in drafts}), 1)
        draft = drafts[0]
        self.assertEqual(draft["metadata"]["chat_origin"]["weekly_report_id"], self.edition)
        self.assertEqual([row["id"] for row in draft["sources"]], [self.edition, "M-RATES"])
        self.assertEqual(draft["as_of"], "2025-04-04")
        with ResearchStore() as library:
            library.save_revision(draft["id"], title="修訂稿", body="已覆核", expected_version=1)
            self.assertEqual(self.save()["body"], "已覆核")
            self.assertEqual(len(library.list_revisions(draft["id"])), 2)
            library.delete_report(draft["id"], expected_version=2)
        self.assertNotEqual(self.save()["id"], draft["id"])

    def test_news_and_experiment_receipts_and_book_revocation(self):
        raw = json.dumps({"experiment_id": "exp-1", "cases": [{"id": "case-A"}]})
        context = draft_message_context(raw, {"news_sources": [{"id": "新聞1", "url": "https://example.org/news",
            "original_published_at": "2025-04-12", "title": "公告", "foo": "unknown"}]})
        message_id = self.store.add_message(self.chat, "assistant", "另一個回答", "model", "test", context)
        with ResearchStore() as library:
            draft = save_chat_market_draft(self.store, library, self.chat, message_id)
            self.assertEqual(draft["metadata"]["chat_origin"]["case_ids"], ["case-A"])
            self.assertEqual(draft["sources"][1]["url"], "https://example.org/news")
            self.assertNotIn("foo", draft["sources"][1])
            mixed = draft_message_context(self.context, {"news_sources": [{"id": "新聞1", "title": "新公告"}]})
            newer = self.store.add_message(self.chat, "assistant", "週報後的新資料", "model", "test", mixed)
            draft = save_chat_market_draft(self.store, library, self.chat, newer)
            self.assertEqual(draft["as_of"], "")
            self.assertEqual(draft["metadata"]["chat_origin"]["weekly_cutoff"], "2025-04-04")
            managed = self.store.add_message(self.chat, "assistant", "[來源管理]", "model", "test", '{"book_chat":{}}')
            with self.assertRaises(ValueError):
                save_chat_market_draft(self.store, library, self.chat, managed)

    def test_reverting_to_archive_only_after_a_supplement_keeps_later_facts_out_of_model_history(self):
        self.store.add_message(self.chat, "user", "檢查最新行情", context=self.context)
        self.store.add_message(self.chat, "assistant", "加入較新事實\n本次新聞來源：", "model", "test",
                               json.dumps({"weekly_report_id": self.edition}))
        self.store.add_message(self.chat, "user", "進一步說明", context=self.context)
        self.store.add_message(self.chat, "assistant", "早期對話可能沿用了較新事實", "model", "test",
                               json.dumps({"weekly_report_id": self.edition}))
        app = AppTest.from_file(str(ROOT / "workbench_app.py"), default_timeout=30)
        app.session_state["workspace"] = "Agent 對話"
        app.session_state["chat_selection"] = self.chat
        app.session_state["ai_api_key"] = "offline-placeholder"
        app.run()
        result = {"text": "封存回答", "provider": "model", "model": "test"}
        with patch("early_winter.workbench.chat_news.complete_chat_with_news", return_value=result) as send:
            app.chat_input(key="chat_prompt").set_value("只依截稿時數據比較").run()
        model_history = send.call_args.args[3]
        self.assertEqual([m["content"] for m in model_history], ["本週利率變化？", "十年收益率上升 [M-RATES]。", "只依截稿時數據比較"])
        self.assertEqual(json.loads(self.store.get_messages(self.chat)[-1]["context"])["weekly_scope"], "archived")

    def test_saved_reply_opens_gallery_editor_and_returns_to_exact_chat_and_week(self):
        app = AppTest.from_file(str(ROOT / "workbench_app.py"), default_timeout=30)
        app.session_state["workspace"] = "Agent 對話"
        app.session_state["chat_selection"] = self.chat
        app.run()
        self.assertFalse(app.exception)
        app.button(key=f"market_draft_{self.reply}").click().run()
        self.assertFalse(app.exception, [e.message for e in app.exception])
        with ResearchStore() as library:
            draft, = library.list_reports()
        self.assertEqual(app.session_state["report_gallery_selected"], draft["id"])
        self.assertTrue(any("本週利率變化" in h.value for h in app.subheader))
        app.button(key="market_draft_open_week").click().run()
        self.assertEqual(app.selectbox(key="weekly_saved_edition").value, self.edition)
        app.session_state["pending_report_display"] = draft["id"]
        app.run()
        app.button(key="market_draft_open_chat").click().run()
        self.assertEqual(app.selectbox(key="chat_selection").value, self.chat)
        self.assertTrue(any(s.value == "舊版週報" for s in app.subheader))
        app.button(key=f"market_draft_{self.reply}").click().run()
        app.button(key="report_gallery_detail_edit").click().run()
        self.assertFalse(app.exception, [e.message for e in app.exception])
        self.assertEqual(app.session_state["research_active_report"], draft["id"])

    def test_grouped_navigation_and_archived_chat_source_keep_the_selected_edition(self):
        app = AppTest.from_file(str(ROOT / "workbench_app.py"), default_timeout=30).run()
        app.radio(key="ew_main_section").set_value("策略與回測").run()
        app.segmented_control(key="ew_leaf").set_value("回撤反查").run()
        self.assertEqual(app.session_state["workspace"], "回撤反查")
        app.button(key="ew_settings_link").click().run()
        self.assertEqual(app.session_state["workspace"], "AI 與研究")
        app.radio(key="ew_main_section").set_value("市場研究").run()
        app.segmented_control(key="ew_market_group").set_value("機會").run()
        self.assertEqual(app.session_state["workspace"], "板塊機會")
        app.segmented_control(key="ew_market_group").set_value("研報").run()
        app.selectbox(key="weekly_saved_edition").set_value(self.edition).run()
        next(b for b in app.button if b.label == "在 Agent 對話追問").click().run()
        self.assertFalse(app.exception, [e.message for e in app.exception])
        self.assertEqual(app.radio(key="ew_main_section").value, "AI 對話")
        self.assertEqual(app.selectbox(key="weekly_chat_report").value, self.edition)
        app.session_state["weekly_chat_sources"] = True
        app.run()
        self.assertTrue(any("https://example.org/rates" in df.value.to_string() for df in app.dataframe))
        app.button(key="weekly_chat_open_edition").click().run()
        self.assertFalse(app.exception, [e.message for e in app.exception])
        self.assertEqual(app.selectbox(key="weekly_saved_edition").value, self.edition)
