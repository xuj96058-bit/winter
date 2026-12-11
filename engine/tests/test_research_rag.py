"""Offline integration tests: relevance never replaces source/time validation."""
from contextlib import closing
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "tests"), str(ROOT / "modules/news")]
from memory_training import memory_agent as memory
from memory_training.knowledge_store import KnowledgeStore
from memory_training.knowledge_graph import KnowledgeGraph
from early_winter.research_engine import discover_candidates
from early_winter.research_knowledge import (build_research_context, knowledge_receipt,
    research_query, validate_research_receipt)
from early_winter.research_methods import select_method_plan, execute_method_plan
from early_winter.research_store import ResearchStore
from early_winter.research_workflow import analyze_case, candidate_list, register_case
from early_winter.workbench.news_knowledge import NewsKnowledgeBridge
from test_research_methods import source, case, ASOF


def fake_vectors(query, documents, **kwargs):
    """Inject similarity scores, exercising the real shared rank/receipt path."""
    return ({ident: {"score": .99 if ident == 3 else .9, "field": "original", "start": 0,
                     "end": max(1, min(len(fields[1]), 120))} for ident, fields in documents.items()},
            {"embedding_model": "synthetic-multilingual-fixture", "rrf_k": 60})


class ResearchRagTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.path = self.folder / "knowledge.db"
        self.knowledge = KnowledgeStore(self.path)
        with patch.object(memory, "utc_now", return_value="2024-01-01T00:00:00+00:00"):
            self.book = self.knowledge.import_source("method.txt",
                "BOOK-PRIVATE-MARKER 資本開支必須核對現金流、需求及交付時點；不把投資當作最終付費。".encode(), "Private title")
            self.note = self.knowledge.source_detail(self.book["id"])["memories"][0]
            self.old_case = self.knowledge.add_derived_memory(
                "CASE-PRIVATE-MARKER 過去需求增加但現金回款尚未證實。", parent_memory_ids=[self.note["id"]], kind="hypothesis")
            self.other_case = self.knowledge.add_derived_memory(
                "假說：需求增長必然使交付與現金同步改善。", parent_memory_ids=[self.note["id"]], kind="hypothesis")
            self.counter = self.knowledge.add_derived_memory(
                "COUNTER-PRIVATE-MARKER 需求增長時，驗收延後曾造成現金回收落後。", parent_memory_ids=[self.note["id"]], kind="observation")
            KnowledgeGraph(self.knowledge).add_relation(self.other_case["id"], self.counter["id"],
                                                       "contradicts", "交付與現金時點需要分開核對。")
        self.research = ResearchStore(self.folder / "research.sqlite3")
        self.addCleanup(self.research.close)
        self.sources = [self.research.add_source(source())]
        self.draft = {**case(), "id": "rag-fixture", "mode": "historical_replay", "title": "Demand and cash research",
            "hypothesis": "Demand needs evidence of delivery and cash realization.",
            "counterargument": "Acceptance and payment may be delayed.", "source_ids": ["s1"],
            "analyst_profile": "william_ape_v2", "analyst_method_ids": ["wk03", "wk04", "wk11"]}
        self.options = {"knowledge_store": self.knowledge, "knowledge_source_ids": [self.book["id"]],
                        "retrieval_mode": "hybrid"}
        self.vector_patch = patch("early_winter.workbench.knowledge_vectors.vector_search", side_effect=fake_vectors)
        self.vector_mock = self.vector_patch.start()
        self.addCleanup(self.vector_patch.stop)
        no_network = patch("socket.socket.connect", side_effect=AssertionError("offline fixture"))
        no_network.start()
        self.addCleanup(no_network.stop)

    def context(self, **changes):
        return build_research_context(research_query(self.draft, self.sources), as_of=ASOF,
                                      **{**self.options, **changes})

    def test_analyze_and_register_use_roles_without_copying_book_prose(self):
        before = hashlib.sha256(self.path.read_bytes()).hexdigest()
        result = analyze_case(self.draft, self.sources, **self.options)
        roles = {ref["role"] for ref in result["knowledge_retrieval"]["refs"]}
        self.assertEqual(roles, {"methods", "cases", "counterexamples"})
        actions = result["analyst_methods"]["result"]["actions"]
        self.assertTrue(any(row["action"] == "review_knowledge_cases" for row in actions))
        self.assertTrue(any(row["action"] == "review_knowledge_counterexamples" for row in actions))
        # The unchanged executable method still reports missing capacity data.
        capacity = next(row for row in result["analyst_methods"]["result"]["results"] if row["method_id"] == "wk03")
        self.assertEqual(capacity["status"], "unresolved")
        saved = register_case(self.research, self.draft, **self.options)
        replay = analyze_case(saved, saved["source_snapshots"], knowledge_db_path=self.path)
        self.assertEqual(saved["analyst_methods"], replay["analyst_methods"])
        self.assertEqual(saved["knowledge_retrieval"], replay["knowledge_retrieval"])
        self.assertEqual(register_case(self.research, self.draft, **self.options)["version"], 1)
        with closing(sqlite3.connect(self.folder / "research.sqlite3")) as db:
            text = "\n".join(db.iterdump())
        for secret in ("BOOK-PRIVATE-MARKER", "CASE-PRIVATE-MARKER", "COUNTER-PRIVATE-MARKER", "Private title"):
            self.assertNotIn(secret, text)
        self.assertEqual(before, hashlib.sha256(self.path.read_bytes()).hexdigest())

    def test_receipt_is_revoked_after_edit_and_does_not_reuse_stale_case(self):
        result = analyze_case(self.draft, self.sources, **self.options)
        self.assertTrue(validate_research_receipt(result["knowledge_retrieval"], knowledge_store=self.knowledge))
        self.knowledge.update_memory(self.note["id"], "修訂內容", expected_revision=self.note["revision"])
        self.assertFalse(validate_research_receipt(result["knowledge_retrieval"], knowledge_store=self.knowledge))
        with self.assertRaisesRegex(ValueError, "已更新|移除"):
            analyze_case(result, self.sources, knowledge_store=self.knowledge)

    def test_saved_selection_replays_without_current_model_or_mode(self):
        saved = register_case(self.research, self.draft, **self.options)
        self.vector_mock.reset_mock()
        self.vector_mock.side_effect = AssertionError("replay must not invoke a new encoder")
        with patch.dict("os.environ", {"EARLY_WINTER_RETRIEVAL_MODE": "bm25"}):
            replay = analyze_case(saved, saved["source_snapshots"], knowledge_db_path=self.path, retrieval_mode="bm25")
        self.assertEqual(saved["analyst_methods"], replay["analyst_methods"])
        self.vector_mock.assert_not_called()
        modified = deepcopy(saved); modified["hypothesis"] += " Changed research question."
        with self.assertRaisesRegex(ValueError, "研究問題"):
            analyze_case(modified, modified["source_snapshots"], knowledge_db_path=self.path)

    def test_unrelated_append_does_not_revoke_frozen_material_but_source_deletion_does(self):
        result = analyze_case(self.draft, self.sources, **self.options)
        self.knowledge.add_derived_memory("不相關的新研究，不修改原方法。", source_ids=[self.book["id"]])
        self.assertTrue(validate_research_receipt(result["knowledge_retrieval"], knowledge_store=self.knowledge))
        self.knowledge.delete_source(self.book["id"])
        self.assertFalse(validate_research_receipt(result["knowledge_retrieval"], knowledge_store=self.knowledge))

    def test_removing_a_used_contradiction_revokes_its_review_receipt(self):
        result = analyze_case(self.draft, self.sources, **self.options)
        receipt = result["knowledge_retrieval"]
        relation_id = next(edge["id"] for edge in receipt["scope_versions"]["relations"] if type(edge["id"]) is int)
        KnowledgeGraph(self.knowledge).remove_relation(relation_id)
        self.assertFalse(validate_research_receipt(receipt, knowledge_store=self.knowledge))

    def test_same_canonical_book_can_append_and_retry_without_self_revocation(self):
        from test_research_analyst_integration import AnalystResearchIntegrationTests
        from early_winter import research_book
        from early_winter.research_workflow import sync_to_book, _digest
        fixture = AnalystResearchIntegrationTests()
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        # Fixture-only timestamps make original canonical material available at
        # the historical cutoff. Newly appended research remains later material.
        with closing(sqlite3.connect(fixture.path)) as db, db:
            for table, column in (("notes", "created"), ("knowledge_sources", "created_at"),
                ("knowledge_memory_state", "updated_at"), ("knowledge_memory_learning", "updated_at"),
                ("knowledge_source_learning", "updated_at")):
                db.execute(f"UPDATE {table} SET {column}=?", ("2024-01-01T00:00:00+00:00",))
        saved = register_case(fixture.research, fixture.draft, knowledge_store=fixture.knowledge,
            knowledge_source_ids=[research_book.CANONICAL_SOURCE_ID], retrieval_mode="hybrid")
        self.assertTrue(saved["knowledge_retrieval"]["refs"])
        first = sync_to_book(fixture.research, saved["id"], db_path=fixture.path)
        self.assertTrue(first["stage_verified"])
        before = _digest(fixture.path)
        second = sync_to_book(fixture.research, saved["id"], db_path=fixture.path)
        self.assertEqual(second["case"]["added_count"], 0)
        self.assertEqual(before, _digest(fixture.path))

    def test_supplied_context_cannot_forge_prose_or_expand_scope(self):
        context = self.context()
        context["methods"][0]["text"] = "FORGED-UNSOURCED-TEXT"
        fresh = self.context(knowledge_context=context)
        self.assertNotIn("FORGED-UNSOURCED-TEXT", json.dumps(fresh))
        with self.assertRaisesRegex(ValueError, "截止時間"):
            build_research_context(research_query(self.draft, self.sources), as_of="2025-07-01T00:00:00+00:00",
                                  **self.options, knowledge_context=context)
        with self.assertRaisesRegex(ValueError, "來源"):
            self.context(knowledge_source_ids=["unselected"], knowledge_context=context)

    def test_time_and_complete_provenance_filter_precede_vectors(self):
        with patch.object(memory, "utc_now", return_value="2025-07-01T00:00:00+00:00"):
            late = self.knowledge.add_derived_memory("FUTURE-SECRET 需求現金", parent_memory_ids=[self.note["id"]])
        with patch.object(memory, "utc_now", return_value="2024-01-01T00:00:00+00:00"):
            other = self.knowledge.import_source("other.txt", "UNSELECTED-SECRET".encode())
            mixed = self.knowledge.add_derived_memory("MIXED-SECRET", source_ids=[self.book["id"], other["id"]])
        self.vector_mock.reset_mock()
        context = self.context()
        refs = knowledge_receipt(context)["refs"]
        self.assertFalse({late["id"], mixed["id"]} & {ref["memory_id"] for ref in refs})
        encoded_calls = str(self.vector_mock.call_args_list)
        self.assertNotIn("FUTURE-SECRET", encoded_calls)
        self.assertNotIn("MIXED-SECRET", encoded_calls)
        self.assertNotIn("UNSELECTED-SECRET", encoded_calls)
        self.assertIn("不重建", context["time_scope"])

    def test_bm25_control_does_not_invoke_vectors_or_relax_requested_methods(self):
        self.vector_mock.reset_mock()
        plan = select_method_plan(self.sources, "ai_infrastructure", ASOF, requested_method_ids=["wk03"], retrieval_mode="bm25")
        self.assertEqual([row["method_id"] for row in plan["selected"]], ["wk03"])
        self.assertEqual(plan["retrieval_diagnostics"]["effective_mode"], "bm25")
        self.assertEqual(execute_method_plan(plan, self.sources, self.draft, ASOF)["status"], "needs_evidence")
        self.vector_mock.assert_not_called()
        auto = select_method_plan(self.sources, "ai_infrastructure", ASOF, retrieval_mode="hybrid")
        self.assertTrue({"wk04", "wk11"} <= {row["method_id"] for row in auto["selected"]})

    def test_cross_news_similarity_is_a_time_checked_question_not_causality(self):
        rows = [source("one", text="客戶已預訂算力。", entities=[], drivers=[]),
                source("two", text="A utility awaits permission to connect a new facility.", entities=[], drivers=[]),
                source("late", text="FUTURE-EVENT", published_at="2025-07-01T00:00:00+00:00", entities=[], drivers=[])]
        self.assertEqual(discover_candidates(rows, "ai_infrastructure", ASOF, retrieval_mode="bm25"), [])
        self.vector_mock.reset_mock()
        results = discover_candidates(rows, "ai_infrastructure", ASOF, retrieval_mode="hybrid")
        self.assertEqual(len(results), 1)
        result = results[0]
        self.assertEqual(set(result["source_ids"]), {"one", "two"})
        self.assertTrue(result["requires_review"])
        self.assertEqual(result["relation"]["value"], "unverified")
        self.assertEqual(len(result["source_checks"]), 2)
        self.assertNotIn("FUTURE-EVENT", str(self.vector_mock.call_args_list))
        duplicate = deepcopy(rows[1]); duplicate.update(id="copy", origin_id=rows[0]["origin_id"])
        self.assertEqual(discover_candidates([rows[0], duplicate], "ai_infrastructure", ASOF, retrieval_mode="hybrid"), [])

    def test_empty_discovery_preserves_fallback_diagnostics(self):
        from early_winter.workbench.knowledge_vectors import VectorUnavailable
        rows = [source("first", text="A facility awaits inspection.", entities=[], drivers=[]),
                source("second", text="某項設施仍待驗收。", entities=[], drivers=[])]
        diagnostics = {}
        with patch("early_winter.workbench.knowledge_vectors.vector_search", side_effect=VectorUnavailable("index_busy")):
            results = discover_candidates(rows, "ai_infrastructure", ASOF, retrieval_mode="hybrid", diagnostics=diagnostics)
        self.assertEqual(results, [])
        self.assertEqual(diagnostics["effective_mode"], "bm25")
        self.assertEqual(diagnostics["fallback_reason"], "index_busy")

    def test_rule_candidates_without_knowledge_still_return_scan_fallback(self):
        from early_winter.workbench.knowledge_vectors import VectorUnavailable
        self.research.add_source(source("rules-demand", text="Demand orders increased.", entities=["SYNTHETIC"], drivers=[]))
        self.research.add_source(source("rules-capacity", text="Delivery capacity is constrained.", entities=["SYNTHETIC"], drivers=[]))
        diagnostics = {}
        with patch("early_winter.workbench.knowledge_vectors.vector_search", side_effect=VectorUnavailable("index_busy")):
            results = candidate_list(self.research, "ai_infrastructure", ASOF, retrieval_mode="hybrid", diagnostics=diagnostics)
        self.assertTrue(results)
        self.assertEqual(diagnostics["fallback_reason"], "index_busy")
        self.assertTrue(all("knowledge_retrieval" not in result for result in results))
        self.assertTrue(all(result["method_plan"]["retrieval_diagnostics"]["effective_mode"] == "bm25" for result in results))

    def test_candidate_list_really_uses_knowledge_roles(self):
        self.research.add_source(source("related", text="Delivery capacity is constrained.", entities=["EXAMPLE"], drivers=["compute_delivery"]))
        results = candidate_list(self.research, "ai_infrastructure", ASOF, **self.options)
        self.assertTrue(results)
        self.assertTrue(results[0]["knowledge_retrieval"]["refs"])
        self.assertTrue(results[0]["knowledge_review_actions"])
        self.assertNotIn("BOOK-PRIVATE-MARKER", json.dumps(results))

    def test_news_bridge_preserves_roles_and_news_validator_rejects_case_as_fact(self):
        with patch("dotenv.load_dotenv"):
            from early_winter_news.event_analysis import prepare_method_context, method_context_fingerprint
        bridge = NewsKnowledgeBridge(self.knowledge, [self.book["id"]], retrieval_mode="hybrid")
        raw = bridge.retrieve("Demand cash delivery 需求現金交付", as_of=ASOF)
        packet = prepare_method_context(raw)
        self.assertTrue(packet["methods"])
        self.assertTrue(packet["cases"])
        self.assertTrue(packet["counterexamples"])
        self.assertEqual(packet["as_of"], ASOF)
        original = method_context_fingerprint(packet)
        changed = deepcopy(packet); changed["cases"][0]["source_excerpt"] += "changed"
        self.assertNotEqual(original, method_context_fingerprint(changed))
        forged = deepcopy(raw)
        forged["methods"].append(forged["cases"].pop())
        with self.assertRaisesRegex(ValueError, "內容類型"):
            prepare_method_context(forged)


if __name__ == "__main__":
    unittest.main()
