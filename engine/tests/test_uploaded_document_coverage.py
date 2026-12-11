"""Coverage of original uploaded documents within the existing bounded RAG context."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]
from early_winter.workbench.knowledge_chat import build_knowledge_context, validate_source_snapshot
from memory_training.knowledge_store import KnowledgeStore


class UploadedDocumentCoverageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.addCleanup(temp.cleanup)
        self.knowledge = KnowledgeStore(Path(temp.name) / "knowledge.db")

    def add(self, name, paragraphs):
        return self.knowledge.import_source(name + ".txt", "\n\n".join(paragraphs).encode())["id"]

    def test_digest_distributes_space_across_eight_unequal_documents(self):
        first = self.add("long", [f"Record number {i}. " + "Demand increased. " * 120 for i in range(14)])
        files = [first, *(self.add(f"brief-{i}", [f"Revenue note {i}. " + "Margins rose. " * 180]) for i in range(7))]
        unselected = self.add("private", ["PRIVATE_TEST_CONTENT"])
        evidence = build_knowledge_context(self.knowledge, files, "請摘要文件", cover_sources=True, retrieval_mode="bm25")
        self.assertEqual(len(evidence["memories"]), 8)
        self.assertCountEqual((m["source_ids"][0] for m in evidence["memories"]), files)
        self.assertTrue(all(m["kind"] == "source_excerpt" and m["text"] and m["locator"] for m in evidence["memories"]))
        self.assertTrue(all(book["coverage"]["retrieved_count"] == 1 for book in evidence["books"]))
        serialized = json.dumps(evidence, ensure_ascii=False, separators=(",", ":"))
        self.assertNotIn(unselected, serialized)
        self.assertNotIn("PRIVATE_TEST_CONTENT", serialized)
        self.assertLessEqual(len(serialized), 18000)
        self.assertTrue(validate_source_snapshot(self.knowledge, evidence["snapshot"]))

    def test_generic_comparison_can_read_each_source_without_term_overlap(self):
        files = [self.add("A", ["Copper output fell."]), self.add("B", ["Reserves increased."])]
        query = "比較這兩份文件"
        normal = build_knowledge_context(self.knowledge, files, query, retrieval_mode="bm25")
        self.assertFalse(normal["memories"])
        comparison = build_knowledge_context(self.knowledge, files, query, retrieval_mode="bm25", cover_sources=True)
        self.assertCountEqual((m["source_ids"][0] for m in comparison["memories"]), files)
        future = build_knowledge_context(self.knowledge, files, query, as_of="2000-01-01T00:00:00Z",
                                         retrieval_mode="bm25", cover_sources=True)
        self.assertFalse(future["memories"])
        self.knowledge.delete_source(files[1])
        self.assertFalse(validate_source_snapshot(self.knowledge, comparison["snapshot"]))
        with self.assertRaises(ValueError):
            build_knowledge_context(self.knowledge, files, query, retrieval_mode="bm25", cover_sources=True)

    def test_separate_summaries_and_negated_overviews(self):
        copper = self.add("A", ["Copper output fell."])
        unrelated = self.add("B", ["Reserves increased."])
        files = [copper, unrelated]
        for question in ("請分別摘要這兩份文件", "请分别摘要这两份文件"):
            with self.subTest(question=question):
                result = build_knowledge_context(self.knowledge, files, question,
                                                 retrieval_mode="bm25", cover_sources=True)
                self.assertCountEqual((m["source_ids"][0] for m in result["memories"]), files)
        for question in ("What happened to copper?", "請別摘要，只問 copper",
                         "不用摘要，只問 copper", "不要比較，請告訴我 copper 的情況"):
            with self.subTest(question=question):
                result = build_knowledge_context(self.knowledge, files, question,
                                                 retrieval_mode="bm25", cover_sources=True)
                self.assertEqual([m["source_ids"][0] for m in result["memories"]], [copper])
