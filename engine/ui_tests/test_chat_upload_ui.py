"""Exercise direct document submission, citations and conversation scope offline."""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import streamlit as st
from streamlit.proto.ChatInput_pb2 import ChatInput
from streamlit.proto.Common_pb2 import FileURLs
from streamlit.runtime.uploaded_file_manager import UploadedFile, UploadedFileRec
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "modules/news")]
from early_winter.workbench import knowledge_vectors
from early_winter.workbench.store import WorkbenchStore
from memory_training.knowledge_store import KnowledgeStore


class ChatUploadUITests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        knowledge_path, workbench_path = folder / "knowledge.db", folder / "chat.db"
        self.knowledge = KnowledgeStore(knowledge_path)
        self.workbench = WorkbenchStore(workbench_path)
        self.enterContext(patch.dict(os.environ, {
            "EARLY_WINTER_KNOWLEDGE_DB": str(knowledge_path),
            "EARLY_WINTER_WORKBENCH_DB": str(workbench_path),
            "EARLY_WINTER_WEEKLY_DB": str(folder / "weekly.db"),
            "EARLY_WINTER_SECTOR_DB": str(folder / "sector.db"),
            "NEWS_DATA_DIR": str(folder / "news"),
            "EARLY_WINTER_MANAGED_WEEKLY": "1",
        }))
        self.enterContext(patch.object(knowledge_vectors, "RAG_ROOT", folder / "rag"))
        self.enterContext(patch("dotenv.load_dotenv", return_value=False))
        self.enterContext(patch("early_winter.workbench.data.list_experiments", return_value=[]))
        self.enterContext(patch("requests.sessions.Session.request", side_effect=AssertionError("network")))
        self.enterContext(patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("network")))
        self.model = self.enterContext(patch("early_winter.workbench.chat.complete_chat", side_effect=self.answer))
        st.cache_data.clear()
        self.addCleanup(st.cache_data.clear)

    @staticmethod
    def answer(provider, model, key, messages, context, **kwargs):
        evidence = (json.loads(context) if context else {}).get("book_knowledge", {})
        citations = " ".join(f"[記憶 #{item['memory_id']}]" for item in evidence.get("memories", []))
        return {"text": "合成文件解讀 " + citations, "model": model, "provider": provider}

    def app(self, chat_id="new"):
        app = AppTest.from_file(str(ROOT / "workbench_app.py"), default_timeout=30)
        app.session_state["workspace"] = "Agent 對話"
        app.session_state["chat_selection"] = chat_id
        app.session_state["ai_api_key"] = "offline-placeholder"
        app.session_state["chat_financial_news_enabled"] = False
        app.session_state["chat_investment_tracking"] = False
        app.run()
        self.assertFalse(app.exception)
        return app

    def submit(self, app, prompt, *files):
        widget = app.chat_input[0]
        self.assertEqual(widget.proto.accept_file, ChatInput.MULTIPLE)
        # AppTest accepts only text in ChatInput.set_value. Supply the uploaded
        # bytes where Streamlit would retrieve them from the browser's session.
        uploads = [
            UploadedFile(UploadedFileRec(str(index), name, "application/octet-stream", data), FileURLs())
            for index, (name, data) in enumerate(files)
        ]
        with patch("streamlit.elements.widgets.chat._pop_upload_files", return_value=uploads):
            widget.set_value(prompt).run()
        self.assertFalse(app.exception, [row.message for row in app.exception])

    def last_evidence(self):
        context = self.model.call_args.args[4]
        return (json.loads(context) if context else {}).get("book_knowledge", {})

    def test_two_files_and_question_use_both_sources_followup_reopens_and_new_chat_clears(self):
        app = self.app()
        alpha = "甲文件說明驗收門檻為三次。"
        beta = "乙文件說明驗收門檻為七次。"
        prompt = "比較這兩份文件的驗收門檻，並引用原文。"
        self.submit(app, prompt, ("甲文件.txt", alpha.encode()), ("乙文件.md", beta.encode()))
        self.model.assert_called_once()
        self.assertEqual(self.model.call_args.args[3][-1]["content"], prompt)
        evidence = self.last_evidence()
        ids = {row["id"] for row in self.knowledge.list_sources()}
        self.assertEqual(len(ids), 2)
        self.assertEqual({book["source_id"] for book in evidence["books"]}, ids)
        self.assertEqual({item["text"] for item in evidence["memories"]}, {alpha, beta})
        chat, = self.workbench.list_chats()
        messages = self.workbench.get_messages(chat["id"])
        self.assertEqual([row["role"] for row in messages], ["user", "assistant"])
        for item in evidence["memories"]:
            self.assertTrue(app.button(key=f"chat-source-{messages[-1]['id']}-{item['memory_id']}"))

        reopened = self.app(chat["id"])
        self.submit(reopened, "再解釋兩份文件的驗收條件。")
        self.assertEqual({book["source_id"] for book in self.last_evidence()["books"]}, ids)
        removed = next(row for row in self.knowledge.list_sources() if row["filename"] == "乙文件.md")
        reopened.button(key=f"ew_unlink_{chat['id']}_{removed['id']}").click().run()
        self.submit(reopened, "請說明保留的甲文件有哪些驗收條件。")
        self.assertEqual({book["source_id"] for book in self.last_evidence()["books"]}, ids - {removed["id"]})
        self.assertNotIn(prompt, [msg["content"] for msg in self.model.call_args.args[3]])
        next(button for button in reopened.button if button.label == "新對話").click().run()
        self.submit(reopened, "請解釋什麼是備忘錄。")
        self.assertEqual(self.last_evidence(), {})
        self.assertEqual(self.model.call_count, 4)

    def test_file_only_starts_reading_and_rerun_does_not_resubmit(self):
        app = self.app()
        text = "這份文件定義量測儀器的驗收指標。"
        self.submit(app, "", ("操作規格.txt", text.encode()))
        self.model.assert_called_once()
        self.assertTrue(self.model.call_args.args[3][-1]["content"].strip())
        self.assertEqual(self.last_evidence()["memories"][0]["text"], text)
        app.run()
        self.assertFalse(app.exception)
        self.model.assert_called_once()
        self.assertEqual(len(self.knowledge.list_sources()), 1)
        self.assertEqual(len(self.workbench.list_chats()), 1)

    def test_partial_import_shows_error_and_allows_followup_using_valid_file(self):
        app = self.app()
        text = "這份文件的驗收門檻是三次。"
        valid = ("驗收.txt", text.encode())
        self.submit(app, "比較驗收門檻", valid, ("空白.txt", b""))
        self.model.assert_not_called()
        self.assertTrue(app.error or app.warning)
        self.assertEqual(app.chat_input[0].proto.value, "比較驗收門檻")
        self.assertEqual(len(self.knowledge.list_sources()), 1)
        self.submit(app, "先解釋這份文件的驗收門檻。")
        self.model.assert_called_once()
        self.assertEqual(self.last_evidence()["memories"][0]["text"], text)
