"""Graph retrieval respects source boundaries, time, revocation and budgets."""
from contextlib import closing
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from memory_training.knowledge_graph import KnowledgeGraph
from memory_training.knowledge_store import KnowledgeStore
from early_winter.workbench.knowledge_chat import (
    build_knowledge_context, capture_source_snapshot, load_book_chat_message,
    save_book_chat_message, validate_source_snapshot,
)

EARLY = "2025-01-01T00:00:00+00:00"
CUTOFF = "2025-02-01T00:00:00+00:00"
LATER = "2025-03-01T00:00:00+00:00"


class KnowledgeGraphChatTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.addCleanup(self.temp.cleanup)
        self.store = KnowledgeStore(Path(self.temp.name) / "knowledge.db")
        self.graph = KnowledgeGraph(self.store)

    def source(self, text, title="來源", at=EARLY):
        with patch("memory_training.memory_agent.utc_now", return_value=at):
            source = self.store.import_source(title + ".txt", text.encode(), title)
        return source, self.store.source_detail(source["id"])["memories"][0]

    def relation(self, left, right, kind="related", *, at=EARLY, **kwargs):
        with patch("memory_training.memory_agent.utc_now", return_value=at):
            return self.graph.add_relation(left["id"], right["id"], kind,
                "來源間的人工研究標註，仍需核對原文。", **kwargs)

    @staticmethod
    def ids(context):
        return {item["memory_id"] for item in context["memories"]}

    def test_connected_counterevidence_is_recalled_with_direction_and_provenance(self):
        a, thesis = self.source("AlphaMomentum describes persistence.", "論點")
        b, counter = self.source("Execution friction reversed the observed effect.", "反例")
        relation = self.relation(counter, thesis, "contradicts")
        context = build_knowledge_context(self.store, [a["id"], b["id"]], "AlphaMomentum")
        self.assertEqual(self.ids(context), {thesis["id"], counter["id"]})
        edge = next(edge for edge in context["relations"] if edge["id"] == relation["id"])
        self.assertEqual({edge["from_id"], edge["to_id"]}, {counter["id"], thesis["id"]})
        self.assertEqual(edge["kind"], "contradicts")
        self.assertIn("不代表已驗證", context["relation_notice"])
        linked = next(item for item in context["memories"] if item["memory_id"] == counter["id"])
        self.assertEqual(linked["retrieval"]["via_memory_id"], thesis["id"])
        self.assertTrue(validate_source_snapshot(self.store, context["snapshot"]))

    def test_unselected_source_and_mixed_source_edge_never_leak(self):
        a, thesis = self.source("AlphaMomentum describes persistence.", "甲")
        b, other = self.source("PrivateOtherText", "乙")
        self.relation(thesis, other, "supports")
        only_a = build_knowledge_context(self.store, [a["id"]], "AlphaMomentum")
        self.assertEqual(self.ids(only_a), {thesis["id"]})
        self.assertEqual(only_a["relations"], [])
        self.assertNotIn("PrivateOtherText", json.dumps(only_a))
        c, secret = self.source("ForbiddenPrivateSource", "丙")
        with patch("memory_training.memory_agent.utc_now", return_value=EARLY):
            mixed = self.store.add_derived_memory("ForbiddenMixedClaim", parent_memory_ids=[other["id"], secret["id"]])
        self.relation(thesis, mixed)
        scoped = build_knowledge_context(self.store, [a["id"], b["id"]], "AlphaMomentum")
        self.assertNotIn(mixed["id"], self.ids(scoped))
        self.assertNotIn("Forbidden", json.dumps(scoped))

    def test_no_match_does_not_fill_context_with_unrelated_memories_or_summary(self):
        source, note = self.source("AlphaMomentum describes persistence.")
        ticket = self.store.begin_source_summary(source["id"])
        self.store.complete_source_summary(ticket, {"summary": "UnrelatedSummarySecret", "limitations": "", "themes": []})
        context = build_knowledge_context(self.store, [source["id"]], "UnicornAstronomy")
        self.assertEqual(context["memories"], [])
        self.assertEqual(context["relations"], [])
        self.assertNotIn("UnrelatedSummarySecret", json.dumps(context))
        for prompt in ("請給我這本書的概覽", "請依本書提供的記憶與已保存理解，整理核心觀點、限制，並引用記憶編號。"):
            overview = build_knowledge_context(self.store, [source["id"]], prompt)
            self.assertIn(note["id"], self.ids(overview))

    def test_candidates_do_not_become_evidence_until_confirmed(self):
        a, left = self.source("AlphaMomentum describes persistence.", "甲")
        b, right = self.source("Completely different words.", "乙")
        suggestion = self.relation(left, right, status="candidate", origin="keyword")
        before = build_knowledge_context(self.store, [a["id"], b["id"]], "AlphaMomentum")
        self.assertEqual(self.ids(before), {left["id"]})
        self.graph.confirm_relation(suggestion["id"])
        after = build_knowledge_context(self.store, [a["id"], b["id"]], "AlphaMomentum")
        self.assertIn(right["id"], self.ids(after))

    def test_hop_limit_and_cycles_are_bounded_and_can_be_disabled(self):
        a, first = self.source("AlphaMomentum entry point.", "甲")
        b, second = self.source("MiddleBridge concepts.", "乙")
        c, third = self.source("TerminalObservation facts.", "丙")
        self.relation(first, second)
        self.relation(second, third)
        scope = [a["id"], b["id"], c["id"]]
        one = build_knowledge_context(self.store, scope, "AlphaMomentum", max_hops=1)
        two = build_knowledge_context(self.store, scope, "AlphaMomentum", max_hops=2)
        self.assertEqual(self.ids(one), {first["id"], second["id"]})
        self.assertEqual(self.ids(two), {first["id"], second["id"], third["id"]})
        self.relation(third, first)
        cycle = build_knowledge_context(self.store, scope, "AlphaMomentum", max_hops=2, max_memories=2)
        self.assertLessEqual(len(cycle["memories"]), 2)
        self.assertEqual(len(cycle["memories"]), len(self.ids(cycle)))
        plain = build_knowledge_context(self.store, scope, "AlphaMomentum", include_relations=False)
        self.assertEqual(self.ids(plain), {first["id"]})
        self.assertEqual(plain["relations"], [])

    def test_connected_counterevidence_is_promoted_even_when_it_already_matches(self):
        source, first = self.source("AlphaMomentum AlphaMomentum AlphaMomentum central claim.")
        with patch("memory_training.memory_agent.utc_now", return_value=EARLY):
            for index in range(4):
                self.store.add_memory(source["id"], f"AlphaMomentum ordinary observation {index}.")
            counter = self.store.add_memory(source["id"], "AlphaMomentum important counterexample.")
        self.relation(first, counter, "contradicts")
        context = build_knowledge_context(self.store, [source["id"]], "AlphaMomentum")
        self.assertEqual(context["memories"][0]["memory_id"], first["id"])
        self.assertEqual(context["memories"][1]["memory_id"], counter["id"])

    def test_new_relationship_and_late_confirmation_are_hidden_at_old_cutoff(self):
        a, left = self.source("AlphaMomentum entry point.", "甲")
        b, right = self.source("Independent counterexample.", "乙")
        self.relation(left, right, at=LATER)
        old = build_knowledge_context(self.store, [a["id"], b["id"]], "AlphaMomentum", as_of=CUTOFF)
        self.assertEqual(self.ids(old), {left["id"]})
        self.assertEqual(old["relations"], [])
        self.assertEqual(old["snapshot"]["as_of"], CUTOFF)
        self.assertIn("不重建", old["time_scope"])
        c, third = self.source("Another unrelated finding.", "丙")
        edge = self.relation(left, third, status="candidate", origin="keyword")
        with patch("memory_training.memory_agent.utc_now", return_value=LATER):
            self.graph.confirm_relation(edge["id"])
        confirmed_late = build_knowledge_context(self.store, [a["id"], c["id"]], "AlphaMomentum", as_of=CUTOFF)
        self.assertEqual(self.ids(confirmed_late), {left["id"]})

    def test_historical_context_excludes_late_sources_edits_and_understandings(self):
        source, note = self.source("AlphaMomentum original fact.", "早期來源")
        future, _ = self.source("FuturePrivateSourceBody", "FuturePrivateSourceTitle", at=LATER)
        with patch("memory_training.memory_agent.utc_now", return_value=LATER):
            ticket = self.store.begin_memory_learning(note["id"])
            self.store.complete_memory_learning(ticket, {"summary": "FutureUnderstandingSecret",
                "source_quote": "AlphaMomentum", "conditions": "", "limitations": "", "research_use": ""})
            ticket = self.store.begin_source_summary(source["id"])
            self.store.complete_source_summary(ticket, {"summary": "FutureSummarySecret", "limitations": "", "themes": []})
        old = build_knowledge_context(self.store, [source["id"], future["id"]], "AlphaMomentum", as_of=CUTOFF)
        self.assertEqual(self.ids(old), {note["id"]})
        self.assertNotIn("Future", json.dumps(old))
        self.assertEqual(old["books"][0]["ready_count"], 0)
        with patch("memory_training.memory_agent.utc_now", return_value=LATER):
            self.store.update_memory(note["id"], "FutureEditedAlphaMomentum", title="FutureEditedTitle")
        edited = build_knowledge_context(self.store, [source["id"]], "AlphaMomentum", as_of=CUTOFF)
        self.assertEqual(edited["memories"], [])
        self.assertNotIn("Future", json.dumps(edited))

    def test_relation_removal_revokes_old_chat_and_late_model_write(self):
        a, left = self.source("AlphaMomentum entry point.", "甲")
        b, right = self.source("Independent evidence.", "乙")
        edge = self.relation(left, right)
        context = build_knowledge_context(self.store, [a["id"], b["id"]], "AlphaMomentum")
        ref = save_book_chat_message(self.store, context["snapshot"], "GraphDependentResponseSecret")
        self.graph.remove_relation(edge["id"])
        self.assertFalse(validate_source_snapshot(self.store, context["snapshot"]))
        self.assertEqual(load_book_chat_message(self.store, ref["run_id"])["status"], "stale")
        with self.assertRaises(ValueError):
            save_book_chat_message(self.store, context["snapshot"], "LateGraphDependentResponse")
        with closing(self.store._open()) as db:
            self.assertNotIn("GraphDependentResponseSecret", db.execute("SELECT body FROM runs WHERE id=?", (ref["run_id"],)).fetchone()[0])

    def test_memory_edit_and_source_delete_stop_relation_recall(self):
        a, left = self.source("AlphaMomentum entry point.", "甲")
        b, right = self.source("Independent evidence.", "乙")
        self.relation(left, right)
        self.store.update_memory(right["id"], "EditedIndependentEvidence")
        after_edit = build_knowledge_context(self.store, [a["id"], b["id"]], "AlphaMomentum")
        self.assertEqual(self.ids(after_edit), {left["id"]})
        self.assertEqual(after_edit["relations"], [])
        self.store.delete_source(b["id"])
        after_delete = build_knowledge_context(self.store, [a["id"]], "AlphaMomentum")
        self.assertEqual(after_delete["relations"], [])
        self.assertNotIn("Independent", json.dumps(after_delete))

    def test_budget_contains_only_relations_with_delivered_endpoints(self):
        a, left = self.source("AlphaMomentum " + "large original text " * 300, "甲")
        b, right = self.source("Independent evidence " * 300, "乙")
        self.relation(left, right, "qualifies")
        for budget in (3000, 4500, 9000):
            context = build_knowledge_context(self.store, [a["id"], b["id"]], "AlphaMomentum", max_chars=budget)
            encoded = json.dumps(context, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
            self.assertLessEqual(len(encoded), budget)
            self.assertTrue(validate_source_snapshot(self.store, context["snapshot"]))
            ids = self.ids(context)
            for edge in context["relations"]:
                self.assertTrue({edge["from_id"], edge["to_id"]}.issubset(ids))

    def test_derived_provenance_recalls_original_and_old_knowledge_does_not_decay(self):
        source, original = self.source("Original source observation.", "來源")
        with patch("memory_training.memory_agent.utc_now", return_value=EARLY):
            derived = self.store.add_derived_memory("AlphaMomentum research hypothesis.", parent_memory_ids=[original["id"]])
        context = build_knowledge_context(self.store, [source["id"]], "AlphaMomentum")
        self.assertEqual(self.ids(context), {original["id"], derived["id"]})
        self.assertEqual(context["memories"][0]["memory_id"], original["id"])
        self.assertTrue(any(edge["kind"] == "derived_from" for edge in context["relations"]))

    def test_v1_snapshot_still_reads_and_v2_cutoff_cannot_be_forged(self):
        source, _ = self.source("AlphaMomentum entry point.")
        current = capture_source_snapshot(self.store, [source["id"]])
        legacy = {"version": 1, "sources": current["sources"], "memories": []}
        legacy["fingerprint"] = hashlib.sha256(json.dumps(legacy, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False).encode()).hexdigest()
        self.assertTrue(validate_source_snapshot(self.store, legacy))
        ref = save_book_chat_message(self.store, legacy, "Legacy content")
        self.assertEqual(load_book_chat_message(self.store, ref["run_id"])["status"], "ready")
        forged = deepcopy(current)
        forged["as_of"] = CUTOFF
        self.assertFalse(validate_source_snapshot(self.store, forged))

    def test_cutoff_before_all_sources_produces_empty_but_saveable_context(self):
        source, _ = self.source("FutureSourceSecret", "FutureTitleSecret", at=LATER)
        context = build_knowledge_context(self.store, [source["id"]], "FutureSourceSecret", as_of=CUTOFF)
        self.assertEqual(context["books"], [])
        self.assertEqual(context["memories"], [])
        self.assertEqual(context["relations"], [])
        self.assertNotIn("Secret", json.dumps(context))
        self.assertTrue(validate_source_snapshot(self.store, context["snapshot"]))
        ref = save_book_chat_message(self.store, context["snapshot"], "截止時間前沒有可用資料。")
        self.assertEqual(load_book_chat_message(self.store, ref["run_id"])["status"], "ready")

    def test_unrelated_relation_and_pending_suggestion_do_not_revoke_snapshot(self):
        a, left = self.source("AlphaMomentum entry point.", "甲")
        b, right = self.source("IndependentEvidence", "乙")
        c, other = self.source("OtherPrivateSource", "丙")
        scoped = build_knowledge_context(self.store, [a["id"]], "AlphaMomentum")
        self.relation(right, other)
        self.assertTrue(validate_source_snapshot(self.store, scoped["snapshot"]))
        pair = build_knowledge_context(self.store, [a["id"], b["id"]], "AlphaMomentum")
        edge = self.relation(left, right, status="candidate", origin="keyword")
        self.assertTrue(validate_source_snapshot(self.store, pair["snapshot"]))
        self.graph.confirm_relation(edge["id"])
        self.assertFalse(validate_source_snapshot(self.store, pair["snapshot"]))


if __name__ == "__main__":
    unittest.main()
