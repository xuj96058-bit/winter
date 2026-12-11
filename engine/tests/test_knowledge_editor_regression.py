"""Independent editor regressions across legacy storage and the retained HTTP API."""
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from memory_training import memory_agent
from memory_training.knowledge_server import KnowledgeApplication
from memory_training.knowledge_store import KnowledgeStore


ROOT = Path(__file__).resolve().parents[1]


class KnowledgeEditorRegressionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="editor-regression-", dir=ROOT / "tests")
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "knowledge.db"
        self.app = KnowledgeApplication(ROOT, self.path)
        self.store = self.app.store

    def book(self, text, name="book.txt"):
        source = self.store.import_source(name, text.encode("utf-8"), name)
        note = self.store.source_detail(source["id"])["memories"][0]
        return source, note

    def learn(self, note_id, text):
        ticket = self.store.begin_memory_learning(note_id)
        self.store.complete_memory_learning(ticket, {"summary": text})

    def summarize(self, source_id, text):
        ticket = self.store.begin_source_summary(source_id)
        self.store.complete_source_summary(ticket, {"summary": text})

    def test_http_retains_original_sections_and_serves_current_working_memory(self):
        source, note = self.book("原書中的說明")
        self.store.update_memory(note["id"], "使用者重新整理的條件", "新的記憶標題", 1)
        source_view = self.app.dispatch("GET", "/api/sources/" + source["id"])
        memory_view = self.app.dispatch("GET", "/api/memories/" + str(note["id"]))
        self.assertEqual(source_view["sections"][0]["text"], "原書中的說明")
        self.assertEqual(memory_view["memory"]["text"], "使用者重新整理的條件")
        self.assertEqual(self.app.dispatch("GET", "/api/memories?q=原書中的說明")["memories"], [])
        self.assertEqual(len(self.app.dispatch("GET", "/api/memories?q=新的記憶標題")["memories"]), 1)

        self.store.delete_memory(note["id"], 2)
        self.assertEqual(self.app.dispatch("GET", "/api/memories")["memories"], [])
        self.assertEqual(self.app.dispatch("GET", "/api/sources/" + source["id"])["sections"][0]["text"], "原書中的說明")
        self.assertEqual(self.app.dispatch("GET", "/api/memories/" + str(note["id"]))["memory"]["status"], "deleted")

    def test_pre_editor_book_migration_preserves_ids_and_backfills_original_once(self):
        source, note = self.book("遷移前的原文")
        with closing(sqlite3.connect(self.path)) as db, db:
            for table in ("knowledge_source_learning", "knowledge_memory_learning", "knowledge_memory_state", "knowledge_original_sections"):
                db.execute("DROP TABLE " + table)
        migrated = KnowledgeStore(self.path)
        detail = migrated.source_detail(source["id"])
        self.assertEqual(detail["memories"][0]["id"], note["id"])
        self.assertEqual(detail["sections"][0]["text"], "遷移前的原文")
        migrated.update_memory(note["id"], "遷移後的修訂", "修訂", 1)
        reopened = KnowledgeStore(self.path)
        detail = reopened.source_detail(source["id"])
        self.assertEqual(detail["sections"][0]["text"], "遷移前的原文")
        self.assertEqual(detail["memories"][0]["text"], "遷移後的修訂")
        self.assertEqual(detail["source"]["memory_count"], 1)

    def test_full_source_deletion_scrubs_mixed_summary_without_harming_other_book(self):
        marker = "private-alpha-marker-842917"
        a, a_note = self.book(marker, "alpha.txt")
        b, b_note = self.book("independent-beta-knowledge", "beta.txt")
        mixed = self.store.add_derived_memory(marker + " combined", parent_memory_ids=[a_note["id"], b_note["id"]])
        self.learn(a_note["id"], marker + " understanding")
        self.learn(b_note["id"], "independent-beta-understanding")
        self.learn(mixed["id"], marker + " mixed understanding")
        self.summarize(a["id"], marker + " book A")
        self.summarize(b["id"], marker + " book B influenced")
        late = self.store.begin_source_summary(b["id"])
        with closing(memory_agent.connect(self.path)) as db, db:
            memory_agent.log(db, "api", {"source_ids": [a["id"], b["id"]], "response": marker})
        self.app.dispatch("DELETE", "/api/sources/" + a["id"])
        with self.assertRaises(ValueError):
            self.store.complete_source_summary(late, {"summary": marker + " late result"})
        independent = self.store.source_detail(b["id"])
        self.assertEqual(independent["source"]["status"], "ready")
        self.assertEqual(independent["source"]["learning"]["body"], {})
        self.assertEqual(self.store.memory_detail(b_note["id"])["memory"]["learning"]["status"], "ready")
        with closing(sqlite3.connect(self.path)) as db:
            contents = "\n".join(db.iterdump())
        self.assertNotIn(marker, contents)
        self.assertNotIn(marker.encode(), self.path.read_bytes())
        self.assertIn("independent-beta-knowledge", contents)

    def test_relearning_invalidates_in_flight_book_summary_until_new_understanding(self):
        source, note = self.book("記憶內容")
        self.learn(note["id"], "舊理解")
        old_summary = self.store.begin_source_summary(source["id"])
        first = self.store.begin_memory_learning(note["id"])
        second = self.store.begin_memory_learning(note["id"])
        self.assertFalse(self.store.fail_memory_learning(first, "舊請求失敗"))
        self.store.complete_memory_learning(second, {"summary": "新理解"})
        with self.assertRaises(ValueError):
            self.store.complete_source_summary(old_summary, {"summary": "依據舊理解的摘要"})
        self.assertFalse(self.store.fail_source_summary(old_summary, "舊摘要失敗"))
        new_summary = self.store.begin_source_summary(source["id"])
        self.assertEqual(new_summary["memories"][0]["understanding"]["summary"], "新理解")
        self.store.complete_source_summary(new_summary, {"summary": "新摘要"})
        state = self.store.source_detail(source["id"])["source"]["learning"]
        self.assertEqual((state["status"], state["body"]["summary"]), ("ready", "新摘要"))


if __name__ == "__main__":
    unittest.main()
