"""Learning orchestration against isolated SQLite and mocked provider responses."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from early_winter.workbench import knowledge_learning as learning
from early_winter.workbench import chat
from memory_training.knowledge_store import KnowledgeStore


def understanding(text="完整原文"):
    return {"summary": "觀點需連同適用條件使用。", "conditions": "需要原文描述的前置情境。",
            "limitations": "沒有回測證據。", "research_use": "建立待驗證假設。", "source_quote": text}


def summary(ids):
    return {"summary": "目前整理的記憶強調條件與驗證。",
            "themes": [{"title": "條件", "text": "保留每項規則的適用情境。", "memory_ids": list(ids)}],
            "limitations": "尚未代表完整閱讀或有效策略。"}


def response(body):
    return {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(body, ensure_ascii=False)}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 40, "total_tokens": 140}}


class LearningTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="learning-", dir=ROOT / "tests")
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "knowledge.db"
        self.store = KnowledgeStore(self.path)
        self.source = self.store.import_source("book.txt", "完整原文".encode(), "測試書籍")
        self.note = self.store.source_detail(self.source["id"])["memories"][0]

    def learn(self):
        return learning.learn_memory(self.store, self.note["id"], "deepseek", "deepseek-chat", "test-secret")

    def mock_model(self, provider_id, model, key, instruction, data):
        if "text" in data:
            value = understanding(data["text"])
        else:
            ids = sorted({i for item in data["items"] for i in item["memory_ids"]})
            value = summary(ids[:16])
        return value, {"provider": provider_id, "model": model, "usage": {"total_tokens": 10}}

    def test_save_then_learn_updates_memory_and_book_without_changing_original(self):
        changed = self.store.update_memory(self.note["id"], "使用者修正條件", title="修訂觀點",
                                          expected_revision=self.note["revision"])
        with patch.object(learning, "request_json", side_effect=self.mock_model) as send:
            result = self.learn()
        self.assertIsNone(result["error"])
        self.assertTrue(result["summary_updated"])
        self.assertEqual(send.call_count, 2)
        detail = self.store.source_detail(self.source["id"])
        self.assertEqual(detail["sections"][0]["text"], "完整原文")
        current = self.store.memory_detail(changed["id"])["memory"]
        self.assertEqual(current["learning"]["body"]["source_quote"], "使用者修正條件")
        self.assertEqual(current["learning"]["status"], "ready")
        self.assertEqual(detail["source"]["learning"]["ready_count"], 1)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertNotIn("test-secret", "\n".join(db.iterdump()))

    def test_no_key_makes_no_request_and_preserves_edit(self):
        self.store.update_memory(self.note["id"], "修改已保存")
        with patch.object(learning, "request_json") as send:
            result = learning.learn_memory(self.store, self.note["id"], "deepseek", "deepseek-chat", "")
        send.assert_not_called()
        self.assertIsNotNone(result["error"])
        self.assertEqual(self.store.memory_detail(self.note["id"])["memory"]["text"], "修改已保存")

    def test_invalid_quote_and_provider_failure_do_not_publish_understanding(self):
        for error in (None, chat.ChatError("API 驗證失敗")):
            with self.subTest(provider_error=bool(error)):
                effect = {"side_effect": error} if error else {"return_value": (understanding("捏造的引句"), {})}
                with patch.object(learning, "request_json", **effect) as send:
                    result = self.learn()
                self.assertEqual(send.call_count, 1)
                self.assertFalse(result["summary_updated"])
                self.assertIsNotNone(result["error"])
                self.assertNotEqual(self.store.memory_detail(self.note["id"])["memory"]["learning"]["status"], "ready")

    def test_late_response_cannot_replace_newer_edit_or_start_summary(self):
        def delayed(*args):
            self.store.update_memory(self.note["id"], "較新的修訂")
            return understanding(), {}
        with patch.object(learning, "request_json", side_effect=delayed) as send:
            result = self.learn()
        self.assertEqual(send.call_count, 1)
        self.assertIsNotNone(result["error"])
        current = self.store.memory_detail(self.note["id"])["memory"]
        self.assertEqual(current["text"], "較新的修訂")
        self.assertNotEqual(current["learning"]["status"], "ready")

    def test_source_deleted_while_request_in_flight_cannot_be_restored(self):
        def delayed(*args):
            self.store.delete_source(self.source["id"])
            return understanding(), {}
        with patch.object(learning, "request_json", side_effect=delayed) as send:
            result = self.learn()
        self.assertEqual(send.call_count, 1)
        self.assertIsNotNone(result["error"])
        self.assertEqual(self.store.list_memories(), [])

    def test_invalid_summary_keeps_valid_memory_and_allows_summary_only_retry(self):
        with patch.object(learning, "request_json", side_effect=[(understanding(), {}), (summary([99999]), {})]):
            result = self.learn()
        self.assertIsNotNone(result["error"])
        self.assertEqual(self.store.memory_detail(self.note["id"])["memory"]["learning"]["status"], "ready")
        with patch.object(learning, "request_json", side_effect=self.mock_model) as send:
            result = learning.refresh_source_summary(self.store, self.source["id"], "deepseek", "deepseek-chat", "test-secret")
        self.assertTrue(result["summary_updated"])
        self.assertEqual(send.call_count, 1)

    def test_pending_batch_learns_at_most_five_and_skips_current_understanding(self):
        for i in range(6):
            self.store.add_memory(self.source["id"], f"新增記憶 {i}", title=f"筆記 {i}")
        with patch.object(learning, "request_json", side_effect=self.mock_model) as send:
            result = learning.learn_pending(self.store, self.source["id"], "deepseek", "deepseek-chat", "test-secret")
        self.assertEqual((result["completed"], result["remaining"]), (5, 2))
        self.assertEqual(send.call_count, 6)
        with patch.object(learning, "request_json", side_effect=self.mock_model) as send:
            result = learning.learn_pending(self.store, self.source["id"], "deepseek", "deepseek-chat", "test-secret")
        self.assertEqual((result["completed"], result["remaining"]), (2, 0))
        self.assertEqual(send.call_count, 3)

    def test_multi_batch_summary_includes_every_current_memory(self):
        for i in range(4):
            self.store.add_memory(self.source["id"], f"記憶 {i}")
        rows = self.store.source_detail(self.source["id"])["memories"]
        for row in rows:
            ticket = self.store.begin_memory_learning(row["id"])
            self.store.complete_memory_learning(ticket, understanding(row["text"]))
        with patch.object(learning, "SUMMARY_BATCH_CHARS", 1600), \
             patch.object(learning, "request_json", side_effect=self.mock_model) as send:
            result = learning.refresh_source_summary(self.store, self.source["id"], "deepseek", "deepseek-chat", "test-secret")
        self.assertTrue(result["summary_updated"], result)
        supplied = {i for call in send.call_args_list for row in call.args[4]["items"] for i in row["memory_ids"]}
        self.assertEqual(supplied, {row["id"] for row in rows})

    def test_edit_refreshes_all_books_affected_by_mixed_descendants(self):
        other = self.store.import_source("other.txt", "另一個獨立觀點".encode(), "另一本書")
        mixed = self.store.add_derived_memory("混合來源推論", source_ids=[other["id"]],
                                              parent_memory_ids=[self.note["id"]])
        for row in self.store.list_memories():
            ticket = self.store.begin_memory_learning(row["id"])
            self.store.complete_memory_learning(ticket, understanding(row["text"]))
        changed = self.store.update_memory(self.note["id"], "修正後條件")
        with patch.object(learning, "request_json", side_effect=self.mock_model) as send:
            result = learning.learn_memory(self.store, self.note["id"], "deepseek", "deepseek-chat", "test-secret",
                                           affected_source_ids=changed["affected_sources"])
        self.assertTrue(result["summary_updated"], result)
        self.assertEqual(send.call_count, 3)
        self.assertEqual(self.store.memory_detail(mixed["id"])["memory"]["status"], "stale")
        other_learning = self.store.source_detail(other["id"])["source"]["learning"]
        self.assertEqual(other_learning["status"], "ready")
        self.assertEqual(other_learning["ready_count"], 1)

    def test_source_deleted_between_summary_batches_stops_further_requests(self):
        for i in range(8):
            self.store.add_memory(self.source["id"], f"測試來源 {i}")
        for row in self.store.list_memories():
            ticket = self.store.begin_memory_learning(row["id"])
            self.store.complete_memory_learning(ticket, understanding(row["text"]))
        def delayed(*args):
            value = self.mock_model(*args)
            self.store.delete_source(self.source["id"])
            return value
        with patch.object(learning, "SUMMARY_BATCH_CHARS", 900), \
             patch.object(learning, "request_json", side_effect=delayed) as send:
            result = learning.refresh_source_summary(self.store, self.source["id"], "deepseek", "deepseek-chat", "test-secret")
        self.assertFalse(result["summary_updated"])
        self.assertEqual(send.call_count, 1)


class ProviderLearningTests(unittest.TestCase):
    def test_existing_provider_routing_json_and_key_redaction(self):
        for provider, model in (("deepseek", "deepseek-chat"), ("openai", "gpt-test"), ("anthropic", "claude-test")):
            with self.subTest(provider=provider):
                value = understanding()
                value["summary"] = "test-secret 不應保存"
                payload = response(value) if provider != "anthropic" else {
                    "stop_reason": "end_turn", "content": [{"type": "text", "text": json.dumps(value)}]}
                with patch.object(chat, "_post_json", return_value=payload) as send:
                    result, metadata = learning.request_json(provider, model, "test-secret", "指令", {"text": "資料"})
                self.assertNotIn("test-secret", json.dumps([result, metadata]))
                request = send.call_args.args[1]
                self.assertNotIn("test-secret", json.dumps(request))
                self.assertEqual(metadata["provider"], provider)

    def test_non_json_and_truncation_do_not_become_learning(self):
        responses = [response("just prose"), {"choices": [{"finish_reason": "length", "message": {"content": "{}"}}]}]
        for value in responses:
            with patch.object(chat, "_post_json", return_value=value), self.assertRaises(chat.ChatError):
                learning.request_json("deepseek", "deepseek-chat", "test-secret", "指令", {})


if __name__ == "__main__":
    unittest.main()
