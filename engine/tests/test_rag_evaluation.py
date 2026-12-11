"""Metric and fairness checks use no embeddings, API or private records."""
import importlib.util
from pathlib import Path
import unittest

SPEC = importlib.util.spec_from_file_location("rag_eval", Path(__file__).resolve().parents[1] / "scripts/evaluate_hybrid_retrieval.py")
evaluate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(evaluate)


class RagEvaluationTests(unittest.TestCase):
    def test_known_ranking_and_duplicate_ids(self):
        score = evaluate.score_ranking([9, 2, 2, 3], {2: 2, 3: 1, 4: 1}, k=3, groups=[[2], [3, 4]])
        self.assertEqual(score["hit_at_k"], 1)
        self.assertAlmostEqual(score["annotated_recall_at_k"], 2 / 3)
        self.assertEqual(score["mrr_at_k"], .5)
        self.assertEqual(score["evidence_group_coverage"], 1)
        self.assertGreater(score["ndcg_at_k"], 0)
        self.assertLess(score["ndcg_at_k"], 1)

    def test_perfect_and_no_answer_are_not_conflated(self):
        perfect = evaluate.score_ranking([2, 3], {2: 2, 3: 1})
        self.assertEqual(perfect["ndcg_at_k"], 1)
        absent = evaluate.score_ranking([], {}, no_answer=True)
        false_positive = evaluate.score_ranking([5], {}, no_answer=True)
        self.assertIsNone(absent["annotated_recall_at_k"])
        self.assertFalse(absent["no_answer_false_positive"])
        self.assertTrue(false_positive["no_answer_false_positive"])

    def test_invalid_labels_fail(self):
        with self.assertRaises(ValueError):
            evaluate.score_ranking([], {})
        with self.assertRaises(ValueError):
            evaluate.score_ranking([], {1: 1}, no_answer=True)

    def test_comparison_rejects_changed_budget_or_fixture(self):
        before = {"fixture_sha256": "f", "database_sha256": "d", "k": 8, "max_chars": 18000}
        for field in before:
            after = {**before, field: "changed"}
            with self.subTest(field=field), self.assertRaises(ValueError):
                evaluate.compare_reports(before, after)

    def test_match_trace_is_numeric_and_missing_ranks_are_not_invented(self):
        matches = evaluate.safe_retrieved_matches([
            {"memory_id": 17, "raw": "private book text", "retrieval_match": {
                "score": .05, "lexical_score": 2.1, "semantic_score": .73,
                "lexical_rank": 3, "matched_terms": ["private phrase"],
                "semantic_rank": float("nan"), "rrf_score": True}},
            {"memory_id": 18},
        ], effective_mode="hybrid")
        self.assertEqual(matches[0], {"memory_id": 17, "score": .05,
                         "lexical_score": 2.1, "semantic_score": .73,
                         "lexical_rank": 3, "semantic_rank": None, "rrf_score": .05})
        self.assertEqual(matches[1]["memory_id"], 18)
        self.assertTrue(all(value is None for key, value in matches[1].items() if key != "memory_id"))

    def test_legacy_lexical_trace_remains_compatible(self):
        match = evaluate.safe_retrieved_matches(
            [{"memory_id": 1, "retrieval_match": {"score": 4.2}}], effective_mode="bm25")[0]
        self.assertEqual(match["lexical_score"], 4.2)
        self.assertIsNone(match["rrf_score"])


if __name__ == "__main__":
    unittest.main()
