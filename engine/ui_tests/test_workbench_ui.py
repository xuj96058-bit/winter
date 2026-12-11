"""Headless UI integration using real read-only research artifacts and fake keys.

The workbench dependencies are optional for the core backtest installation.
Every test isolates local storage, disables .env loading, and intercepts the
network-facing chat function before exercising any interface action.
"""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

HAS_UI = all(importlib.util.find_spec(name) is not None for name in ("streamlit", "plotly", "dotenv"))
if HAS_UI:
    from streamlit.testing.v1 import AppTest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from early_winter.workbench.store import WorkbenchStore
from ui_tests.workbench_navigation import open_page, set_session_key


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_EXPERIMENT = "runs/stage4-diagnosed-20261025"
FAKE_KEY = "ui-test-only-never-a-real-key-7f31"


@unittest.skipUnless(HAS_UI, "Optional workbench dependencies are not installed")
class WorkbenchUITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="workbench-ui-", dir=ROOT / "tests")
        self.addCleanup(self.temp.cleanup)
        self.db_path = Path(self.temp.name) / "ui.sqlite3"
        self.environment = patch.dict(os.environ, {
            "EARLY_WINTER_WEEKLY_DB": str(Path(self.temp.name) / "weekly.sqlite3"),
            "EARLY_WINTER_WORKBENCH_DB": str(self.db_path), "LLM_PROVIDER": "deepseek",
            "EARLY_WINTER_KNOWLEDGE_DB": str(Path(self.temp.name) / "knowledge.db"),
            "OPENAI_API_KEY": "", "DEEPSEEK_API_KEY": "", "XAI_API_KEY": "",
            "ANTHROPIC_API_KEY": "", "GEMINI_API_KEY": "", "OPENROUTER_API_KEY": "",
            "OPENAI_BASE_URL": "",
        })
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.dotenv = patch("dotenv.load_dotenv", return_value=False)
        self.dotenv.start()
        self.addCleanup(self.dotenv.stop)
        self.api = patch("early_winter.workbench.chat.complete_chat", return_value={
            "text": "主方案回撤較小，但累計收益稍低；這仍是歷史研究結果。",
            "provider": "deepseek", "model": "deepseek-v4-pro", "usage": {"total_tokens": 120},
        })
        self.complete_chat = self.api.start()
        self.addCleanup(self.api.stop)

    def app(self):
        app = AppTest.from_file(str(ROOT / "workbench_app.py"), default_timeout=30)
        app.run()
        self.assert_clean(app)
        return app

    def assert_clean(self, app):
        self.assertFalse(app.exception, [e.message for e in app.exception])

    def by_label(self, widgets, label):
        matches = [widget for widget in widgets if widget.label == label]
        self.assertEqual(len(matches), 1, f"Expected exactly one widget labelled {label!r}")
        return matches[0]

    def navigate(self, app, page):
        open_page(app, page)
        self.assert_clean(app)

    def test_default_market_and_strategy_dashboard_use_saved_data(self):
        app = self.app()
        self.assertEqual(app.session_state["workspace"], "每週市場研報")
        self.navigate(app, "總覽與圖表")
        self.assertEqual(app.selectbox(key="experiment").value, DEFAULT_EXPERIMENT)
        metrics = {metric.label: metric.value for metric in app.metric}
        self.assertEqual(metrics["累計收益"], "53.25%")
        self.assertEqual(metrics["Sharpe"], "1.7261")
        self.assertEqual(metrics["最大回撤"], "-7.81%")
        self.assertEqual(metrics["最長低於前高"], "170 日")
        self.assertGreaterEqual(len(app.get("plotly_chart")), 3)
        self.assertTrue(any("累計收益 %" in table.value.columns for table in app.dataframe))
        self.complete_chat.assert_not_called()

    def test_switching_provider_clears_entered_key_and_resets_model(self):
        WorkbenchStore(self.db_path)
        app = self.app()
        self.navigate(app, "AI 與研究")
        app.text_input(key="ai_api_key").set_value(FAKE_KEY).run()
        self.assertEqual(app.session_state["ai_api_key"], FAKE_KEY)
        app.selectbox(key="ai_provider").select("openrouter").run()
        self.assert_clean(app)
        self.assertEqual(app.text_input(key="ai_api_key").value, "")
        self.assertEqual(app.selectbox(key="ai_model").value, "deepseek/deepseek-v4-pro")
        self.assertEqual(app.session_state["ai_custom_model"], "")
        self.assertNotIn(FAKE_KEY.encode(), self.db_path.read_bytes())
        self.complete_chat.assert_not_called()

    def test_custom_invalid_model_disables_chat_without_request(self):
        app = self.app()
        self.navigate(app, "AI 與研究")
        app.text_input(key="ai_api_key").set_value(FAKE_KEY).run()
        app.selectbox(key="ai_model").select("自訂模型 ID").run()
        app.text_input(key="ai_custom_model").set_value("https://untrusted.example/model").run()
        self.assert_clean(app)
        self.assertTrue(any("有效模型 ID" in item.value for item in app.info))
        self.navigate(app, "Agent 對話")
        self.assertTrue(app.chat_input[0].disabled)
        self.navigate(app, "AI 與研究")
        app.text_input(key="ai_custom_model").set_value("deepseek-custom-model").run()
        self.navigate(app, "Agent 對話")
        self.assertFalse(app.chat_input[0].disabled)
        self.complete_chat.assert_not_called()

    def test_library_annotation_persists_and_filters(self):
        app = self.app()
        self.navigate(app, "實驗整理")
        self.by_label(app.checkbox, "加入收藏").check()
        self.by_label(app.selectbox, "研究狀態").select("待驗證")
        self.by_label(app.text_input, "標籤").set_value("風控, UI測試")
        self.by_label(app.text_area, "研究筆記").set_value("下次用未見資料核對回撤改善。")
        self.by_label(app.button, "儲存整理").click().run()
        self.assert_clean(app)
        saved = WorkbenchStore(self.db_path).get_annotation(DEFAULT_EXPERIMENT)
        self.assertTrue(saved["favorite"])
        self.assertEqual(saved["status"], "待驗證")
        self.assertEqual(saved["tags"], ["風控", "UI測試"])
        self.assertEqual(saved["note"], "下次用未見資料核對回撤改善。")
        app.checkbox(key="library_favorite").check().run()
        self.assert_clean(app)
        self.assertEqual(len(app.selectbox(key="library_editing").options), 1)
        app.text_input(key="library_search").set_value("UI測試").run()
        self.assertEqual(app.selectbox(key="library_editing").value, DEFAULT_EXPERIMENT)
        self.complete_chat.assert_not_called()

    def test_chat_sends_selected_evidence_and_persists_multiturn_without_key(self):
        app = self.app()
        self.navigate(app, "Agent 對話")
        set_session_key(app, FAKE_KEY)
        app.multiselect(key=f"context-cases-{DEFAULT_EXPERIMENT}").set_value(["primary", "fixed_half"]).run()
        app.chat_input[0].set_value("比較這兩個方案的回撤").run()
        self.assert_clean(app)
        self.assertEqual(self.complete_chat.call_count, 1)
        provider, model, key, messages, context = self.complete_chat.call_args.args
        self.assertEqual((provider, model, key), ("deepseek", "deepseek-v4-pro", FAKE_KEY))
        self.assertEqual(messages, [{"role": "user", "content": "比較這兩個方案的回撤"}])
        evidence = json.loads(context)
        self.assertEqual(evidence["experiment_id"], DEFAULT_EXPERIMENT)
        serialized = json.dumps(evidence, ensure_ascii=False)
        self.assertIn("primary", serialized)
        self.assertIn("fixed_half", serialized)
        self.assertNotIn(FAKE_KEY, serialized)
        store = WorkbenchStore(self.db_path)
        sessions = store.list_chats()
        self.assertEqual(len(sessions), 1)
        session_id = sessions[0]["id"]
        persisted = store.get_messages(session_id)
        self.assertEqual([m["role"] for m in persisted], ["user", "assistant"])
        self.assertEqual(persisted[1]["context"], context)
        self.assertEqual(app.selectbox(key="chat_selection").value, session_id)
        self.assertNotIn(FAKE_KEY.encode(), self.db_path.read_bytes())
        for rendered in app.get("json"):
            self.assertNotIn(FAKE_KEY, str(rendered.value))
        app.chat_input[0].set_value("再整理下一步驗證計畫").run()
        self.assert_clean(app)
        self.assertEqual(self.complete_chat.call_count, 2)
        recent = self.complete_chat.call_args.args[3]
        self.assertEqual([m["role"] for m in recent], ["user", "assistant", "user"])
        self.assertEqual(recent[-1]["content"], "再整理下一步驗證計畫")
        self.assertEqual(len(store.get_messages(session_id)), 4)
        self.assertNotIn(FAKE_KEY.encode(), self.db_path.read_bytes())


if __name__ == "__main__":
    unittest.main()
