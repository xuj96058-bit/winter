"""Offline validation of evaluation privacy, routing and review accounting."""
import importlib.util
from pathlib import Path
import tempfile
import unittest

SPEC = importlib.util.spec_from_file_location("quality_eval", Path(__file__).resolve().parents[1] / "scripts/evaluate_rag_quality.py")
quality = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(quality)


class QualityEvaluationTests(unittest.TestCase):
    def test_profile_routing_is_explicit(self):
        self.assertEqual(quality.requested_profile("reading"), "reading")
        for task in ("method", "cross_news"):
            self.assertEqual(quality.requested_profile(task), "research")
        with self.assertRaises(ValueError):
            quality.requested_profile("typo")

    def test_no_overwrite_of_completed_artifact(self):
        scratch = Path(__file__).resolve().parents[1] / ".local/rag/quality-test-temp"
        scratch.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as directory:
            self.assertTrue(Path(directory).resolve().is_relative_to(scratch.resolve()))
            path = Path(directory) / "answer.json"
            quality.save_new(path, {"answer": "first"})
            with self.assertRaises(ValueError):
                quality.save_new(path, {"answer": "second"})
            self.assertEqual(quality.load(path)["answer"], "first")

    def test_blind_evidence_keeps_prose_without_algorithm_clues(self):
        visible = quality.blind_evidence({
            "retrieval_diagnostics": {"algorithm": "hidden"},
            "memories": [{"memory_id": 3, "original": "actual delivered passage",
                          "understanding": {"summary": "visible derived text"},
                          "retrieval_match": {"semantic_score": .7}}],
            "books": [{"source_id": "s", "summary": "visible overview", "retrieval_match": {"score": 9}}],
            "relations": [], "snapshot": {"secret_variant_hint": 1},
        })
        self.assertEqual(visible["memories"][0]["original"], "actual delivered passage")
        self.assertEqual(visible["books"][0]["summary"], "visible overview")
        self.assertNotIn("retrieval_match", visible["memories"][0])
        self.assertNotIn("retrieval_match", visible["books"][0])
        self.assertNotIn("retrieval_diagnostics", visible)

    def test_critical_error_cannot_be_hidden_by_mean(self):
        weights = {"reference_correctness_and_coverage": 35, "faithfulness": 30,
                   "citation_support": 20, "calibration": 15}
        answer = {"dimension_scores": dict.fromkeys(weights, 4), "critical_errors": [{"type": "fabricated_quote_or_citation"}],
                  "abstention": {"level": "none", "appropriate": False, "unjustified_refusal": False},
                  "citation_checks": [{"support_label": "does_not_support"}]}
        result = quality.review_score(answer, weights)
        self.assertEqual(result["weighted_score"], 100)
        self.assertFalse(result["strict_pass"])
        self.assertEqual(result["unsupported_citation_count"], 1)

    def test_review_score_rejects_non_numeric_or_out_of_range(self):
        for value in (True, 5, -1, "4"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                quality.review_score({"dimension_scores": {"x": value}}, {"x": 100})


if __name__ == "__main__":
    unittest.main()
