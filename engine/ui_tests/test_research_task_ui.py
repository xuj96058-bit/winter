"""Research entry acceptance tests with fake workers and isolated knowledge."""
import copy
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "modules/news")]

from streamlit.testing.v1 import AppTest
from memory_training.knowledge_store import KnowledgeStore


def task_app(database, ready=True, provider="openai", model="gpt-6.1-sol"):
    from memory_training.knowledge_store import KnowledgeStore
    from early_winter.workbench.task_ui import render_research_tasks
    render_research_tasks(KnowledgeStore(database), provider_id=provider, model=model,
                         api_key="test-key-not-a-credential" if ready else "", ready=ready)


class ResearchTaskUITests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="task-ui-", dir=ROOT / "tests")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.path = self.directory / "knowledge.db"
        self.source = KnowledgeStore(self.path).import_source("method.txt",
            "盈利品質需要對照同期間的經營現金流。".encode(), "測試研究方法")
        self.tasks = {}
        self.runner = SimpleNamespace(
            list_tasks=Mock(side_effect=lambda _store: list(copy.deepcopy(self.tasks).values())),
            get_task=Mock(side_effect=lambda _store, identifier: copy.deepcopy(self.tasks[identifier])),
            start_task=Mock(side_effect=self.start),
            cancel_task=Mock(side_effect=self.cancel),
            resume_task=Mock(side_effect=self.resume),
        )
        for patcher in (
            patch("early_winter.workbench.task_ui._runner", return_value=self.runner),
            patch("early_winter.workbench.task_ui.provider_environment_key", return_value=""),
            patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("No network")),
            patch("requests.sessions.Session.request", side_effect=AssertionError("No network")),
            patch("dotenv.load_dotenv", return_value=False),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def seed(self, **changes):
        record = {"id": "task-one", "status": "running", "objective": "檢查盈利與現金流差異",
            "provider": "openai", "model": "gpt-6.1-sol", "source_ids": [self.source["id"]],
            "created_at": "2026-11-09T01:00:00Z", "updated_at": "2026-11-09T01:00:00Z",
            "steps_used": 1, "max_steps": 12, "search_calls": 0, "max_search_calls": 2,
            "search_enabled": False, "resumable": False, "error_code": "", "result": None,
            "events": [{"step": 1, "kind": "tool", "name": "search_knowledge",
                        "status": "completed", "summary": "已找到相關原文", "usage": {}}]}
        record.update(changes)
        self.tasks[record["id"]] = record
        return record

    def start(self, _store, objective, **options):
        record = self.seed(objective=objective, provider=options["provider_id"],
            model=options["model"], source_ids=list(options["source_ids"]),
            search_enabled=options["search_enabled"], max_steps=options["max_steps"],
            max_search_calls=options["max_search_calls"])
        return copy.deepcopy(record)

    def cancel(self, _store, identifier):
        self.tasks[identifier].update(status="paused", resumable=True, error_code="paused")
        return copy.deepcopy(self.tasks[identifier])

    def resume(self, _store, identifier, **_kwargs):
        self.tasks[identifier].update(status="running", resumable=False, error_code="")
        return copy.deepcopy(self.tasks[identifier])

    def app(self, ready=True, selected=None, provider="openai", model="gpt-6.1-sol"):
        app = AppTest.from_function(task_app,
            args=(str(self.path), ready, provider, model), default_timeout=15)
        if selected:
            app.session_state["research_task_selection"] = selected
        app.run()
        self.assertFalse(app.exception, [e.message for e in app.exception])
        return app

    @staticmethod
    def text(app):
        return "\n".join(str(item.value) for kind in (
            "text", "caption", "info", "warning", "success", "error", "markdown", "subheader")
            for item in app.get(kind))

    def test_render_without_key_and_rerun_never_start_paid_work(self):
        app = self.app(ready=False)
        self.assertTrue(app.form_submit_button[0].disabled)
        self.assertFalse(app.checkbox(key="research_task_search_enabled").value)
        self.assertIn("設定 → AI 與研究", self.text(app))
        app.run()
        self.runner.start_task.assert_not_called()
        self.runner.resume_task.assert_not_called()

    def test_submit_preserves_scope_and_creates_exactly_one_task(self):
        app = self.app()
        app.text_area(key="research_task_objective").set_value("核對盈利增長是否有現金流支持")
        app.form_submit_button[0].click().run()
        self.assertFalse(app.exception)
        self.runner.start_task.assert_called_once()
        call = self.runner.start_task.call_args
        self.assertEqual(call.args[1], "核對盈利增長是否有現金流支持")
        self.assertEqual(call.kwargs["source_ids"], [self.source["id"]])
        self.assertFalse(call.kwargs["search_enabled"])
        self.assertEqual(call.kwargs["search_api_key"], "")
        self.assertTrue(call.kwargs["financial_news_enabled"])
        self.assertEqual(call.kwargs["max_search_calls"], 2)
        app.button(key="research_task_refresh").click().run()
        self.runner.start_task.assert_called_once()
        self.assertIn("搜尋知識庫", self.text(app))

    def test_external_search_requires_its_key_and_passes_only_when_enabled(self):
        app = self.app()
        app.checkbox(key="research_task_search_enabled").check().run()
        self.assertTrue(app.form_submit_button[0].disabled)
        app.text_input(key="research_task_search_key").set_value("test-search-key-not-a-credential").run()
        self.assertFalse(app.form_submit_button[0].disabled)
        app.checkbox(key="research_task_include_x").check().run()
        app.text_area(key="research_task_objective").set_value("搜尋公告並核對來源")
        app.form_submit_button[0].click().run()
        self.assertFalse(app.exception)
        call = self.runner.start_task.call_args
        self.assertTrue(call.kwargs["search_enabled"])
        self.assertTrue(call.kwargs["include_x"])
        self.assertEqual(call.kwargs["search_api_key"], "test-search-key-not-a-credential")
        self.assertNotIn("test-search-key-not-a-credential", self.text(app))

    def test_refresh_stop_and_resume_only_invoke_explicit_actions(self):
        self.seed()
        app = self.app(selected="task-one")
        app.button(key="research_task_refresh").click().run()
        self.runner.cancel_task.assert_not_called()
        self.runner.resume_task.assert_not_called()
        app.button(key="research_task_cancel").click().run()
        self.runner.cancel_task.assert_called_once()
        self.assertIn("已停止", self.text(app))
        self.assertFalse(app.button(key="research_task_resume").disabled)
        app.button(key="research_task_resume").click().run()
        self.runner.resume_task.assert_called_once()
        self.assertIn("研究中", self.text(app))
        self.runner.start_task.assert_not_called()

    def test_resume_requires_original_provider_and_model(self):
        self.seed(status="paused", resumable=True)
        app = self.app(selected="task-one", provider="deepseek", model="deepseek-v4-pro")
        self.assertTrue(app.button(key="research_task_resume").disabled)
        self.assertIn("選回這項任務", self.text(app))
        self.runner.resume_task.assert_not_called()

    def test_stale_result_and_objective_are_not_rendered(self):
        self.seed(status="stale", objective="removed-private-objective", error_code="source_changed",
                  result={"title": "removed-private-title", "text": "removed-private-text",
                          "citations": ["K1"], "gaps": []})
        app = self.app(selected="task-one")
        self.assertNotIn("removed-private", self.text(app))
        self.assertNotIn("removed-private", " ".join(app.selectbox(key="research_task_selection").options))
        self.assertIn("來源或理解已變更", self.text(app))
        self.assertFalse(app.get("download_button"))

    def test_finished_draft_and_gaps_are_visible_without_model_calls(self):
        self.seed(status="completed", result={"title": "現金流研究草稿",
            "text": "已取得的原文支持部分分析 [K1]。", "citations": ["K1"],
            "sources": [{"id": "K1", "title": "原始方法", "text": "對照同期間經營現金流。", "kind": "original"}],
            "gaps": ["仍缺下一季度的經營現金流。"]})
        app = self.app(ready=False, selected="task-one")
        self.assertIn("現金流研究草稿", self.text(app))
        self.assertIn("仍缺下一季度", self.text(app))
        self.assertIn("對照同期間經營現金流", self.text(app))
        self.runner.start_task.assert_not_called()
        self.runner.resume_task.assert_not_called()

    def test_existing_chat_and_new_research_mode_share_the_original_page(self):
        env = {"EARLY_WINTER_KNOWLEDGE_DB": str(self.path),
               "EARLY_WINTER_WORKBENCH_DB": str(self.directory / "workbench.sqlite3"),
               "LLM_PROVIDER": "deepseek", "OPENAI_API_KEY": "", "DEEPSEEK_API_KEY": "",
               "XAI_API_KEY": "", "ANTHROPIC_API_KEY": "", "GEMINI_API_KEY": "",
               "OPENROUTER_API_KEY": "", "OPENAI_BASE_URL": ""}
        with patch.dict(os.environ, env), patch("early_winter.workbench.data.list_experiments", return_value=[]):
            app = AppTest.from_file(str(ROOT / "workbench_app.py"), default_timeout=30)
            app.session_state["workspace"] = "Agent 對話"
            app.run()
            self.assertFalse(app.exception)
            self.assertEqual(app.segmented_control(key="agent_conversation_mode").value, "對話")
            self.assertTrue(app.chat_input)
            app.segmented_control(key="agent_conversation_mode").set_value("研究任務").run()
            self.assertFalse(app.exception)
            self.assertTrue(app.text_area(key="research_task_objective"))
            self.runner.start_task.assert_not_called()

    def test_news_receipt_distinguishes_article_time_from_search_acquisition(self):
        self.seed(status="completed", result={"title": "金融新聞研究", "text": "需核對原文 [F1]。",
            "citations": ["F1"], "gaps": [], "sources": [{"id": "F1", "title": "搜尋摘要",
                "text": "合成新聞摘要", "kind": "news_summary", "publication_status": "unknown",
                "published_at": "2026-11-15T10:00:00Z", "retrieved_at": "2026-11-15T10:00:00Z",
                "url": "https://example.com/financial-news"}]})
        app = self.app(ready=False, selected="task-one")
        self.assertIn("原文發布時間未確認；摘要取得", self.text(app))
        self.assertNotIn("發布時間：2026-11-15", self.text(app))
        self.assertIn("https://example.com/financial-news", self.text(app))
        self.runner.start_task.assert_not_called()


if __name__ == "__main__":
    unittest.main()
