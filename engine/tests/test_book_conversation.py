"""Conversation scope, source revocation and provider payload regressions."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]
from memory_training.knowledge_store import KnowledgeStore
from early_winter.workbench import chat
from early_winter.workbench.conversation import (
    connection_fingerprint, pack_context, resolve_messages, save_book_message, validate_book_citations,
)
from early_winter.workbench.knowledge_chat import build_knowledge_context
from early_winter.workbench.store import WorkbenchStore


class BookConversationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        self.knowledge = KnowledgeStore(self.path / "knowledge.db")
        self.workbench = WorkbenchStore(self.path / "conversations.db")
        self.source = self.knowledge.import_source("book.txt", "書籍獨有內容：長下影必須結合前序趨勢。".encode(), "來源標題")
        self.context = build_knowledge_context(self.knowledge, [self.source["id"]], "長下影")
        self.chat_id = self.workbench.create_chat("書籍對話")

    def save_pair(self):
        for role, text in [("user", "使用者書籍問題獨有內容"), ("assistant", "回答獨有內容")]:
            save_book_message(self.workbench, self.knowledge, self.chat_id, role, text,
                              self.context["snapshot"], memory_ids=[self.context["memories"][0]["memory_id"]])
        return self.workbench.get_messages(self.chat_id)

    def test_both_roles_stay_managed_and_history_requires_selected_source(self):
        rows = self.save_pair()
        self.assertNotIn("獨有內容", json.dumps(rows, ensure_ascii=False))
        self.assertNotIn("來源標題", json.dumps(rows, ensure_ascii=False))
        self.assertEqual(len(resolve_messages(self.knowledge, rows)), 2)
        self.assertEqual(resolve_messages(self.knowledge, rows, source_ids=[]), [])
        self.assertEqual(len(resolve_messages(self.knowledge, rows, source_ids=[self.source["id"]])), 2)
        other = self.knowledge.import_source("other.txt", b"other book")
        self.assertEqual(resolve_messages(self.knowledge, rows, source_ids=[other["id"]]), [])

    def test_modified_reference_cannot_expand_history_scope(self):
        rows = self.save_pair()
        for row in rows:
            meta = json.loads(row["context"])
            meta["book_chat"]["snapshot"] = {"sources": []}
            row["context"] = json.dumps(meta)
        self.assertEqual(resolve_messages(self.knowledge, rows, source_ids=[]), [])
        displayed = resolve_messages(self.knowledge, rows)
        self.assertTrue(all(x["managed_status"] == "stale" for x in displayed))
        self.assertNotIn("回答獨有內容", json.dumps(displayed, ensure_ascii=False))

    def test_source_edit_revokes_display_history_and_late_answer_commit(self):
        rows = self.save_pair()
        note = self.knowledge.source_detail(self.source["id"])["memories"][0]
        self.knowledge.update_memory(note["id"], "修訂後的新資料", expected_revision=note["revision"])
        self.assertEqual(resolve_messages(self.knowledge, rows, source_ids=[self.source["id"]]), [])
        self.assertNotIn("獨有內容", json.dumps(resolve_messages(self.knowledge, rows), ensure_ascii=False))
        with self.assertRaises(ValueError):
            save_book_message(self.workbench, self.knowledge, self.chat_id, "assistant", "晚到回答",
                              self.context["snapshot"])
        self.assertEqual(len(self.workbench.get_messages(self.chat_id)), 2)

    def test_book_context_reaches_provider_and_remains_bounded(self):
        context = pack_context('{"experiment_id":"run-example","cases":[]}', self.context)
        response = {"choices": [{"finish_reason": "stop", "message": {"content": "有依據的回答 [記憶 #1]"}}]}
        with patch.object(chat, "_post_json", return_value=response) as send:
            chat.complete_chat("openai", "gpt-6.1-sol", "fake-key", [{"role": "user", "content": "長下影有何限制？"}], context)
        payload = send.call_args.args[1]
        system = payload["messages"][0]["content"]
        self.assertIn("書籍獨有內容", system)
        self.assertIn("book_knowledge", system)
        self.assertIn("相關片段檢索不代表讀過整本", system)
        self.assertNotIn("fake-key", json.dumps(payload))
        self.assertEqual(pack_context('{"experiment_id":"legacy"}'), '{"experiment_id":"legacy"}')
        huge = deepcopy(self.context)
        huge["padding"] = "x" * chat.MAX_CONTEXT_CHARS
        with self.assertRaises(chat.ChatError):
            pack_context(None, huge)

    def test_unknown_citation_rejected_and_connection_mark_changes_with_key_or_model(self):
        mid = self.context["memories"][0]["memory_id"]
        validate_book_citations(f"所附片段仍待驗證 [記憶 #{mid}]", self.context)
        with self.assertRaises(chat.ChatError):
            validate_book_citations("猜測的記憶 [記憶 #999999]", self.context)
        verified = connection_fingerprint("openai", "model-a", "key-a")
        self.assertNotEqual(verified, connection_fingerprint("openai", "model-a", "key-b"))
        self.assertNotEqual(verified, connection_fingerprint("openai", "model-b", "key-a"))


if __name__ == "__main__":
    unittest.main()
