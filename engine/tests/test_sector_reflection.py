"""Real immutable thesis/review store and reflection with a fake paid model."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
from early_winter.sector_reflection import reflect_failures
from tests import test_sector_opportunities as fixtures

METHODS, candidate, output, source = fixtures.METHODS, fixtures.candidate, fixtures.output, fixtures.source


class SectorReflectionTests(unittest.TestCase):
    def setUp(self):
        helper = fixtures.SectorOpportunityTests(methodName="test_real_methods_before_discovery_and_sector_data_direction_without_dcf")
        helper.setUp()
        self.addCleanup(helper.doCleanups)
        self.store = helper.store
        self.methods = deepcopy(METHODS)
        self.methods["methods"][0]["id"] = "K575"
        item = candidate()
        item["method_applications"][0]["method_id"] = "K575"
        result = helper.run_cycle(method_context=self.methods, method_validator=lambda c: c == self.methods,
                                  model=helper.model(output(item)))
        self.assertEqual(result["status"], "completed", result)
        self.case = result["candidates"][0]
        self.calls = []
        self.news = [source("LATER", published_at="2022-05-15T12:00:00Z", available_at="2022-05-16T00:00:00Z",
                            text="The later operating release said input costs remained high and earnings margins declined despite demand growth."),
                     source("FUTURE", published_at="2022-08-01T12:00:00Z", available_at="2022-08-02T00:00:00Z",
                            text="FORBIDDEN_FUTURE_FACT")]

    def outcome(self, *, observed_at="2022-06-03T00:00:00Z", status="final"):
        maturity = "2022-06-02T00:00:00Z"
        evidence_at = "2022-06-02T00:00:00Z" if status == "final" else "2022-03-31T00:00:00Z"
        facts = {"price_return_pct": -10.0, "excess_return_pp": -8.0, "matured_at": maturity,
                 "absolute_price_success": False, "relative_success": False}
        evidence = source("OUTCOME" if status == "final" else "EARLY", published_at=evidence_at,
                          available_at=evidence_at, text=json.dumps(facts), provenance_status="market_data")
        return self.store.record_review(self.case["case_id"], self.case["version"], {
            "observed_at": observed_at, "matured_at": maturity, "status": status,
            "lesson": "The frozen price-direction test failed; attribution is still unknown.", "sources": [evidence],
            "review_kind": "price_outcome_with_attribution_pending", "requires_failure_review": True,
            "outcome": facts, "cause": "unknown"})

    def model(self, *, bad_id=None, causal_status="hypothesis"):
        def invoke(**kwargs):
            self.calls.append(deepcopy(kwargs))
            return {"case_id": self.case["case_id"], "version": self.case["version"],
                "findings": [{"claim": "The later release documents pressure on operating margins.", "source_ids": [bad_id or "LATER"]}],
                "possible_causes": [{"category": "mechanism", "explanation": "Cost pressure may have weakened earnings conversion; the price result alone cannot prove this causal explanation.",
                                     "source_ids": ["LATER"], "epistemic_status": causal_status}],
                "lesson": "Test costs and conversion before treating demand growth as broad earnings improvement.",
                "next_check": "Compare dated margins, customer pricing and contemporaneous expectations.",
                "remaining_unknowns": "The portion of price movement attributable to this mechanism remains unknown."}
        return invoke

    def reflect(self, **changes):
        args = dict(as_of="2022-06-10T00:00:00Z", news=self.news, method_context=self.methods,
                    model=self.model(), max_reviews=2)
        return reflect_failures(self.store, **{**args, **changes})

    def test_actual_methods_eligible_originals_and_frozen_direction_preserved(self):
        original = deepcopy(self.store.get_case(self.case["case_id"], 1))
        self.outcome()
        records = self.reflect()
        self.assertEqual(len(records), 1)
        request = self.calls[0]
        self.assertEqual(request["stage"], "postmortem")
        self.assertEqual(request["payload"]["methods"][0]["id"], "K575")
        self.assertEqual(request["payload"]["methods"][0]["text"], self.methods["methods"][0]["text"])
        visible = {s["id"] for s in request["payload"]["sources"]}
        self.assertIn("LATER", visible)
        self.assertNotIn("FUTURE", visible)
        self.assertNotIn("FORBIDDEN_FUTURE_FACT", json.dumps(request))
        record = records[0]
        self.assertEqual(record["cause"], "hypotheses_only")
        self.assertEqual(record["reflection"]["possible_causes"][0]["epistemic_status"], "hypothesis")
        self.assertEqual(record["original_direction"], "overweight")
        self.assertEqual(self.store.get_case(self.case["case_id"], 1), original)
        self.assertEqual(self.reflect(), [])
        self.assertEqual(len(self.calls), 1)

    def test_unknown_future_and_method_fact_citations_cannot_be_saved(self):
        self.outcome()
        for bad in ("UNKNOWN", "FUTURE", "K575"):
            with self.subTest(source_id=bad), self.assertRaises(ValueError):
                self.reflect(model=self.model(bad_id=bad))
        self.assertFalse(any(r.get("review_kind") == "analyst_failure_reflection" for r in self.store.reviews(self.case["case_id"])))

    def test_provisional_or_future_outcome_never_reaches_model(self):
        self.outcome(observed_at="2022-04-01T00:00:00Z", status="provisional")
        records = self.reflect(as_of="2022-04-15T00:00:00Z")
        self.assertEqual(records, [])
        self.assertEqual(self.calls, [])

    def test_duplicate_price_observations_reflect_once_per_case_version(self):
        self.outcome(observed_at="2022-06-03T00:00:00Z")
        self.outcome(observed_at="2022-06-04T00:00:00Z")
        records = self.reflect(max_reviews=4)
        self.assertEqual(len(records), 1)
        self.assertEqual(len(self.calls), 1)

    def test_callable_cannot_assert_proved_causal_status(self):
        from jsonschema import ValidationError
        self.outcome()
        with self.assertRaises((ValueError, ValidationError)):
            self.reflect(model=self.model(causal_status="proved"))
        self.assertFalse(any(r.get("review_kind") == "analyst_failure_reflection" for r in self.store.reviews(self.case["case_id"])))


if __name__ == "__main__":
    unittest.main(verbosity=2)
