"""Learning consumes the real immutable ledger and enforces temporal boundaries."""
from pathlib import Path
import sys
import tempfile
import unittest

from jsonschema import ValidationError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from early_winter.investment_learning import collect_outcome_context, validate_postmortems
from early_winter.sector_opportunities import OpportunityStore


AS_OF = "2022-06-10T00:00:00Z"


class InvestmentLearningTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = OpportunityStore(Path(self.temp.name) / "ledger.sqlite")
        self.addCleanup(self.store.close)
        self.case = {"case_id": "sector:information_technology:conditions-test", "sector": "information_technology",
            "topic_key": "conditions-test", "direction": "observe", "source_ids": [],
            "horizon_days": 30, "proxy": "XLK", "hypothesis": "Margins must improve before entry.",
            "mechanism": "Pricing should outweigh costs.", "action": "wait",
            "action_reason": "Entry evidence is still missing.", "conditions": [],
            "investment_view": "bullish", "invalidation": "Margins contract."}
        self.finish("original", "2022-01-01T00:00:00Z", candidates=[self.case])

    def finish(self, cycle_id, as_of, *, status="completed", postmortems=(), candidates=()):
        self.store._reserve(cycle_id, as_of, {})
        return self.store._finish(cycle_id,
            {"cycle_id": cycle_id, "status": status, "as_of": as_of, "mode": "test",
             "postmortems": list(postmortems)}, list(candidates), {}, {})

    def review(self, *, observed="2022-06-01T00:00:00Z", maturity="2022-02-01T00:00:00Z",
               status="final", sid="OUTCOME", **extra):
        return self.store.record_review(self.case["case_id"], 1, {
            "status": status, "observed_at": observed, "matured_at": maturity,
            "lesson": "Price rose; waiting must be reviewed against original conditions.",
            "outcome": {"price_return_pct": 12.0, "allocation_action": "wait",
                        "waiting_review_required": True, "hypothesis_outcome": "unknown"},
            "sources": [{"id": sid, "text": "Frozen return was 12 percent.",
                         "url": "https://example.org/history", "published_at": observed,
                         "available_at": observed, "kind": "outcome", "sectors": ["information_technology"]}],
            **extra})

    def item(self, expected):
        return {"review_id": expected["review_id"], "case_id": expected["case_id"],
                "version": expected["version"], "assessment": "Price direction was supported; mechanism remains unknown.",
                "process_correction": "Check dated entry evidence before labeling waiting a mistake.",
                "evidence_ids": [expected["sources"][0]["id"]]}

    def test_collects_only_available_final_outcomes_and_frozen_waiting_reason(self):
        final = self.review()
        self.review(observed="2022-06-15T00:00:00Z", sid="FUTURE")
        self.review(status="provisional", observed="2022-01-10T00:00:00Z", sid="EARLY")
        rows = collect_outcome_context(self.store, AS_OF)
        self.assertEqual([r["review_id"] for r in rows], [final["review_id"]])
        self.assertEqual(rows[0]["original_case"]["action"], "wait")
        self.assertEqual(rows[0]["original_case"]["action_reason"], self.case["action_reason"])
        self.assertTrue(rows[0]["outcome"]["waiting_review_required"])
        self.assertEqual(rows[0]["outcome"]["hypothesis_outcome"], "unknown")
        rows[0]["original_case"]["action"] = "enter"
        self.assertEqual(self.store.get_case(self.case["case_id"], 1)["action"], "wait")

    def test_completed_visible_postmortems_suppress_duplicates_but_failed_or_future_do_not(self):
        review = self.review()
        note = self.item(collect_outcome_context(self.store, AS_OF)[0])
        self.finish("failed", "2022-06-05T00:00:00Z", status="failed", postmortems=[note])
        self.finish("future", "2022-06-20T00:00:00Z", postmortems=[note])
        self.assertEqual(collect_outcome_context(self.store, AS_OF)[0]["review_id"], review["review_id"])
        self.finish("completed", "2022-06-09T00:00:00Z", postmortems=[note])
        self.assertEqual(collect_outcome_context(self.store, AS_OF), [])
        self.assertEqual(len(self.store.reviews(self.case["case_id"])), 1)

    def test_latest_bounded_reviews_and_no_unrecognized_outcome_payload(self):
        for day in range(1, 6):
            self.review(observed=f"2022-06-0{day}T00:00:00Z", sid=f"OUTCOME-{day}",
                        outcome={"price_return_pct": day, "future_dump": "Never consume this opaque dump."})
        rows = collect_outcome_context(self.store, AS_OF, max_reviews=2)
        self.assertEqual([r["outcome"]["price_return_pct"] for r in rows], [5, 4])
        self.assertNotIn("future_dump", rows[0]["outcome"])
        self.assertEqual(collect_outcome_context(self.store, AS_OF, max_reviews=0), [])
        with self.assertRaises(ValueError):
            collect_outcome_context(self.store, AS_OF, max_reviews=4)

    def test_whole_review_rejected_when_any_outcome_source_is_not_visible(self):
        self.review()
        actual = self.store.reviews
        def corrupt(case_id):
            rows = actual(case_id)
            rows[0]["sources"][0]["available_at"] = "2022-07-01T00:00:00Z"
            return rows
        self.store.reviews = corrupt
        self.assertEqual(collect_outcome_context(self.store, AS_OF), [])

    def test_postmortem_requires_exact_review_coverage_case_version_and_own_evidence(self):
        self.review()
        expected = collect_outcome_context(self.store, AS_OF)
        note = self.item(expected[0])
        sources = {"OUTCOME": expected[0]["sources"][0], "UNRELATED": {"id": "UNRELATED"}}
        accepted = validate_postmortems([note], expected, sources)
        accepted[0]["assessment"] = "Mutated copy"
        self.assertNotEqual(accepted[0]["assessment"], note["assessment"])
        bad_items = [[], [note, note], [{**note, "review_id": "invented"}],
            [{**note, "version": 2}], [{**note, "case_id": "unrelated"}],
            [{**note, "evidence_ids": ["UNRELATED"]}], [{**note, "assessment": "  "}],
            [{**note, "process_correction": "  "}], [{**note, "extra": "unapproved output"}]]
        for items in bad_items:
            with self.subTest(items=items), self.assertRaises((ValueError, ValidationError)):
                validate_postmortems(items, expected, sources)
        with self.assertRaises(ValueError):
            validate_postmortems([note], expected, {})
        self.assertEqual(validate_postmortems([], [], {}), [])


if __name__ == "__main__":
    unittest.main()
