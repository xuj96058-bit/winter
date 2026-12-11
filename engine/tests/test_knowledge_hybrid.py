"""Local vector integration, revocation and optional real-model retrieval checks.

FakeProvider is only a deterministic plumbing fixture. The opt-in real-model
test is the semantic evidence; it never downloads a model or calls an API.
"""
import concurrent.futures
from contextlib import closing
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from early_winter.workbench import knowledge_vectors as vectors
from early_winter.workbench.knowledge_retrieval import rank_documents, protect_lexical_candidates
from early_winter.workbench.knowledge_chat import build_knowledge_context, validate_source_snapshot
from memory_training.knowledge_store import KnowledgeStore


SETTINGS = {"version": 1, "enabled": True, "model_name": "test-fixture",
            "model_fingerprint": "test-only", "min_similarity": .8,
            "chunk_tokens": 80, "overlap_tokens": 16, "threads": 1}
EARLY = "2025-01-01T00:00:00+00:00"
CUTOFF = "2025-02-01T00:00:00+00:00"
LATER = "2025-03-01T00:00:00+00:00"


class FakeProvider:
    dimension = 3

    def __init__(self):
        self.embedded = []

    def chunks(self, text, token_budget, overlap):
        return [(text[start:start + token_budget], start, min(len(text), start + token_budget))
                for start in range(0, len(text), token_budget - overlap)]

    @staticmethod
    def value(text):
        if "amber" in text.lower() or "琥珀" in text:
            return [1., 0., 0.]
        if "cobalt" in text.lower() or "鈷藍" in text:
            return [0., 1., 0.]
        return [0., 0., 1.]

    def embed_documents(self, texts):
        self.embedded.extend(texts)
        return [self.value(text) for text in texts]

    def embed_query(self, text):
        return self.value(text)


@unittest.skipUnless(importlib.util.find_spec("qdrant_client"), "optional qdrant-client is not installed")
class LocalHybridTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(vectors.close_indexes)
        self.cache = Path(self.temp.name) / "rag"
        self.provider = FakeProvider()
        self.addCleanup(patch.stopall)
        patch.object(vectors, "RAG_ROOT", self.cache).start()
        patch.object(vectors, "get_provider", return_value=self.provider).start()
        vectors.configure(SETTINGS)

    def search(self, query, documents, *, namespace="fixture", identities=None, settings=None):
        return vectors.vector_search(query, documents, namespace=namespace, identities=identities,
            settings=settings or SETTINGS, provider=self.provider, cache_root=self.cache)

    def test_hybrid_semantic_fixture_adds_nonlexical_hit_and_bm25_is_unchanged(self):
        documents = {1: ("", "琥珀的來源與限制", ""), 2: ("", "鈷藍的來源與限制", "")}
        lexical, base = rank_documents("amber", documents, retrieval_mode="bm25")
        self.assertTrue(all(row["score"] == 0 for row in lexical.values()))
        hybrid, profile = rank_documents("amber", documents, retrieval_mode="hybrid", namespace="fixture")
        self.assertGreater(hybrid[1]["score"], 0)
        self.assertEqual(hybrid[2]["score"], 0)
        self.assertEqual(profile["retrieval"]["effective_mode"], "hybrid")
        self.assertEqual(profile["retrieval"]["embedding_model"], "test-fixture")
        self.assertEqual(base["retrieval"]["effective_mode"], "bm25")

    def test_edit_invalidates_old_vector_and_cache_contains_no_prose(self):
        before = {1: ("Private title", "amber PRIVATE_ORIGINAL", "")}
        first, detail = self.search("amber", before, identities={1: {"revision": 1}})
        self.assertIn(1, first)
        after = {1: ("Private title", "cobalt REVISED_PRIVATE", "")}
        hits, _ = self.search("amber", after, identities={1: {"revision": 2}})
        self.assertEqual(hits, {})
        with vectors._client(self.cache) as client:
            rows, _ = client.scroll(detail["collection"] if "collection" in detail else
                vectors._identity(SETTINGS, "fixture")[0], with_payload=True, with_vectors=False)
        serialized = json.dumps([row.payload for row in rows])
        self.assertNotIn("PRIVATE", serialized)
        self.assertNotIn("Private title", serialized)
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(self.provider.embedded), 2)
        self.search("cobalt", after, identities={1: {"revision": 2}})
        self.assertEqual(len(self.provider.embedded), 2, "unchanged content should reuse its embedding")

    def test_scope_subset_cannot_retrieve_or_delete_unselected_records(self):
        documents = {1: ("", "cobalt", ""), 2: ("", "amber", "")}
        receipt = vectors.prepare_index(documents, namespace="fixture", settings=SETTINGS,
            provider=self.provider, cache_root=self.cache)
        hits, _ = self.search("amber", {1: documents[1]})
        self.assertEqual(hits, {})
        with vectors._client(self.cache) as client:
            self.assertEqual(client.count(receipt["collection"]).count, 2)
        hits, _ = self.search("amber", {2: documents[2]})
        self.assertIn(2, hits)

    def test_full_refresh_prunes_deleted_records_and_model_namespaces_are_isolated(self):
        documents = {1: ("", "cobalt", ""), 2: ("", "amber", "")}
        receipt = vectors.prepare_index(documents, namespace="fixture", settings=SETTINGS,
            provider=self.provider, cache_root=self.cache)
        refreshed = vectors.prepare_index({1: documents[1]}, namespace="fixture", settings=SETTINGS,
            provider=self.provider, cache_root=self.cache, prune=True)
        self.assertTrue(refreshed["pruned"])
        with vectors._client(self.cache) as client:
            self.assertEqual(client.count(receipt["collection"]).count, 1)
        changed = vectors.prepare_index(documents, namespace="fixture", settings={**SETTINGS, "model_fingerprint": "v2"},
            provider=self.provider, cache_root=self.cache)
        self.assertNotEqual(receipt["collection"], changed["collection"])
        hits, _ = self.search("amber", {1: documents[1]}, namespace="another-database")
        self.assertEqual(hits, {})

    def test_no_configuration_and_locked_index_report_real_fallback(self):
        documents = {1: ("", "amber", "")}
        with patch.object(vectors, "RAG_ROOT", self.cache / "missing"):
            matches, profile = rank_documents("amber", documents, retrieval_mode="hybrid", namespace="fixture")
            self.assertEqual(profile["retrieval"]["effective_mode"], "bm25")
            self.assertEqual(profile["retrieval"]["fallback_reason"], "not_configured")
            self.assertGreater(matches[1]["score"], 0)
        from qdrant_client import QdrantClient
        competing = QdrantClient(path=str(self.cache / "qdrant"))
        try:
            _, profile = rank_documents("amber", documents, retrieval_mode="hybrid", namespace="fixture")
            self.assertEqual(profile["retrieval"]["fallback_reason"], "index_busy")
        finally:
            competing.close()

    def test_explicit_mode_overrides_environment_and_local_clients_are_thread_safe(self):
        documents = {1: ("", "琥珀", "")}
        with patch.dict(os.environ, {"EARLY_WINTER_RETRIEVAL_MODE": "bm25"}):
            _, explicit = rank_documents("amber", documents, retrieval_mode="hybrid", namespace="fixture")
            _, inherited = rank_documents("amber", documents, retrieval_mode=None, namespace="fixture")
        self.assertEqual(explicit["retrieval"]["effective_mode"], "hybrid")
        self.assertEqual(inherited["retrieval"]["effective_mode"], "bm25")
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: self.search("amber", documents)[0], range(4)))
        self.assertTrue(all(1 in result for result in results))

    def source(self, store, text, title, at=EARLY):
        with patch("memory_training.memory_agent.utc_now", return_value=at):
            source = store.import_source(title + ".txt", text.encode(), title=title)
        return source, store.source_detail(source["id"])["memories"]

    def test_context_preserves_source_cutoff_mixed_provenance_and_revision_guards(self):
        store = KnowledgeStore(Path(self.temp.name) / "knowledge.db")
        selected, selected_notes = self.source(store, "琥珀的來源與限制", "Selected")
        hidden, hidden_notes = self.source(store, "琥珀 PRIVATE_HIDDEN", "Hidden")
        future, _ = self.source(store, "琥珀 PRIVATE_FUTURE", "Future", LATER)
        with patch("memory_training.memory_agent.utc_now", return_value=EARLY):
            store.add_derived_memory("琥珀 PRIVATE_MIXED", parent_memory_ids=[selected_notes[0]["id"], hidden_notes[0]["id"]])
        context = build_knowledge_context(store, [selected["id"], future["id"]], "amber",
            as_of=CUTOFF, retrieval_mode="hybrid")
        self.assertEqual([row["memory_id"] for row in context["memories"]], [selected_notes[0]["id"]])
        self.assertNotIn("PRIVATE_", json.dumps(context))
        self.assertTrue(validate_source_snapshot(store, context["snapshot"]))
        with closing(store._open()) as db, db:
            db.execute("UPDATE knowledge_memory_state SET revision=revision+1 WHERE note_id=?", (selected_notes[0]["id"],))
        self.assertFalse(validate_source_snapshot(store, context["snapshot"]))

    def test_semantic_match_near_end_returns_exact_original_tail(self):
        store = KnowledgeStore(Path(self.temp.name) / "knowledge.db")
        original = "cobalt background. " * 190 + "琥珀必須保留原文條件與限制。"
        source, notes = self.source(store, original, "Long source")
        context = build_knowledge_context(store, [source["id"]], "amber", retrieval_mode="hybrid", max_memories=1)
        self.assertEqual(context["retrieval_diagnostics"]["effective_mode"], "hybrid")
        self.assertEqual(context["memories"][0]["memory_id"], notes[0]["id"])
        self.assertIn("琥珀", context["memories"][0]["text"])
        self.assertIn(context["memories"][0]["text"], original)

    def test_reading_quota_keeps_strong_lexical_evidence_after_diversity(self):
        # Five strong lexical candidates compete with semantically diverse
        # alternatives. A six-original quota can keep both kinds of evidence.
        order = [1, 6, 2, 7, 3, 4, 5, 8]
        items = [{"id": ident} for ident in order]
        scores = {1: 100, 2: 90, 3: 85, 4: 80, 5: 77, 6: 40, 7: 39, 8: 30}
        matches = {ident: {"lexical_score": value, "_original_match": True} for ident, value in scores.items()}
        selected = protect_lexical_candidates(items, matches, 6)
        self.assertTrue({1, 2, 3, 4, 5}.issubset({item["id"] for item in selected[:6]}))
        self.assertIn(6, [item["id"] for item in selected[:6]])
        self.assertEqual(sorted(item["id"] for item in selected), sorted(order))
        self.assertEqual(protect_lexical_candidates(items, {i: {} for i in order}, 6), items)

    def test_reading_lexical_guard_leaves_a_semantic_position(self):
        items = [{"id": ident} for ident in (9, 1, 2, 3, 4, 5, 6)]
        matches = {ident: {"lexical_score": 100 - ident, "_original_match": True}
                   for ident in range(1, 7)}
        matches[9] = {"lexical_score": 0, "_original_match": False}
        selected = protect_lexical_candidates(items, matches, 6)
        self.assertIn(9, [item["id"] for item in selected[:6]])
        self.assertEqual(protect_lexical_candidates(items, matches, 1), items)

    def test_reading_lexical_protection_excludes_title_and_learned_only_matches(self):
        matches, _ = rank_documents("amber 2024", {
            1: ("amber 2024", "Unrelated material", "amber 2024 annotation"),
            2: ("Original note", "The amber observation was recorded in 2024.", ""),
            3: ("Other note", "Semantic paraphrase", "")})
        for match in matches.values():
            match["lexical_score"] = match["score"]
        self.assertFalse(matches[1]["_original_match"])
        self.assertTrue(matches[2]["_original_match"])
        selected = protect_lexical_candidates([{"id": 3}, {"id": 1}, {"id": 2}], matches, 2)
        self.assertEqual([item["id"] for item in selected[:2]], [3, 2])

    def test_reading_budget_preserves_eight_selected_candidates_with_same_total_limit(self):
        store = KnowledgeStore(Path(self.temp.name) / "knowledge.db")
        paragraphs = [f"amber evidence {number}. " + ("Preserve original conditions and limitations. " * 95)
                      for number in range(8)]
        source, notes = self.source(store, "\n\n".join(paragraphs), "Budget fixture")
        for note in notes:
            ticket = store.begin_memory_learning(note["id"])
            store.complete_memory_learning(ticket, {
                "summary": "amber evidence and context. " * 45,
                "conditions": "Check the original conditions. " * 45,
                "limitations": "These observations require verification. " * 45,
                "research_use": "Compare the source with current evidence. " * 45,
                "source_quote": ticket["text"][:100]})
        trace = {}
        context = build_knowledge_context(store, [source["id"]], "amber", retrieval_mode="hybrid",
            retrieval_profile="reading", retrieval_trace=trace, max_memories=8, max_chars=18000)
        self.assertEqual(len(context["memories"]), 8)
        self.assertLessEqual(len(json.dumps(context, ensure_ascii=False, sort_keys=True, separators=(",", ":"))), 18000)
        self.assertEqual(trace["stages"]["delivered"], [row["memory_id"] for row in context["memories"]])
        originals = {note["id"]: note["text"] for note in notes}
        for row in context["memories"]:
            self.assertIn(row["text"], originals[row["memory_id"]])
            self.assertTrue(row["understanding"])

    def test_stage_trace_is_outside_prompt_and_contains_no_source_or_query_prose(self):
        store = KnowledgeStore(Path(self.temp.name) / "knowledge.db")
        source, _ = self.source(store, "amber PRIVATE_SOURCE_TEXT", "PRIVATE_SOURCE_TITLE")
        trace = {}
        context = build_knowledge_context(store, [source["id"]], "amber PRIVATE_QUERY_TEXT",
            retrieval_mode="hybrid", retrieval_profile="reading", retrieval_trace=trace)
        serialized = json.dumps(trace)
        self.assertNotIn("PRIVATE_", serialized)
        self.assertNotIn("retrieval_trace", context)
        self.assertEqual(trace["profile"], "reading")
        self.assertTrue({"eligible", "fusion", "after_original_derived_quota", "before_context_budget", "delivered"}.issubset(trace["stages"]))
        research = build_knowledge_context(store, [source["id"]], "amber", retrieval_mode="hybrid",
            retrieval_profile="research")
        self.assertEqual(research["retrieval_diagnostics"]["algorithm"], vectors.ALGORITHM)
        self.assertNotIn("lexical_weight", research["retrieval_diagnostics"])


@unittest.skipUnless(os.environ.get("EARLY_WINTER_TEST_LOCAL_EMBEDDINGS") == "1",
                     "set EARLY_WINTER_TEST_LOCAL_EMBEDDINGS=1 to test cached pretrained model")
class RealLocalEmbeddingTests(unittest.TestCase):
    def test_pretrained_chinese_paraphrase_and_cross_language(self):
        settings = {**vectors.load_settings(), "enabled": True}
        provider = vectors.FastEmbedProvider(settings, vectors.RAG_ROOT)
        # Use the real cached model but isolate test vectors from the user's index.
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as temporary:
            try:
                documents = {
                    1: ("", "客戶遲遲未付款，銷售收入已入帳，銀行帳戶卻沒有收到相應款項。", ""),
                    2: ("", "A firm can report higher earnings while customers delay settling their invoices.", ""),
                    3: ("", "The gardener waters the flowers every morning before sunrise.", ""),
                }
                for question in ("為什麼賺了錢卻收不到現金？", "Why do profits rise without money arriving from buyers?"):
                    hits, diagnostic = vectors.vector_search(question, documents, namespace="real-public-fixture",
                        settings=settings, provider=provider, cache_root=temporary)
                    self.assertTrue(hits)
                    first = max(hits, key=lambda ident: hits[ident]["score"])
                    self.assertIn(first, {1, 2})
                    self.assertEqual(diagnostic["vector_backend"], "qdrant_local")
            finally:
                vectors.close_indexes()


if __name__ == "__main__":
    unittest.main()
