"""Live star-map projections preserve source boundaries and display budgets."""
from contextlib import closing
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
from early_winter.workbench.knowledge_constellation import build_constellation

EARLY = "2025-01-01T00:00:00+00:00"
LATE = "2025-03-01T00:00:00+00:00"


class ConstellationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="constellation-", dir=ROOT / "tests")
        self.addCleanup(self.temp.cleanup)
        self.store = KnowledgeStore(Path(self.temp.name) / "knowledge.db")
        self.graph = KnowledgeGraph(self.store)
        self.a, self.one = self.source("AlphaOne", "甲書")
        self.b, self.two = self.source("BetaTwo", "乙書")
        self.three = self.store.add_memory(self.b["id"], "GammaThree")
        self.four = self.store.add_memory(self.b["id"], "DeltaFour")

    def source(self, text, title):
        with patch("memory_training.memory_agent.utc_now", return_value=EARLY):
            source = self.store.import_source(title + ".txt", text.encode(), title)
        return source, self.store.source_detail(source["id"])["memories"][0]

    def link(self, left, right, kind="related", **kwargs):
        return self.graph.add_relation(left["id"], right["id"], kind, "可追溯的研究關係", **kwargs)

    def ids(self, data):
        return {node["id"] for node in data["nodes"]}

    def test_whole_graph_includes_real_links_isolates_and_plain_text_titles(self):
        self.link(self.one, self.two)
        data = build_constellation(self.store)
        self.assertEqual(data["visible"], {"nodes": 4, "edges": 1, "isolated": 2})
        self.assertEqual(data["available"], data["totals"])
        self.assertFalse(data["truncated"])
        first = next(node for node in data["nodes"] if node["id"] == self.one["id"])
        self.assertEqual(first["source_titles"], ["甲書"])
        self.assertEqual(first["text_preview"], "AlphaOne")

    def test_empty_scope_is_empty_and_mixed_sources_cannot_leak(self):
        mixed = self.store.add_derived_memory("MixedSecret", parent_memory_ids=[self.one["id"], self.two["id"]])
        self.link(self.one, mixed)
        only_a = build_constellation(self.store, source_ids=[self.a["id"]])
        self.assertEqual(self.ids(only_a), {self.one["id"]})
        self.assertEqual(only_a["edges"], [])
        self.assertNotIn("MixedSecret", json.dumps(only_a))
        empty = build_constellation(self.store, source_ids=[])
        self.assertEqual(empty["visible"], {"nodes": 0, "edges": 0, "isolated": 0})
        self.assertEqual(empty["sources"], [])

    def test_candidates_are_optional_and_kind_filter_changes_connections(self):
        self.link(self.one, self.two, status="candidate")
        self.link(self.two, self.three, "supports")
        default = build_constellation(self.store)
        self.assertEqual(len(default["edges"]), 1)
        chosen = build_constellation(self.store, statuses=["candidate"], kinds=["related"])
        self.assertEqual(chosen["edges"][0]["status"], "candidate")
        self.assertEqual(chosen["edges"][0]["kind"], "related")
        self.assertEqual(build_constellation(self.store, kinds=[])["visible"]["edges"], 0)

    def test_search_keeps_hits_and_bounded_neighbors_without_unrelated_filler(self):
        self.link(self.one, self.two)
        self.link(self.two, self.three)
        self.link(self.three, self.four)
        near = build_constellation(self.store, query="alpha", hops=1)
        self.assertEqual(self.ids(near), {self.one["id"], self.two["id"]})
        self.assertEqual({node["id"] for node in near["nodes"] if node["matched"]}, {self.one["id"]})
        two_hops = build_constellation(self.store, query="ALPHA", hops=2)
        self.assertEqual(self.ids(two_hops), {self.one["id"], self.two["id"], self.three["id"]})
        self.assertEqual(build_constellation(self.store, query="unknown")["nodes"], [])
        source_title = build_constellation(self.store, query="甲書", hops=0)
        self.assertEqual(self.ids(source_title), {self.one["id"]})

    def test_explicit_focus_takes_precedence_over_search_and_stale_focus_is_empty(self):
        self.link(self.one, self.two)
        self.link(self.two, self.three)
        result = build_constellation(self.store, focus_id=self.one["id"], query="Delta", hops=1)
        self.assertEqual(self.ids(result), {self.one["id"], self.two["id"]})
        self.assertEqual(build_constellation(self.store, focus_id=99999)["nodes"], [])

    def test_caps_are_deterministic_prioritize_focus_and_never_leave_dangling_edges(self):
        self.link(self.one, self.two)
        self.link(self.two, self.three)
        self.link(self.three, self.one)
        self.link(self.one, self.three, "supports")
        kwargs = dict(focus_id=self.three["id"], hops=2, max_nodes=2, max_edges=1)
        a = build_constellation(self.store, **kwargs)
        b = build_constellation(self.store, **kwargs)
        self.assertEqual(a, b)
        self.assertIn(self.three["id"], self.ids(a))
        self.assertEqual((len(a["nodes"]), len(a["edges"])), (2, 1))
        self.assertTrue(a["truncated"])
        self.assertEqual(a["totals"], {"nodes": 3, "edges": 4, "isolated": 0})
        for edge in a["edges"]:
            self.assertTrue({edge["from_id"], edge["to_id"]}.issubset(self.ids(a)))
        self.assertEqual(sum(node["degree"] for node in a["nodes"]), 2 * len(a["edges"]))

    def test_hide_isolated_removes_orphans_after_edge_cap(self):
        self.link(self.one, self.two)
        self.link(self.three, self.four)
        result = build_constellation(self.store, include_isolated=False, max_edges=1)
        self.assertEqual(result["visible"], {"nodes": 2, "edges": 1, "isolated": 0})
        self.assertTrue(result["truncated"])
        self.assertEqual(build_constellation(self.store, include_isolated=False, max_edges=0)["nodes"], [])

    def test_focus_cap_keeps_nearest_path_before_distant_search_highlight(self):
        self.link(self.one, self.two)
        self.link(self.two, self.three)
        result = build_constellation(self.store, focus_id=self.one["id"], query="Gamma",
                                     hops=2, max_nodes=2)
        self.assertEqual(self.ids(result), {self.one["id"], self.two["id"]})
        self.assertEqual(len(result["edges"]), 1)

    def test_source_delete_and_revision_invalidation_remove_stale_edges(self):
        self.link(self.one, self.two)
        self.store.update_memory(self.one["id"], "ChangedContent")
        changed = build_constellation(self.store)
        self.assertEqual(changed["edges"], [])
        self.assertNotIn("AlphaOne", json.dumps(changed))
        self.store.delete_source(self.b["id"])
        deleted = build_constellation(self.store)
        self.assertEqual(self.ids(deleted), {self.one["id"]})
        self.assertNotIn("BetaTwo", json.dumps(deleted))

    def test_historical_cutoff_excludes_new_edges_and_current_revised_text(self):
        with patch("memory_training.memory_agent.utc_now", return_value=LATE):
            self.link(self.one, self.two)
        old = build_constellation(self.store, as_of="2025-02-01T00:00:00+00:00")
        self.assertEqual(self.ids(old), {self.one["id"], self.two["id"]})
        self.assertEqual(old["edges"], [])
        with patch("memory_training.memory_agent.utc_now", return_value=LATE):
            self.store.update_memory(self.one["id"], "NewlyRevisedSecret")
        old = build_constellation(self.store, as_of="2025-02-01T00:00:00+00:00")
        self.assertEqual(self.ids(old), {self.two["id"]})
        self.assertNotIn("NewlyRevisedSecret", json.dumps(old))

    def test_reads_share_transaction_and_never_open_mutating_store(self):
        import early_winter.workbench.knowledge_constellation as projection
        original = projection._relations
        transactions = []
        def read(db, *args, **kwargs):
            transactions.append(db.in_transaction)
            return original(db, *args, **kwargs)
        before = self.store.path.read_bytes()
        with patch.object(self.store, "_open", side_effect=AssertionError("must remain read-only")):
            with patch.object(projection, "_relations", side_effect=read):
                build_constellation(self.store)
        self.assertEqual(transactions, [True])
        self.assertEqual(before, self.store.path.read_bytes())

    def test_source_table_reads_stay_bounded_as_graph_grows(self):
        # Source rows can hold multi-megabyte originals. A graph read must not
        # revisit those rows for every node or again for every relation endpoint.
        extra = [self.store.add_memory(self.a["id"], f"Extra memory {index}")
                 for index in range(12)]
        chain = [self.one, self.two, *extra]
        for left, right in zip(chain, chain[1:]):
            self.link(left, right)
        self.store.add_derived_memory("Mixed provenance", parent_memory_ids=[self.one["id"], self.two["id"]])
        statements = []
        original_read = KnowledgeGraph._read

        def traced_read(graph):
            db = original_read(graph)
            db.set_trace_callback(statements.append)
            return db

        with patch.object(KnowledgeGraph, "_read", new=traced_read):
            result = build_constellation(self.store)
        self.assertEqual(result["visible"]["nodes"], 17)
        self.assertEqual(result["visible"]["edges"], 15)
        source_reads = [sql for sql in statements
                        if any(clause in " ".join(sql.upper().split())
                               for clause in ("FROM KNOWLEDGE_SOURCES", "JOIN KNOWLEDGE_SOURCES"))]
        self.assertGreater(len(source_reads), 0)
        self.assertLessEqual(len(source_reads), 3, source_reads)

    def test_snapshot_lookup_matches_legacy_for_scope_time_and_deletion(self):
        import early_winter.workbench.knowledge_constellation as projection
        with patch("memory_training.memory_agent.utc_now", return_value=LATE):
            future = self.store.import_source("future.txt", b"Later source", "Later source")
            future_memory = self.store.source_detail(future["id"])["memories"][0]
            mixed = self.store.add_derived_memory("Mixed source content", parent_memory_ids=[
                self.one["id"], self.two["id"], future_memory["id"]])
            self.link(self.one, mixed)
        original_endpoint, original_relations = projection._endpoint, projection._relations

        def legacy_endpoint(db, note_id, cache, **kwargs):
            return original_endpoint(db, note_id, cache)

        def legacy_relations(db, *args, **kwargs):
            kwargs.pop("source_metadata", None)
            kwargs.pop("endpoint_cache", None)
            return original_relations(db, *args, **kwargs)

        def compare(**kwargs):
            current = build_constellation(self.store, **kwargs)
            with patch.object(projection, "_endpoint", new=legacy_endpoint), \
                    patch.object(projection, "_relations", new=legacy_relations):
                legacy = build_constellation(self.store, **kwargs)
            self.assertEqual(current, legacy)
            return current

        self.assertIn(mixed["id"], self.ids(compare()))
        self.assertNotIn(mixed["id"], self.ids(compare(source_ids=[self.a["id"]])))
        historical = compare(as_of="2025-02-01T00:00:00+00:00")
        self.assertNotIn(future_memory["id"], self.ids(historical))
        self.assertNotIn(mixed["id"], self.ids(historical))
        self.store.delete_source(self.b["id"])
        deleted = compare()
        self.assertNotIn(self.two["id"], self.ids(deleted))
        self.assertNotIn(mixed["id"], self.ids(deleted))

    def test_inferred_edge_retains_evidence_and_status_without_promotion(self):
        self.graph.add_inferred_relations([{
            "from_id": self.one["id"], "to_id": self.two["id"],
            "from_revision": 1, "to_revision": 1, "kind": "related", "reason": "Agent relationship",
            "from_quote": "AlphaOne", "to_quote": "BetaTwo", "conditions": "Needs validation", "confidence": .9,
        }], provider="deepseek", model="deepseek-chat")
        edge = build_constellation(self.store)["edges"][0]
        self.assertEqual((edge["status"], edge["origin"]), ("inferred", "agent"))
        self.assertEqual(edge["inference"]["from_quote"], "AlphaOne")

    def test_invalid_display_filters_are_rejected(self):
        for kwargs in ({"max_nodes": True}, {"max_edges": -1}, {"focus_id": True},
                       {"hops": 3}, {"statuses": ["deleted"]}, {"kinds": "related"},
                       {"query": "x" * 301}, {"include_isolated": 1}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                build_constellation(self.store, **kwargs)


if __name__ == "__main__":
    unittest.main()
