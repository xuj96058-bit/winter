"""Exact source positions survive retrieval and adaptive context clipping."""
import unittest
from pathlib import Path
import tempfile
from unittest.mock import patch

from early_winter.workbench.knowledge_chat import _retrieved_excerpt, _retrieved_offset


class RetrievedOffsetTests(unittest.TestCase):
    def test_repeated_passage_keeps_the_semantically_selected_occurrence(self):
        passage = "Cash flow may lag orders. " * 12
        text = passage + "Different earlier condition. " * 30 + passage + "Later qualification."
        start = len(passage) + len("Different earlier condition. " * 30)
        match = {"_semantic_span": {"field": "original", "start": start, "end": start + len(passage)}}
        for limit in (len(passage), 160, len(text)):
            with self.subTest(limit=limit):
                excerpt, _ = _retrieved_excerpt(text, (), limit, match)
                offset = _retrieved_offset(text, excerpt, match)
                self.assertEqual(text[offset:offset + len(excerpt)], excerpt)
                self.assertEqual(offset, start if limit <= len(passage) else 0)

    def test_lexical_or_full_excerpt_still_uses_exact_source(self):
        text = "Early unrelated material. The useful condition follows."
        excerpt = "The useful condition follows."
        self.assertEqual(_retrieved_offset(text, excerpt, {}), text.index(excerpt))
        with self.assertRaises(ValueError):
            _retrieved_offset(text, "invented source sentence", {})

    def test_research_can_find_content_beyond_eight_source_titles_and_revoke_it(self):
        from memory_training.knowledge_store import KnowledgeStore
        from early_winter.investment_agent import search_investment_memory
        from early_winter.research_knowledge import validate_research_receipt
        from early_winter.workbench.knowledge_chat import build_knowledge_context
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "knowledge.db"
            store = KnowledgeStore(path)
            books = [store.import_source(f"archive{i}.txt", f"Unrelated archive material {i}.".encode(),
                                         f"Archive {i}") for i in range(9)]
            target = store.import_source("appendix.txt", b"Order backlog growth does not establish free cash flow conversion.",
                                         "Appendix")
            books.append(target)
            with patch.dict("os.environ", {"EARLY_WINTER_RETRIEVAL_MODE": "bm25"}):
                result = search_investment_memory("order backlog free cash flow conversion", knowledge_db=path,
                                                  as_of="2099-12-31T00:00:00+00:00")
                self.assertTrue(any(target["id"] in row["source_ids"] for row in result["memories"]))
                receipt = result["receipts"][0]
                self.assertTrue(validate_research_receipt(receipt, knowledge_db_path=path))
                with self.assertRaises(ValueError):
                    build_knowledge_context(store, [b["id"] for b in books], "cash flow", retrieval_profile="reading")
                store.delete_source(target["id"])
                self.assertFalse(validate_research_receipt(receipt, knowledge_db_path=path))
