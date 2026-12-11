"""Evidence notices survive the real chat/save/render path; no external calls."""
from pathlib import Path
import json
import os
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]
import streamlit as st
from streamlit.testing.v1 import AppTest
from early_winter.workbench.store import WorkbenchStore
from memory_training.knowledge_store import KnowledgeStore


class EvidenceChatUITests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="evidence-ui-", dir=ROOT / "tests")
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.knowledge_db = self.folder / "knowledge.db"
        self.workbench_db = self.folder / "workbench.db"
        self.knowledge = KnowledgeStore(self.knowledge_db)
        self.workbench = WorkbenchStore(self.workbench_db)
        self.source = self.knowledge.import_source("synthetic.txt",
            "Cash flow should be compared with earnings for the same period.".encode(), "Synthetic evidence")
        self.memory = self.knowledge.source_detail(self.source["id"])["memories"][0]
        self.response = f"Cash flow and earnings need the same comparison period. [記憶 #{self.memory['id']}]"
        self.start_patch(patch.dict(os.environ, {
            "EARLY_WINTER_WORKBENCH_DB": str(self.workbench_db),
            "EARLY_WINTER_KNOWLEDGE_DB": str(self.knowledge_db),
            "EARLY_WINTER_RETRIEVAL_MODE": "bm25", "LLM_PROVIDER": "deepseek",
            "OPENAI_API_KEY": "", "DEEPSEEK_API_KEY": "", "XAI_API_KEY": "", "ANTHROPIC_API_KEY": "",
            "GEMINI_API_KEY": "", "OPENROUTER_API_KEY": "", "OPENAI_BASE_URL": "",
        }))
        self.start_patch(patch("dotenv.load_dotenv", return_value=False))
        self.start_patch(patch("early_winter.workbench.data.list_experiments", return_value=[]))
        self.start_patch(patch("memory_training.experiment_catalog.ExperimentCatalog.list_experiments", return_value=[]))
        self.start_patch(patch("early_winter.workbench.book_learning.get_learning", return_value=None))
        self.start_patch(patch("early_winter.workbench.knowledge_vectors.vector_search",
                               side_effect=AssertionError("UI tests must not open a vector index")))
        self.send = self.start_patch(patch("early_winter.workbench.chat._post_json", side_effect=self.completion))
        original_connect = socket.socket.connect

        def local_only(sock, address):
            if isinstance(address, tuple) and address[0] in ("localhost", "127.0.0.1", "::1"):
                return original_connect(sock, address)
            raise AssertionError("UI tests must not connect to external services")

        self.start_patch(patch("socket.socket.connect", new=local_only))
        st.cache_data.clear()
        st.cache_resource.clear()
        self.addCleanup(st.cache_data.clear)
        self.addCleanup(st.cache_resource.clear)

    def start_patch(self, patcher):
        result = patcher.start()
        self.addCleanup(patcher.stop)
        return result

    def completion(self, *args, **kwargs):
        return {"choices": [{"finish_reason": "stop", "message": {"content": self.response}}],
                "usage": {"prompt_tokens": 50, "completion_tokens": 15, "total_tokens": 65}}

    def app(self):
        app = AppTest.from_file(str(ROOT / "workbench_app.py"), default_timeout=30)
        app.session_state["workspace"] = "Agent 對話"
        app.session_state["ai_api_key"] = "synthetic-evidence-ui-key-never-valid"
        app.session_state["chat_book_id"] = self.source["id"]
        app.session_state["ew_memory_book_id"] = self.source["id"]
        app.session_state["chat_retrieval_mode"] = "bm25"
        app.run()
        self.clean(app)
        return app

    def clean(self, app):
        self.assertFalse(app.exception, [row.message for row in app.exception])
        self.assertFalse(app.error, [row.value for row in app.error])

    @staticmethod
    def text(app):
        return "\n".join(str(row.value) for group in (app.markdown, app.caption, app.info, app.text, app.warning)
                         for row in group)

    def ask(self, app, question="Compare operating cash flow and earnings."):
        app.chat_input[0].set_value(question).run()
        self.clean(app)

    def test_supported_label_is_relevance_not_verified_conclusion(self):
        app = self.app()
        self.ask(app, "Compare cash flow and earnings.")
        self.send.assert_called_once()
        self.assertIn("找到相關證據，仍需核對結論", self.text(app))
        self.assertIn("不表示結論已獲原文語義支持", self.text(app))
        self.assertNotIn("結論已獲證實", self.text(app))
        chat_id = self.workbench.list_chats()[0]["id"]
        self.assertNotIn("evidence_assessment", json.dumps(self.workbench.get_messages(chat_id)))

    def test_partial_evidence_displays_missing_topic(self):
        app = self.app()
        self.ask(app, "Compare cash flow and credit spreads.")
        self.assertIn("目前資料只能支持部分問題", self.text(app))
        self.assertIn("部分問題主題未在交付文字中找到", self.text(app))
        self.assertIn(self.response, self.text(app))

    def test_empty_retrieval_returns_local_gap_without_faking_connection_success(self):
        app = self.app()
        self.ask(app, "火山島珊瑚礁的物種分類有哪些？")
        self.send.assert_not_called()
        text = self.text(app)
        self.assertIn("不代表整個知識庫都沒有答案", text)
        self.assertIn("目前交付的資料不足以直接回答", text)
        self.assertNotIn("最近請求成功", text)
        self.assertNotIn("ai_verified_connection", app.session_state)

    def test_invalid_marked_quote_warning_is_shown_after_managed_save(self):
        self.response = f"原文：「Cash flow guarantees profits forever.」[記憶 #{self.memory['id']}]"
        app = self.app()
        self.ask(app, "Compare cash flow and earnings.")
        self.assertIn(self.response, self.text(app))
        self.assertTrue(any("引文" in item.value and "核對" in item.value for item in app.warning))
        self.assertNotIn("引用形式已核對", self.text(app))

    def test_missing_citations_produce_a_warning_without_hiding_answer(self):
        self.response = "Cash flow and earnings need the same comparison period."
        app = self.app()
        self.ask(app, "Compare cash flow and earnings.")
        self.assertIn(self.response, self.text(app))
        self.assertTrue(any("引用" in item.value for item in app.warning))
        self.assertNotIn("引用形式已核對", self.text(app))

    def test_revocation_hides_prior_answer_assessment_and_quote_warning(self):
        self.response = f"原文：「Cash flow guarantees profits forever.」[記憶 #{self.memory['id']}]"
        app = self.app()
        self.ask(app, "Compare cash flow and earnings.")
        self.assertIn("證據檢查：", self.text(app))
        self.assertTrue(app.warning)
        self.knowledge.update_memory(self.memory["id"], "New passage about a separate subject.", expected_revision=1)
        app.run()
        self.clean(app)
        self.assertIn("舊內容已失效", self.text(app))
        self.assertNotIn(self.response, self.text(app))
        self.assertNotIn("證據檢查：", self.text(app))
        self.assertFalse(any("引文" in item.value for item in app.warning))


if __name__ == "__main__":
    unittest.main()
