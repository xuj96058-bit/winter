"""Replay existing development materials; these are not held-out skill tests."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from early_winter.research_engine import calculate_model, discover_candidates, evaluate_metrics


class DevelopmentReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        archive = ROOT / "research_history/cross-news-v1/development_cases.json"
        if not archive.is_file():
            raise FileNotFoundError(
                "The three original development cases are required. "
                "Run the isolated test launcher with --development-data <engine/research_history>."
            )
        cls.fixture = json.loads(archive.read_text(encoding="utf-8"))
        cls.sources = cls.fixture["sources"]
        cls.by_id = {source["id"]: source for source in cls.sources}

    def test_scope_and_case_modes_do_not_claim_prospective_or_heldout(self):
        self.assertEqual(self.fixture["scope"], "development_replay_not_heldout_not_prospective")
        self.assertEqual(len(self.fixture["cases"]), 3)
        self.assertEqual({case["sector"] for case in self.fixture["cases"]}, {"ai_infrastructure", "consumer_retail"})
        for case in self.fixture["cases"]:
            self.assertEqual(case["mode"], "historical_replay")
            self.assertEqual(case["status"], "research_lead")
            self.assertTrue(case["reconstruction_notice"])
        self.assertEqual(self.fixture["model_api_calls"], 0)

    def test_both_sectors_produce_rule_based_candidates_without_outcome_sources(self):
        outcome_ids = {sid for review in self.fixture["reviews"].values()
                       for observation in review["observations"] for sid in observation["source_ids"]}
        for sector, as_of in (("ai_infrastructure", "2024-04-27T00:00:00Z"),
                              ("consumer_retail", "2024-06-29T00:00:00Z")):
            candidates = discover_candidates(self.sources, sector, as_of)
            self.assertTrue(candidates)
            for candidate in candidates:
                self.assertEqual(candidate["discovery_method"], "rules_based")
                self.assertTrue(candidate["requires_review"])
                self.assertGreaterEqual(candidate["independent_source_count"], 2)
                self.assertFalse(outcome_ids.intersection(candidate["source_ids"]))

    def test_three_models_recalculate_using_only_case_sources(self):
        expected_revenue = {"dev-ai-msft-2024": 63_138_000_000,
                            "dev-retail-wmt-2024": 167_637_000_000,
                            "dev-retail-nke-2024": 48_793_900_000}
        for case in self.fixture["cases"]:
            with self.subTest(case=case["id"]):
                sources = [self.by_id[sid] for sid in case["source_ids"]]
                result = calculate_model(case["model"], sources, case["as_of"])
                self.assertEqual(result["base"]["revenue"], expected_revenue[case["id"]])
                self.assertEqual(len(result["scenarios"]), 2)
                self.assertEqual(result["expectation_comparison"]["status"], "missing")
                self.assertTrue(set(result["source_ids"]) <= set(case["source_ids"]))
                self.assertTrue(result["assumptions"])
                self.assertEqual(result["status"], "research_lead")

    def test_all_future_outcomes_are_pending_at_original_cutoff(self):
        for case in self.fixture["cases"]:
            review = self.fixture["reviews"][case["id"]]
            result = evaluate_metrics(case, review["observations"], self.sources, case["as_of"])
            self.assertEqual(result["status"], "provisional")
            self.assertEqual(result["verdict"], "pending")
            self.assertTrue(all(metric["status"] == "pending" for metric in result["results"]))

    def test_final_replays_reproduce_supported_supported_refuted_business_metrics(self):
        expected = {"dev-ai-msft-2024": "supported", "dev-retail-wmt-2024": "supported", "dev-retail-nke-2024": "refuted"}
        for case in self.fixture["cases"]:
            with self.subTest(case=case["id"]):
                review = self.fixture["reviews"][case["id"]]
                result = evaluate_metrics(case, review["observations"], self.sources, review["observed_at"])
                self.assertEqual(result["status"], "final")
                self.assertEqual(result["verdict"], expected[case["id"]])
                self.assertEqual(result["evaluation_scope"], "business_metrics_only")
                self.assertEqual(result["mode"], "historical_replay")

    def test_cc_and_reported_or_wrong_fiscal_period_are_not_interchangeable(self):
        case = next(c for c in self.fixture["cases"] if c["id"] == "dev-retail-wmt-2024")
        review = self.fixture["reviews"][case["id"]]
        observations = deepcopy(review["observations"])
        observations[1]["metric"] = "operating_income_growth_reported"
        result = evaluate_metrics(case, observations, self.sources, review["observed_at"])
        self.assertEqual(result["verdict"], "pending")
        observations = deepcopy(review["observations"])
        observations[0]["period"] = "FY24Q2"
        result = evaluate_metrics(case, observations, self.sources, review["observed_at"])
        self.assertEqual(result["verdict"], "pending")


if __name__ == "__main__":
    unittest.main()
