"""Regression coverage for adding knowledge pages to the existing workbench.

All mutable storage is temporary. Historical metrics are read from the actual
saved experiment, while dotenv loading and outbound network access are disabled.
"""
import importlib.util
from contextlib import closing
import json
import os
from pathlib import Path
import socket
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch


HAS_UI = all(importlib.util.find_spec(name) is not None for name in ("streamlit", "plotly", "dotenv"))
if HAS_UI:
    import streamlit as st
    from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))
from early_winter.workbench.store import WorkbenchStore
from ui_tests.workbench_navigation import open_page, set_session_key
from memory_training.knowledge_store import KnowledgeStore

PAGES = ["總覽與圖表", "實驗整理", "Agent 對話", "知識庫", "記憶追溯", "識海星圖", "回撤反查"]
ALL_PAGES = PAGES + ["實時新聞", "新聞查詢", "每週市場研報", "板塊機會", "跨新聞研究", "新聞來源", "研究閱讀", "圖表庫", "研究報告", "報告展示", "行情與執行"]
DEFAULT_EXPERIMENT = "runs/stage4-diagnosed-20261025"
FAKE_KEY = "integration-test-only-not-a-real-api-key"


@unittest.skipUnless(HAS_UI, "Optional workbench dependencies are not installed")
class IntegratedWorkbenchUITests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="integrated-ui-", dir=ROOT / "tests")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.workbench_db = self.directory / "workbench.sqlite3"
        self.knowledge_db = self.directory / "knowledge.sqlite3"
        self.start_patch(patch.dict(os.environ, {
            "EARLY_WINTER_WORKBENCH_DB": str(self.workbench_db),
            "EARLY_WINTER_WEEKLY_DB": str(self.directory / "weekly.sqlite3"),
            "EARLY_WINTER_KNOWLEDGE_DB": str(self.knowledge_db),
            "EARLY_WINTER_RESEARCH_DB": str(self.directory / "research.sqlite3"),
            "LLM_PROVIDER": "deepseek", "OPENAI_API_KEY": "", "DEEPSEEK_API_KEY": "",
            "XAI_API_KEY": "", "ANTHROPIC_API_KEY": "", "GEMINI_API_KEY": "",
            "OPENROUTER_API_KEY": "", "OPENAI_BASE_URL": "",
        }))
        self.start_patch(patch("dotenv.load_dotenv", return_value=False))
        # News defaults are module constants; patch every imported consumer so
        # route tests never create or reuse the user's own article/report stores.
        import importlib
        sys.path.insert(0, str(ROOT / "modules/news"))
        for module_name, filename in (("news_store", "news.sqlite3"),
                                      ("research_store", "reports.sqlite3"),
                                      ("chartbook", "charts.sqlite3"),
                                      ("telegram_source", "telegram.sqlite3")):
            module = importlib.import_module("early_winter_news." + module_name)
            if hasattr(module, "DEFAULT_DB_PATH"):
                self.start_patch(patch.object(module, "DEFAULT_DB_PATH", self.directory / filename))
        self.complete_chat = self.start_patch(patch(
            "early_winter.workbench.chat.complete_chat", return_value={
                "text": "整合測試回覆：保留原實驗依據，下一步再驗證。",
                "provider": "deepseek", "model": "deepseek-v4-pro", "usage": {},
            }))
        self.external_network_attempts = []
        original_connect = socket.socket.connect

        def local_only_connect(sock, address):
            # AppTest's local runtime may use loopback; external services are forbidden.
            if isinstance(address, tuple) and address[0] in ("localhost", "127.0.0.1", "::1"):
                return original_connect(sock, address)
            self.external_network_attempts.append(address)
            raise AssertionError("UI tests must not access external services")

        self.start_patch(patch("socket.socket.connect", new=local_only_connect))
        st.cache_data.clear()
        st.cache_resource.clear()
        self.addCleanup(st.cache_data.clear)
        self.addCleanup(st.cache_resource.clear)

    def start_patch(self, patcher):
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def app(self, page=PAGES[0]):
        app = AppTest.from_file(str(ROOT / "workbench_app.py"), default_timeout=30)
        app.session_state["workspace"] = page
        app.run()
        self.assert_clean(app)
        return app

    def assert_clean(self, app):
        self.assertFalse(app.exception, [item.message for item in app.exception])
        self.assertFalse(app.error, [item.value for item in app.error])
        self.assertEqual(self.external_network_attempts, [])

    def navigate(self, app, page):
        open_page(app, page)
        self.assert_clean(app)
        from early_winter.workbench.navigation import LOCATIONS
        self.assertIn(LOCATIONS[page][0], [title.value for title in app.title])

    def by_label(self, widgets, label):
        matches = [widget for widget in widgets if widget.label == label]
        self.assertEqual(len(matches), 1, f"Expected one widget labelled {label!r}")
        return matches[0]

    @staticmethod
    def rendered_text(app):
        groups = (app.markdown, app.text, app.caption, app.info, app.success, app.warning, app.subheader)
        return "\n".join(str(element.value) for group in groups for element in group)

    def assert_original_metrics(self, app):
        values = {metric.label: metric.value for metric in app.metric}
        self.assertEqual(values["累計收益"], "53.25%")
        self.assertEqual(values["Sharpe"], "1.7261")
        self.assertEqual(values["最大回撤"], "-7.81%")
        self.assertEqual(values["最長低於前高"], "170 日")
        self.assertGreaterEqual(len(app.get("plotly_chart")), 3)

    def test_all_research_pages_return_to_original_saved_metrics(self):
        app = self.app()
        self.assertEqual(app.radio(key="ew_main_section").options, ["市場研究", "AI 對話", "策略與回測", "行情與執行", "知識庫"])
        self.assertEqual(app.selectbox(key="experiment").value, DEFAULT_EXPERIMENT)
        self.assert_original_metrics(app)
        for page in PAGES[1:]:
            with self.subTest(page=page):
                self.navigate(app, page)
                self.assertEqual(app.session_state["experiment"], DEFAULT_EXPERIMENT)
        self.navigate(app, "總覽與圖表")
        self.assert_original_metrics(app)
        self.complete_chat.assert_not_called()

    def test_all_integrated_routes_are_reachable_without_external_calls(self):
        app = self.app()
        for page in ALL_PAGES:
            with self.subTest(page=page):
                self.navigate(app, page)
        self.navigate(app, "總覽與圖表")
        self.assert_original_metrics(app)
        self.complete_chat.assert_not_called()

    def test_overview_shortcuts_keep_real_routes_and_session_settings(self):
        app = self.app()
        set_session_key(app, FAKE_KEY)
        for label, destination in (("開啟研究對話", "Agent 對話"),
                                   ("閱讀市場消息", "實時新聞"),
                                   ("繼續書籍學習", "知識庫"),
                                   ("準備行情與回測", "行情與執行")):
            with self.subTest(destination=destination):
                self.by_label(app.button, label).click().run()
                self.assert_clean(app)
                self.assertEqual(app.session_state["workspace"], destination)
                self.assertEqual(app.session_state["ai_api_key"], FAKE_KEY)
                self.navigate(app, "總覽與圖表")
                self.assert_original_metrics(app)
        self.complete_chat.assert_not_called()

    def test_empty_overview_keeps_workspaces_and_does_not_invent_metrics(self):
        self.start_patch(patch("early_winter.workbench.data.list_experiments", return_value=[]))
        app = self.app()
        self.assertFalse(app.metric)
        self.assertIn("開始你的第一份研究", self.rendered_text(app))
        self.by_label(app.button, "閱讀市場消息").click().run()
        self.assert_clean(app)
        self.assertEqual(app.session_state["workspace"], "實時新聞")
        self.complete_chat.assert_not_called()

    def test_library_annotations_survive_visiting_all_knowledge_pages(self):
        app = self.app("實驗整理")
        self.by_label(app.checkbox, "加入收藏").check()
        self.by_label(app.selectbox, "研究狀態").select("待驗證")
        self.by_label(app.text_input, "標籤").set_value("整合保留, 回撤")
        self.by_label(app.text_area, "研究筆記").set_value("新增知識頁後仍保留這段既有研究筆記。")
        self.by_label(app.button, "儲存整理").click().run()
        self.assert_clean(app)
        original = WorkbenchStore(self.workbench_db).get_annotation(DEFAULT_EXPERIMENT)
        for page in PAGES[3:]:
            self.navigate(app, page)
        self.navigate(app, "實驗整理")
        self.assertEqual(WorkbenchStore(self.workbench_db).get_annotation(DEFAULT_EXPERIMENT), original)
        self.assertTrue(self.by_label(app.checkbox, "加入收藏").value)
        self.assertEqual(self.by_label(app.selectbox, "研究狀態").value, "待驗證")
        self.assertEqual(self.by_label(app.text_area, "研究筆記").value, original["note"])
        app.checkbox(key="library_favorite").check().run()
        app.text_input(key="library_search").set_value("整合保留").run()
        self.assert_clean(app)
        self.assertEqual(app.selectbox(key="library_editing").value, DEFAULT_EXPERIMENT)
        self.assertEqual(len(app.selectbox(key="library_editing").options), 1)
        self.complete_chat.assert_not_called()

    def test_original_chat_and_provider_settings_survive_knowledge_navigation(self):
        app = self.app("Agent 對話")
        set_session_key(app, FAKE_KEY)
        app.multiselect(key=f"context-cases-{DEFAULT_EXPERIMENT}").set_value(["primary", "fixed_half"]).run()
        app.chat_input[0].set_value("比較原來兩個策略的回撤。").run()
        self.assert_clean(app)
        store = WorkbenchStore(self.workbench_db)
        chat_id = store.list_chats()[0]["id"]
        original = store.get_messages(chat_id)
        context = json.loads(self.complete_chat.call_args.args[4])
        self.assertEqual(context["experiment_id"], DEFAULT_EXPERIMENT)
        for page in PAGES[3:]:
            self.navigate(app, page)
            self.assertEqual(app.session_state["ai_api_key"], FAKE_KEY)
            self.assertEqual(app.session_state["ai_provider"], "deepseek")
        self.navigate(app, "Agent 對話")
        self.assertEqual(store.get_messages(chat_id), original)
        app.selectbox(key="chat_selection").select(chat_id).run()
        self.assert_clean(app)
        self.assertIn(original[0]["content"], self.rendered_text(app))
        self.assertIn(original[1]["content"], self.rendered_text(app))
        app.chat_input[0].set_value("延續剛才的討論。").run()
        self.assert_clean(app)
        self.assertEqual(self.complete_chat.call_count, 2)
        messages = self.complete_chat.call_args.args[3]
        self.assertEqual([message["role"] for message in messages], ["user", "assistant", "user"])
        self.assertEqual(len(store.get_messages(chat_id)), 4)
        self.assertNotIn(FAKE_KEY.encode(), self.workbench_db.read_bytes())
        self.assertNotIn(FAKE_KEY.encode(), self.knowledge_db.read_bytes())

    def test_knowledge_environment_override_is_separate_from_annotations_and_other_sessions(self):
        source = KnowledgeStore(self.knowledge_db).import_source(
            "isolated.txt", "這是隔離資料庫裡的測試經驗。".encode(), title="隔離來源甲", kind="experience")
        workbench = WorkbenchStore(self.workbench_db)
        workbench.save_annotation(DEFAULT_EXPERIMENT, note="既有整理獨立保存")
        app = self.app("知識庫")
        self.assertIn("隔離來源甲", self.rendered_text(app))
        with closing(sqlite3.connect(self.workbench_db)) as db:
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertNotIn("knowledge_sources", tables)
        with closing(sqlite3.connect(self.knowledge_db)) as db:
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertNotIn("annotations", tables)
        second_path = self.directory / "other-knowledge.sqlite3"
        with patch.dict(os.environ, {"EARLY_WINTER_KNOWLEDGE_DB": str(second_path)}):
            other_app = self.app("知識庫")
            self.assertTrue(second_path.exists())
            self.assertNotIn("隔離來源甲", self.rendered_text(other_app))
            self.assertEqual(KnowledgeStore(second_path).list_sources(), [])
        self.assertEqual(KnowledgeStore(self.knowledge_db).source_detail(source["id"])["source"]["status"], "ready")
        self.assertEqual(workbench.get_annotation(DEFAULT_EXPERIMENT)["note"], "既有整理獨立保存")
        self.complete_chat.assert_not_called()

    def test_new_pages_remain_available_without_any_experiment_catalog(self):
        with patch("early_winter.workbench.data.list_experiments", return_value=[]), \
             patch("memory_training.experiment_catalog.ExperimentCatalog.list_experiments", return_value=[]):
            app = self.app("知識庫")
            self.assertEqual(app.radio(key="ew_main_section").options, ["市場研究", "AI 對話", "策略與回測", "行情與執行", "知識庫"])
            self.assertTrue(self.knowledge_db.exists())
            self.assertFalse(app.metric)
            app.button(key="ew_add_source").click().run()
            self.assert_clean(app)
            self.assertTrue(app.get("file_uploader") or app.text_area)
            self.navigate(app, "記憶追溯")
            self.navigate(app, "識海星圖")
            self.navigate(app, "回撤反查")
            self.assertTrue(app.info)
            self.navigate(app, "實驗整理")
            app.segmented_control(key="library_view").set_value("策略").run()
            self.assert_clean(app)
            self.assertEqual(app.segmented_control(key="strategy-kind").value, "全部")
            self.assertTrue(any(button.label == "從書籍開始研究" for button in app.button))
            self.navigate(app, "總覽與圖表")
            self.assertTrue(any("沒有已保存的實驗" in item.value for item in app.info))
            self.assertTrue(any("runs/" in item.value for item in app.info))
        self.complete_chat.assert_not_called()


if __name__ == "__main__":
    unittest.main()
