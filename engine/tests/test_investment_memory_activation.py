"""Real-KB passage activation and explicit full reads retain source controls."""
from contextlib import closing
import json
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "modules/news")]

from memory_training.knowledge_store import KnowledgeStore
from early_winter.investment_agent import InvestmentResearchTools, search_investment_memory
from early_winter.research_knowledge import validate_research_receipt


FUTURE = "2099-12-31T00:00:00+00:00"
TAIL = "PRIVATE_LATE_CAVEAT: demand growth does not prove the producer captures profits."


class InvestmentMemoryActivationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.path = self.folder / "knowledge.db"
        self.store = KnowledgeStore(self.path)
        self.source = self.store.import_source("methods.txt", b"Earnings and demand methods.", "Earnings demand")
        self.full = "Earnings demand requires verification against price and cash flow. " * 100 + TAIL
        self.memory = self.store.add_memory(self.source["id"], self.full, "Detailed earnings demand method")
        self.identifier = "K" + str(self.memory["id"])
        guard = patch.object(socket.socket, "connect", side_effect=AssertionError("Network forbidden"))
        guard.start()
        self.addCleanup(guard.stop)

    def search(self, **kwargs):
        return search_investment_memory("earnings demand", knowledge_db=self.path, as_of=kwargs.get("as_of", FUTURE))

    def runtime(self):
        runtime = InvestmentResearchTools(yahoo=object(), knowledge_db=self.path,
            records_dir=self.folder / "research", as_of=FUTURE)
        runtime.search_memory("earnings demand")
        return runtime

    def test_real_retrieval_keeps_selected_passage_and_full_tail_can_be_read(self):
        result = self.search()
        row = next(m for m in result["memories"] if m["id"] == self.identifier)
        self.assertGreater(len(row["text"]), 0)
        self.assertLess(len(row["text"]), len(self.full))
        self.assertEqual(row["text"], self.full[row["offset"]:row["offset"] + len(row["text"])])
        self.assertEqual(row["total_chars"], len(self.full))
        self.assertTrue(row["excerpt_truncated"])
        self.assertEqual(row["revision"], self.memory["revision"])
        runtime = self.runtime()
        archived_passage = runtime.memory_pool[self.identifier]["text"]
        self.assertLess(len(archived_passage), len(self.full))
        offset = self.full.index(TAIL)
        runtime.execute("read_memory", {"memory_id": self.identifier, "offset": offset, "max_chars": 250})
        selected = next(m for m in runtime.memory["memories"] if m["id"] == self.identifier)
        self.assertEqual(selected["text"], TAIL)
        self.assertEqual(selected["offset"], offset)
        self.assertEqual(selected["total_chars"], len(self.full))
        self.assertTrue(selected["excerpt_truncated"])
        self.assertEqual(runtime.memory_pool[self.identifier]["text"], archived_passage)

    def test_explicit_read_can_request_whole_memory_beyond_retrieval_passage(self):
        runtime = self.runtime()
        runtime.execute("read_memory", {"memory_id": self.identifier, "offset": 0,
            "max_chars": len(self.full)})
        selected = next(m for m in runtime.memory["memories"] if m["id"] == self.identifier)
        self.assertEqual(selected["text"], self.full)
        self.assertEqual(selected["offset"], 0)
        self.assertEqual(selected["total_chars"], len(self.full))
        self.assertFalse(selected["excerpt_truncated"])

    def test_revision_change_rejects_old_activation_and_read(self):
        runtime = self.runtime()
        self.store.update_memory(self.memory["id"], "New earnings method with revised limitations.",
            "Revised method", expected_revision=self.memory["revision"])
        for name, arguments in (("activate_memory", {"memory_ids": [self.identifier]}),
            ("read_memory", {"memory_id": self.identifier, "offset": 0, "max_chars": 200})):
            with self.subTest(tool=name), self.assertRaisesRegex(ValueError, "memory_source_changed"):
                runtime.execute(name, arguments)

    def test_source_revocation_rejects_old_activation_and_read(self):
        runtime = self.runtime()
        self.store.delete_source(self.source["id"])
        for name, arguments in (("activate_memory", {"memory_ids": [self.identifier]}),
            ("read_memory", {"memory_id": self.identifier, "offset": 0, "max_chars": 200})):
            with self.subTest(tool=name), self.assertRaisesRegex(ValueError, "memory_source_changed"):
                runtime.execute(name, arguments)

    def test_memory_created_after_cutoff_is_not_hydrated(self):
        late = self.store.add_memory(self.source["id"], "FUTURE_PRIVATE_METHOD earnings demand.", "Future earnings method")
        with closing(self.store._open()) as db, db:
            db.execute("UPDATE notes SET created=? WHERE id=?", ("2099-01-01T00:00:00+00:00", late["id"]))
            db.execute("UPDATE knowledge_memory_state SET updated_at=? WHERE note_id=?",
                ("2099-01-01T00:00:00+00:00", late["id"]))
        result = self.search(as_of="2030-01-01T00:00:00+00:00")
        self.assertIn(self.identifier, {m["id"] for m in result["memories"]})
        self.assertNotIn("K" + str(late["id"]), {m["id"] for m in result["memories"]})
        self.assertNotIn("FUTURE_PRIVATE_METHOD", json.dumps(result))

    def test_revision_race_between_selection_and_hydration_is_rejected(self):
        from early_winter import research_knowledge
        original = research_knowledge.build_research_context

        def change_selected_revision(*args, **kwargs):
            context = original(*args, **kwargs)
            self.store.update_memory(self.memory["id"], "RACE_PRIVATE_CHANGED_METHOD earnings demand.",
                "Revised during retrieval", expected_revision=self.memory["revision"])
            return context

        with patch.object(research_knowledge, "build_research_context", side_effect=change_selected_revision):
            with self.assertRaises(ValueError):
                self.search()

    def test_hydrated_content_stays_out_of_receipts_and_receipt_still_validates(self):
        result = self.search()
        self.assertTrue(result["receipts"])
        serialized = json.dumps(result["receipts"], ensure_ascii=False)
        self.assertNotIn(TAIL, serialized)
        self.assertNotIn(self.full, serialized)
        self.assertNotIn("Detailed earnings demand method", serialized)
        for receipt in result["receipts"]:
            self.assertTrue(validate_research_receipt(receipt, knowledge_db_path=self.path))
        self.assertFalse((self.folder / "research").exists())


if __name__ == "__main__":
    unittest.main()
