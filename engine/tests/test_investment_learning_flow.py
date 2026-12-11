"""The real investment loop persists and reuses an outcome-based correction."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests"), str(ROOT)]

import test_investment_advice as fixtures
from early_winter.investment_learning import collect_outcome_context
from early_winter.sector_service import dispatch_investment_inbox


CORRECTION = "Record whether original entry evidence was satisfied before calling waiting a mistake."


class InvestmentLearningFlowTests(unittest.TestCase):
    def setUp(self):
        self.helper = fixtures.InvestmentAdviceTests(methodName="test_recommends_without_inventing_missing_valuation")
        self.helper.setUp()
        self.addCleanup(self.helper.doCleanups)
        self.store = self.helper.store
        original = self.helper.cycle(model=self.helper.model(fixtures.output(fixtures.candidate(action="wait",
            action_reason="Await better evidence of conversion."))))
        self.assertEqual(original["status"], "completed", original)
        self.original = original["candidates"][0]
        # A later revision already has a future review date; completion of an old
        # outcome should still dispatch by itself, without a date or news trigger.
        recent = self.cycle_at("2022-06-01T00:00:00Z", "2022-05-31", monthly=True)
        self.assertEqual(recent["status"], "completed", recent)
        self.review = self.store.record_review(self.original["case_id"], 1, {
            "status": "final", "observed_at": "2022-06-02T00:00:00Z",
            "matured_at": "2022-05-30T00:00:00Z",
            "lesson": "The sector rose; causal thesis and timing need a separate review.",
            "outcome": {"price_return_pct": 10.0, "excess_return_pp": 3.0,
                "allocation_action": "wait", "waiting_review_required": True,
                "hypothesis_outcome": "unknown"},
            "sources": [fixtures.source("OUTCOME-ORIGINAL", text="Frozen 90 day return was 10 percent; excess was 3 points.",
                published_at="2022-06-02T00:00:00Z", available_at="2022-06-02T00:00:00Z",
                provenance_status="market_data", kind="outcome")]})

    def cycle_at(self, as_of, price_date, *, monthly=False, model=None, news=None):
        prices = fixtures.prices(110, price_date)
        item = fixtures.candidate(review_at="2022-06-20T00:00:00Z",
            pricing={**fixtures.candidate()["pricing"], "source_ids": ["P-XLI-" + price_date]})
        return self.helper.cycle(as_of=as_of,
            model=model or self.helper.model(fixtures.output(item, monthly=monthly)),
            pricing=fixtures.instrument_price_context(prices, as_of, fixtures.CATALOG),
            observations=fixtures.price_observations(prices, as_of, fixtures.CATALOG),
            news=news or [fixtures.source()])

    def dispatch(self, as_of, model):
        prices = fixtures.prices(110, "2022-06-02")
        with patch("early_winter.sector_knowledge.build_method_context", return_value=fixtures.METHODS), \
                patch("early_winter.sector_knowledge.validate_method_context", return_value=True):
            return dispatch_investment_inbox(news_db=Path(self.helper.temp.name)/"missing.db",
                research_archive=Path(self.helper.temp.name)/"no-archive", knowledge_db="test.db",
                store=self.store, as_of=as_of, model=model, instrument_catalog=fixtures.CATALOG,
                pricing=fixtures.instrument_price_context(prices, as_of, fixtures.CATALOG))

    def postmortem_model(self, *, omit=False):
        def call(**kwargs):
            self.helper.calls.append(deepcopy(kwargs))
            rows = kwargs["payload"]["recent_outcomes"]
            notes = [{"review_id": row["review_id"], "case_id": row["case_id"], "version": row["version"],
                "assessment": "Direction was supported by price; business causality remains unknown.",
                "process_correction": CORRECTION, "evidence_ids": [row["sources"][0]["id"]]} for row in rows]
            return {"opportunities": [], "summary": "Review the matured decision before another new recommendation.",
                "no_opportunity_reason": "No new market evidence warrants replacing the current dated recommendation.",
                "postmortems": [] if omit else notes, "sector_reviews": []}
        return call

    def test_outcome_only_dispatch_persists_correction_and_next_research_reuses_it_once(self):
        frozen = deepcopy(self.store.get_case(self.original["case_id"], 1))
        result = self.dispatch("2022-06-03T00:00:00Z", self.postmortem_model())
        self.assertEqual(result["status"], "completed", result)
        self.assertEqual(result["model_calls"], 1)
        self.assertEqual(result["condition_checks"], [])
        self.assertFalse(result["monthly_review"])
        request = self.helper.calls[-1]["payload"]
        self.assertEqual([r["review_id"] for r in request["recent_outcomes"]], [self.review["review_id"]])
        self.assertIn("trade-postmortem", {s["id"] for s in request["skill_instructions"]["skills"]})
        self.assertEqual(request["recent_outcomes"][0]["original_case"]["action"], "wait")
        self.assertEqual(next(s["kind"] for s in request["sources"] if s["id"] == "OUTCOME-ORIGINAL"), "outcome")
        saved = self.store.get_cycle(result["cycle_id"])
        self.assertEqual(saved["postmortems"][0]["process_correction"], CORRECTION)
        self.assertEqual(self.store.get_case(self.original["case_id"], 1), frozen)
        self.assertEqual(collect_outcome_context(self.store, "2022-06-04T00:00:00Z"), [])
        calls = len(self.helper.calls)
        idle = self.dispatch("2022-06-04T00:00:00Z", self.postmortem_model())
        self.assertEqual(idle["status"], "no_new_evidence")
        self.assertEqual(idle["model_calls"], 0)
        self.assertEqual(len(self.helper.calls), calls)
        followup = self.cycle_at("2022-06-04T00:00:00Z", "2022-06-03",
            news=[fixtures.source(available_at="2022-06-04T00:00:00Z")])
        self.assertEqual(followup["status"], "completed", followup)
        following = self.helper.calls[-1]["payload"]
        self.assertEqual(following["recent_outcomes"], [])
        self.assertEqual([p["process_correction"] for p in following["prior_process_corrections"]], [CORRECTION])
        self.assertEqual(followup["postmortems"], [])

    def test_dropped_required_review_fails_cycle_and_stays_pending(self):
        result = self.dispatch("2022-06-03T00:00:00Z", self.postmortem_model(omit=True))
        self.assertEqual(result["status"], "failed", result)
        self.assertEqual(result["errors"], [{"code": "postmortem_review_coverage_mismatch"}])
        self.assertEqual([r["review_id"] for r in collect_outcome_context(self.store, "2022-06-04T00:00:00Z")],
                         [self.review["review_id"]])
        self.assertEqual(self.store.get_case(self.original["case_id"])["version"], 2)

    def test_future_cycle_does_not_suppress_a_source_pending_at_historical_cutoff(self):
        processed = self.dispatch("2022-06-03T00:00:00Z", self.postmortem_model())
        self.assertEqual(processed["status"], "completed", processed)
        # This later run has seen a source which is still pending at June 5.
        cycle_id = "fixture-future-cycle"
        future = "2022-06-21T00:00:00Z"
        self.store._reserve(cycle_id, future, {})
        self.store._finish(cycle_id, {"cycle_id": cycle_id, "as_of": future, "status": "completed",
            "research_profile": "investment_v2", "mode": "test", "model_visible_source_ids": ["PENDING"],
            "postmortems": [], "sector_reviews": []}, [], {}, {})
        pending = fixtures.source("PENDING", published_at="2022-06-04T00:00:00Z",
            available_at="2022-06-04T00:00:00Z", text="A newly available operating report needs assessment.")
        (Path(self.helper.temp.name)/"missing.db").touch()
        with patch("early_winter.sector_service.read_news_inbox", return_value=[pending]):
            result = self.dispatch("2022-06-05T00:00:00Z", self.postmortem_model())
        self.assertEqual(result["status"], "completed", result)
        self.assertEqual(result["model_calls"], 1)
        self.assertIn("PENDING", {s["id"] for s in self.helper.calls[-1]["payload"]["sources"]})


if __name__ == "__main__":
    unittest.main()
