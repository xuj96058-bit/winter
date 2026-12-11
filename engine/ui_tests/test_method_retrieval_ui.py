"""No-key previews exercise real retrieval and never invoke a model."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "modules" / "news")]
from memory_training.knowledge_store import KnowledgeStore
from streamlit.testing.v1 import AppTest


def news_preview_app(knowledge_path, source_id, news_path):
    from memory_training.knowledge_store import KnowledgeStore
    from early_winter.workbench.news_knowledge import NewsKnowledgeBridge
    from early_winter_news.event_ui import render_news_analysis_tab
    bridge = NewsKnowledgeBridge(KnowledgeStore(knowledge_path), [source_id])
    render_news_analysis_tab(provider="deepseek", model="deepseek-test", api_key="",
        analysis_available=False, db_path=news_path, knowledge_bridge=bridge)


def chat_preview_app(knowledge_path, source_id):
    from memory_training.knowledge_store import KnowledgeStore
    from early_winter.workbench.retrieval_preview import render_retrieval_preview
    render_retrieval_preview(KnowledgeStore(knowledge_path), [source_id])


class MethodRetrievalUITests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.path = self.folder / "knowledge.db"
        knowledge = KnowledgeStore(self.path)
        self.source = knowledge.import_source("method.txt",
            "盈利品質檢查：對照經營現金流與一次性損益，使用相同報告期間。".encode(), "合成金融方法")
        for patcher in (
            patch("dotenv.load_dotenv", return_value=False),
            patch("early_winter_news.event_ui.analyze_event", side_effect=AssertionError("No paid work")),
            patch("early_winter.workbench.chat.complete_chat", side_effect=AssertionError("No paid work")),
            patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("No network")),
            patch("requests.sessions.Session.request", side_effect=AssertionError("No network")),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def text(self, app):
        return "\n".join(str(item.value) for kind in ("text", "caption", "info", "warning") for item in app.get(kind))

    def test_news_preview_without_key_returns_actual_original_and_disables_paid_action(self):
        app = AppTest.from_function(news_preview_app,
            args=(str(self.path), self.source["id"], str(self.folder / "news.db")), default_timeout=15).run()
        self.assertFalse(app.exception)
        self.assertTrue(app.button(key="event_analyze").disabled)
        self.assertFalse(app.checkbox(key="event_save_daily").value)
        app.text_area(key="event_news_text").set_value("公司盈利改善，應如何檢查現金流？").run()
        app.button(key="event_preview_methods").click().run()
        self.assertFalse(app.exception)
        self.assertIn("盈利品質檢查", self.text(app))
        self.assertIn("合成金融方法", self.text(app))

    def test_chat_preview_without_key_uses_real_memory_ids(self):
        app = AppTest.from_function(chat_preview_app, args=(str(self.path), self.source["id"]), default_timeout=15).run()
        app.text_input(key="chat_retrieval_question").set_value("盈利品質與現金流").run()
        app.button(key="chat_retrieval_preview").click().run()
        self.assertFalse(app.exception)
        self.assertIn("[記憶 #", self.text(app))
        self.assertIn("盈利品質檢查", self.text(app))


if __name__ == "__main__":
    unittest.main()
