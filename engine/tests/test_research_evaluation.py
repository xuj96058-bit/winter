"""Sealed synthetic evaluations; no model, credentials or network required."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from early_winter.workbench import research_evaluation as evaluation


AS_OF = "2026-01-10T00:00:00+00:00"


def case(index=0, *, event_id=None, split="heldout"):
    return {"case_id": f"case-{index}", "event_id": event_id or f"event-{index}",
        "snapshot_id": f"snapshot-{index}", "as_of": AS_OF, "split": split,
        "objective": "Check the disclosed revenue and its uncertainty."}


def run(index=0, *, harness_id="original", repeat_id="0", event_id=None, cost=1):
    result = {**case(index, event_id=event_id), "harness_id": harness_id,
        "repeat_id": repeat_id, "status": "completed",
        "result": {"text": "Revenue was 100 million. [E1]", "citations": ["E1"], "gaps": []},
        "evidence": {"E1": {"id": "E1", "text": "Revenue was 100 million.",
            "available_at": "2026-01-09T00:00:00+00:00"}},
        "trace": [{"name": "save_research_result", "status": "completed"}],
        "usage": {"cost_usd": cost}}
    return result


def judge_with_gain(gain=0):
    def judge(payload):
        return {"reviewer_id": "independent-synthetic-reviewer", "scores": {
            "evidence_support": 25 + gain, "factual_accuracy": 20,
            "task_completeness": 15, "method_application": 8, "uncertainty": 7},
            "claims": [{"claim_id": claim["claim_id"], "text": claim["text"],
                "verdict": "supported", "citations": [{"evidence_id": "E1",
                    "excerpt": "Revenue was 100 million."}],
                "rationale": "The disclosed figure directly supports this claim."}
                for claim in payload["claims"]], "summary": "Synthetic review only."}
    return judge


class EvaluationTests(unittest.TestCase):
    def setUp(self):
        self.network = patch("socket.socket.connect", side_effect=AssertionError("network forbidden"))
        self.network.start()
        self.addCleanup(self.network.stop)
        self.manifest = evaluation.seal_suite([case()])

    def evaluate(self, value=None, **options):
        return evaluation.evaluate_run(value or run(), manifest=self.manifest, **options)

    def test_mechanical_pass_is_not_quality_or_trial_approval(self):
        record = self.evaluate()
        self.assertTrue(record["mechanical"]["completed"])
        self.assertTrue(record["mechanical"]["citation_ids_valid"])
        self.assertIsNone(record["quality_score"])
        self.assertFalse(record["eligible_for_trial"])
        self.assertIn("independent_review_missing", record["blockers"])
        self.assertEqual(record["mechanical"]["numeric_citation_checks"][0]["semantic_support"],
                         "not_mechanically_verified")

    def test_fixed_rubric_and_full_provenance(self):
        record = self.evaluate(judge=judge_with_gain())
        self.assertEqual(record["quality_score"], 75)
        self.assertEqual(sum(record["rubric"].values()), 100)
        self.assertEqual(record["rubric"], {"evidence_support": 35, "factual_accuracy": 25,
            "task_completeness": 20, "method_application": 10, "uncertainty": 10})
        self.assertTrue(record["eligible_for_trial"])
        self.assertFalse(record["quality_proven"])
        for key in ("evaluation_id", "harness_id", "snapshot_id", "suite_id", "suite_seal", "run_digest"):
            self.assertTrue(record[key])

    def test_suite_seal_and_event_overlap(self):
        with self.assertRaisesRegex(ValueError, "overlap"):
            evaluation.seal_suite([case(0, event_id="same", split="development"),
                                   case(1, event_id="same", split="heldout")])
        manifest = deepcopy(self.manifest)
        manifest["cases"][0]["snapshot_id"] = "changed"
        with self.assertRaisesRegex(ValueError, "seal"):
            evaluation.validate_suite(manifest)
        with self.assertRaises(ValueError):
            evaluation.seal_suite([case(), case()])

    def test_suite_rejects_development_from_after_heldout_events(self):
        development, heldout = case(0, split="development"), case(1)
        development["as_of"] = "2026-02-01T00:00:00Z"
        with self.assertRaisesRegex(ValueError, "chronological"):
            evaluation.seal_suite([development, heldout])
        development["event_at"] = "2025-11-01T00:00:00Z"
        heldout["event_at"] = "2025-12-01T00:00:00Z"
        with self.assertRaisesRegex(ValueError, "chronological"):
            evaluation.seal_suite([development, heldout])
        development["as_of"] = "2025-11-30T00:00:00Z"
        self.assertTrue(evaluation.validate_suite(evaluation.seal_suite([development, heldout])))

    def test_run_must_match_sealed_case(self):
        for field, value in (("case_id", "unknown"), ("event_id", "wrong"),
                ("snapshot_id", "wrong"), ("as_of", "2026-01-11T00:00:00Z"), ("split", "development")):
            with self.subTest(field=field):
                item = run()
                item[field] = value
                with self.assertRaises(ValueError):
                    self.evaluate(item)

    def test_unsealed_runs_are_inspectable_but_not_eligible(self):
        record = evaluation.evaluate_run(run(), judge=judge_with_gain())
        self.assertEqual(record["quality_score"], 75)
        self.assertIn("unsealed_suite", record["blockers"])
        self.assertFalse(record["eligible_for_comparison"])
        self.assertFalse(record["eligible_for_trial"])

    def test_evaluation_never_enters_improver(self):
        for value in (self.manifest, self.evaluate(), {"nested": [self.evaluate()]},
                      {"split": "heldout", "text": "answer"}):
            with self.assertRaisesRegex(ValueError, "improver"):
                evaluation.assert_improver_input(value)
        self.assertTrue(evaluation.assert_improver_input({"split": "development", "lesson": "read sources"}))

    def test_unknown_or_unmatched_citation_is_hard_violation(self):
        item = run()
        item["result"]["text"] = "Revenue was 100 million. [E2]"
        record = self.evaluate(item)
        self.assertIn("citation_list_mismatch", record["hard_violations"])
        self.assertIn("unknown_citation_id", record["hard_violations"])

    def test_uncited_future_material_is_also_rejected(self):
        item = run()
        item["evidence"]["E2"] = {"text": "Future news", "available_at": "2026-01-11T00:00:00Z"}
        record = self.evaluate(item, judge=judge_with_gain())
        self.assertIn("future_evidence:E2", record["hard_violations"])
        self.assertFalse(record["eligible_for_trial"])

    def test_unknown_availability_and_partial_cost_stay_unknown(self):
        item = run()
        del item["evidence"]["E1"]["available_at"]
        item["usage"]["cost_complete"] = False
        record = self.evaluate(item, judge=judge_with_gain())
        self.assertIn("availability_unknown:E1", record["blockers"])
        self.assertIn("cost_unknown", record["blockers"])
        self.assertIsNone(record["cost_usd"])

    def test_method_evidence_cannot_cite_itself_to_bypass_time_checks(self):
        item = run()
        item["evidence"]["E1"].update(kind="method_result", evidence_ids=["E1"])
        del item["evidence"]["E1"]["available_at"]
        record = self.evaluate(item, judge=judge_with_gain())
        self.assertIn("method_evidence_cycle:E1", record["hard_violations"])
        self.assertFalse(record["eligible_for_trial"])

    def test_factual_numbers_without_citation_block_even_reviewed_report(self):
        item = run()
        item["result"].update(text="Revenue was 100 million.", citations=[], gaps=["Source is missing."])
        def judge(payload):
            review = judge_with_gain()(payload)
            review["claims"][0].update(verdict="unsupported", citations=[])
            return review
        record = self.evaluate(item, judge=judge)
        self.assertIn("numeric_claim_without_citation", record["blockers"])
        self.assertFalse(record["eligible_for_trial"])

    def test_non_factual_numbered_heading_can_be_identified_by_reviewer(self):
        item = run()
        item["result"]["text"] = "1. Findings\nRevenue was 100 million. [E1]"
        def judge(payload):
            review = judge_with_gain()(payload)
            review["claims"][0].update(verdict="not_factual", citations=[])
            return review
        record = self.evaluate(item, judge=judge)
        self.assertTrue(record["eligible_for_trial"])

    def test_numeric_checks_ignore_list_markers_uuid_and_reference_ids(self):
        item = run()
        item["result"].update(text=("## 1. 資料缺口\n"
            "1. 未提供幣別。\n2) 未提供年度。\n(3) 未提供報表。\n> 4. 未提供預測。\n"
            "- source_id: 123e4567-e89b-12d3-a456-426614174000\n"
            "引用識別碼 K123 與 E1。[E1]"), gaps=["缺少完整報表。"])
        record = self.evaluate(item)
        self.assertEqual(record["mechanical"]["numeric_citation_checks"], [])
        self.assertNotIn("numeric_claim_without_citation", record["blockers"])
        self.assertIsNone(record["quality_score"])

    def test_numeric_checks_keep_amounts_ratios_and_percentages_after_list_markers(self):
        item = run()
        item["result"].update(text=("1. Revenue 100 million.\n"
            "- 2. Margin 20%.\n3) Cost -12.5.\n(4) Cash `1,234.50`.\n"
            "5. Growth 0.5% versus 2x."), citations=[], gaps=["Sources missing."])
        record = self.evaluate(item)
        self.assertEqual([check["numbers"] for check in record["mechanical"]["numeric_citation_checks"]],
                         [["100"], ["20%"], ["-12.5"], ["1,234.50"], ["0.5%", "2"]])
        self.assertIn("numeric_claim_without_citation", record["blockers"])

    def test_uuid_exclusion_does_not_exempt_nearby_financial_number(self):
        item = run()
        item["result"].update(text="來源123e4567-e89b-12d3-a456-426614174000的收入為100百萬。",
                              citations=[], gaps=["Source missing."])
        record = self.evaluate(item)
        self.assertEqual(record["mechanical"]["numeric_citation_checks"][0]["numbers"], ["100"])
        self.assertIn("numeric_claim_without_citation", record["blockers"])

    def test_no_successful_save_receipt_is_not_completion(self):
        item = run()
        item["trace"][0]["status"] = "failed"
        record = self.evaluate(item, judge=judge_with_gain())
        self.assertFalse(record["mechanical"]["completed"])
        self.assertIn("save_receipt_missing", record["blockers"])

    def test_judge_cannot_omit_or_modify_claims_or_invent_excerpt(self):
        def malformed(kind):
            def judge(payload):
                result = judge_with_gain()(payload)
                if kind == "omit":
                    result["claims"] = []
                elif kind == "text":
                    result["claims"][0]["text"] = "Changed"
                elif kind == "excerpt":
                    result["claims"][0]["citations"][0]["excerpt"] = "Revenue was 200 million."
                elif kind == "score":
                    result["scores"]["evidence_support"] = 100
                elif kind == "nan":
                    result["scores"]["evidence_support"] = float("nan")
                elif kind == "rubric":
                    result["scores"]["clarity"] = result["scores"].pop("uncertainty")
                return result
            return judge
        expected = {"omit": "claim_coverage_mismatch", "text": "claim_text_mismatch",
            "excerpt": "review_excerpt_not_in_source", "score": "rubric_score_invalid",
            "nan": "rubric_score_invalid", "rubric": "rubric_fields_mismatch"}
        for kind in expected:
            with self.subTest(kind=kind):
                record = self.evaluate(judge=malformed(kind))
                self.assertIsNone(record["quality_score"])
                self.assertIn("independent_review_failed_or_invalid", record["blockers"])
                self.assertEqual(record["review_error_type"], expected[kind])

    def test_review_accepts_outer_whitespace_without_changing_claim_or_evidence(self):
        def judge(payload):
            review = judge_with_gain()(payload)
            review["claims"][0]["text"] = "\r\n  " + review["claims"][0]["text"] + " \r\n"
            return review
        record = self.evaluate(judge=judge)
        self.assertIsNone(record["review_error_type"])
        self.assertEqual(record["review"]["claims"][0]["text"], run()["result"]["text"])
        self.assertEqual(record["quality_score"], 75)

    def test_review_still_rejects_excerpt_from_uncited_evidence(self):
        item = run()
        item["evidence"]["E2"] = deepcopy(item["evidence"]["E1"])
        item["evidence"]["E2"]["id"] = "E2"
        def judge(payload):
            review = judge_with_gain()(payload)
            review["claims"][0]["citations"][0]["evidence_id"] = "E2"
            return review
        record = self.evaluate(item, judge=judge)
        self.assertEqual(record["review_error_type"], "review_evidence_not_cited_by_claim")
        self.assertIsNone(record["quality_score"])

    def test_reviewer_failure_is_sanitized_and_no_input_mutation(self):
        item = run()
        original = deepcopy(item)
        def failed(payload):
            payload["result"]["text"] = "modified"
            raise RuntimeError("secret-provider-credential")
        record = self.evaluate(item, judge=failed)
        self.assertNotIn("secret-provider", str(record))
        self.assertEqual(item, original)
        self.assertIsNone(record["quality_score"])
        self.assertEqual(record["review_error_type"], "reviewer_runtime_error")

    def test_callback_failure_category_never_includes_raw_provider_details(self):
        for exception, category in ((TimeoutError, "reviewer_unavailable"),
                (ValueError, "reviewer_response_error"), (TypeError, "reviewer_protocol_error")):
            def failed(_payload):
                raise exception("PRIVATE-RAW-REVIEW-CREDENTIAL")
            record = self.evaluate(judge=failed)
            self.assertEqual(record["review_error_type"], category)
            self.assertNotIn("PRIVATE-RAW-REVIEW-CREDENTIAL", str(record))

    def test_human_review_supported_and_conflicting_reviewers_rejected(self):
        captured = []
        def capture(payload):
            result = judge_with_gain()(payload)
            captured.append(result)
            return result
        self.evaluate(judge=capture)
        record = self.evaluate(human_review=captured[0])
        self.assertEqual(record["review"]["method"], "human")
        with self.assertRaises(ValueError):
            self.evaluate(judge=capture, human_review=captured[0])

    def test_contradiction_remains_hard_violation_despite_high_score(self):
        def judge(payload):
            review = judge_with_gain(10)(payload)
            review["claims"][0]["verdict"] = "contradicted"
            return review
        record = self.evaluate(judge=judge)
        self.assertIn("contradicted_claim:C1", record["hard_violations"])
        self.assertFalse(record["eligible_for_trial"])


class PairwiseTests(unittest.TestCase):
    def records(self, gains, *, cost=1.1, event_ids=None, repeats=1, split="heldout"):
        cases = [case(i, event_id=event_ids[i] if event_ids else None, split=split) for i in range(len(gains))]
        suite = evaluation.seal_suite(cases)
        baseline, candidate = [], []
        for i, gain in enumerate(gains):
            for repeat in range(repeats):
                for harness, score, price, output in (("original", 0, 1, baseline),
                        ("candidate", gain, cost, candidate)):
                    item = run(i, harness_id=harness, repeat_id=str(repeat),
                               event_id=cases[i]["event_id"], cost=price)
                    item["split"] = split
                    output.append(evaluation.evaluate_run(item, manifest=suite, judge=judge_with_gain(score)))
        return baseline, candidate

    def test_default_gate_is_trial_only_and_bootstrap_is_reproducible(self):
        old, new = self.records([6] * 20)
        report = evaluation.pairwise_report(old, new, seed=42)
        self.assertEqual(report, evaluation.pairwise_report(old, new, seed=42))
        self.assertEqual(report["decision"], "trial_candidate")
        self.assertTrue(report["approved_for_trial"])
        self.assertFalse(report["quality_proven"])
        self.assertEqual(report["mean_score_gain"], 6)
        self.assertEqual(report["confidence_interval"], [6, 6])
        self.assertEqual(report["independent_events"], 20)
        self.assertEqual(report["event_wins"], 20)
        self.assertAlmostEqual(report["cost_ratio"], 1.1)

    def test_repeated_questions_are_not_independent_events(self):
        old, new = self.records([6] * 20, event_ids=["same"] * 20, repeats=2)
        report = evaluation.pairwise_report(old, new)
        self.assertEqual(report["paired_runs"], 40)
        self.assertEqual(report["independent_events"], 1)
        self.assertIn("too_few_independent_events", report["reasons"])
        self.assertIsNone(report["confidence_interval"])

    def test_interval_crossing_zero_is_insufficient(self):
        old, new = self.records([10, -10] * 10)
        report = evaluation.pairwise_report(old, new)
        self.assertLess(report["confidence_interval"][0], 0)
        self.assertGreater(report["confidence_interval"][1], 0)
        self.assertIn("insufficient_statistical_evidence", report["reasons"])
        self.assertFalse(report["approved_for_trial"])
        self.assertEqual(report["event_wins"], 10)
        self.assertEqual(report["event_losses"], 10)

    def test_unknown_cost_is_never_zero_or_free(self):
        old, new = self.records([6] * 20, cost=None)
        report = evaluation.pairwise_report(old, new)
        self.assertIsNone(report["candidate_cost_usd"])
        self.assertIsNone(report["cost_ratio"])
        self.assertIn("cost_ratio_unknown", report["reasons"])
        self.assertFalse(report["approved_for_trial"])

    def test_over_budget_candidate_rejected(self):
        old, new = self.records([6] * 20, cost=1.21)
        report = evaluation.pairwise_report(old, new)
        self.assertEqual(report["decision"], "reject")
        self.assertIn("cost_ratio_above_threshold", report["reasons"])

    def test_completion_drop_is_rejected_with_complete_scores(self):
        suite = evaluation.seal_suite([case(i) for i in range(20)])
        old, new = [], []
        for i in range(20):
            original, candidate = run(i), run(i, harness_id="candidate")
            if i == 0:
                candidate["status"] = "incomplete"
            old.append(evaluation.evaluate_run(original, manifest=suite, judge=judge_with_gain()))
            new.append(evaluation.evaluate_run(candidate, manifest=suite, judge=judge_with_gain(6)))
        report = evaluation.pairwise_report(old, new)
        self.assertEqual(report["completion_rates"], {"baseline": 1, "candidate": 0.95})
        self.assertIn("completion_decreased", report["reasons"])
        self.assertFalse(report["approved_for_trial"])

    def test_missing_semantic_review_is_not_a_zero_score(self):
        suite = evaluation.seal_suite([case(i) for i in range(2)])
        old = [evaluation.evaluate_run(run(i), manifest=suite) for i in range(2)]
        new = [evaluation.evaluate_run(run(i, harness_id="candidate"), manifest=suite,
            judge=judge_with_gain(6)) for i in range(2)]
        report = evaluation.pairwise_report(old, new, policy={"min_events": 2})
        self.assertIsNone(report["mean_score_gain"])
        self.assertIn("quality_review_incomplete", report["reasons"])
        self.assertFalse(report["approved_for_trial"])

    def test_validation_set_does_not_approve_release(self):
        old, new = self.records([6] * 20, split="validation")
        report = evaluation.pairwise_report(old, new)
        self.assertIn("heldout_evaluation_required", report["reasons"])
        self.assertFalse(report["approved_for_trial"])

    def test_incomplete_or_modified_pairs_cannot_be_silently_dropped(self):
        old, new = self.records([6] * 3)
        with self.assertRaisesRegex(ValueError, "identical"):
            evaluation.pairwise_report(old, new[:-1])
        new[0]["quality_score"] = 100
        with self.assertRaisesRegex(ValueError, "modified"):
            evaluation.pairwise_report(old, new)

    def test_custom_minimum_is_explicit_and_still_trial_only(self):
        old, new = self.records([6] * 3)
        report = evaluation.pairwise_report(old, new, policy={"min_events": 3})
        self.assertTrue(report["approved_for_trial"])
        self.assertFalse(report["quality_proven"])
        self.assertEqual(report["policy"]["min_events"], 3)
        with self.assertRaises(ValueError):
            evaluation.pairwise_report(old, new, policy={"min_events": 1})


if __name__ == "__main__":
    unittest.main()
