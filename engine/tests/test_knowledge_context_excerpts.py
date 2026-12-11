"""The bounded request must contain the actual cross-language evidence."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from memory_training.knowledge_store import KnowledgeStore
from early_winter.workbench.knowledge_chat import build_knowledge_context, validate_source_snapshot


class CrossLanguageContextTests(unittest.TestCase):
    def test_late_saved_method_is_ranked_and_delivered_in_chinese_query(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as folder:
            store = KnowledgeStore(Path(folder) / "knowledge.db")
            source = store.import_source("method.txt", b"An original research observation.", "Methods")
            note = store.source_detail(source["id"])["memories"][0]
            ticket = store.begin_memory_learning(note["id"])
            condition = "General background for the observation. " * 130 + "Credit spreads require cycle-by-cycle verification."
            store.complete_memory_learning(ticket, {"summary": "A saved interpretation.",
                "conditions": condition, "limitations": "Unverified interpretation.",
                "research_use": "Research.", "source_quote": note["text"]})
            context = build_knowledge_context(store, [source["id"]], "信用利差", max_chars=3000)
            self.assertTrue(context["memories"])
            excerpt = context["memories"][0]["understanding"]["conditions"]
            self.assertIn("Credit spreads require cycle-by-cycle verification.", excerpt)
            self.assertIn(excerpt, condition)

    def test_theoretical_performance_method_does_not_prioritize_derived_results(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as folder:
            store = KnowledgeStore(Path(folder) / "knowledge.db")
            source = store.import_source("method.txt",
                b"Performance attribution compares benchmarks.\n\nPerformance attribution separates selection and allocation effects.", "Methods")
            notes = store.source_detail(source["id"])["memories"]
            for index in range(5):
                store.add_derived_memory("Performance attribution interpretation " + str(index),
                                         parent_memory_ids=[notes[0]["id"]])
            context = build_knowledge_context(store, [source["id"]], "Explain the performance attribution method", max_memories=4)
            original_ids = {note["id"] for note in notes}
            delivered_ids = {item["memory_id"] for item in context["memories"][:2]}
            self.assertTrue(original_ids.issubset(delivered_ids))

    def test_unicode_and_hyphenated_match_survives_small_request_budget(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as folder:
            store = KnowledgeStore(Path(folder) / "knowledge.db")
            source = store.import_source("method.txt", b"Initial passage.", "Methods")
            note = store.source_detail(source["id"])["memories"][0]
            passage = ("\ufb03" * 800 + "\nCredit\u2011spreads can precede equity peaks; "
                       "this requires cycle-by-cycle verification.\n" + "Unrelated background. " * 100)
            store.update_memory(note["id"], passage, expected_revision=note["revision"])
            context = build_knowledge_context(store, [source["id"]], "信用利差與股票市場", max_chars=2400)
            self.assertTrue(context["memories"])
            excerpt = context["memories"][0]["text"]
            self.assertIn("Credit\u2011spreads", excerpt)
            self.assertIn("cycle-by-cycle verification", excerpt)
            self.assertIn(excerpt, passage)
            self.assertLessEqual(len(json.dumps(context, ensure_ascii=False, sort_keys=True,
                                                separators=(",", ":"))), 2400)
            self.assertTrue(validate_source_snapshot(store, context["snapshot"]))


if __name__ == "__main__":
    unittest.main()
