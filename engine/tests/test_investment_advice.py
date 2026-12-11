"""End-to-end v2 decisions, dated instruments and durable condition re-evaluation."""
from copy import deepcopy
from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests"), str(ROOT)]
from test_sector_opportunities import source, METHODS, SECTORS
from early_winter.sector_opportunities import OpportunityStore, run_cycle
from early_winter.sector_conditions import collect_due_reviews, condition_history
from early_winter.investment_data import instrument_price_context, price_observations

ASOF = "2022-03-01T00:00:00Z"
CATALOG = [{"symbol":"XLI", "name":"Industrial sector test vehicle", "sector":"industrials",
    "scope":"sector", "theme":"industrials", "source_url":"https://example.com/issuer/xli",
    "verified_at":"2022-01-01T00:00:00Z", "available_at":"2022-01-01T00:00:00Z",
    "exposure_description":"Broad industrial sector fixture; not live metadata."}]


def prices(close=100, date="2022-02-28"):
    return {"XLI":[{"date":date,"close":close,"available_at":date+"T23:00:00Z"}]}


def condition(**changes):
    return {"id":"entry-price", "role":"entry", "kind":"threshold", "metric":"close", "subject":"XLI",
        "comparator":"lte", "threshold":95.0, "expected":None, "unit":"USD",
        "expires_at":"2022-03-25T00:00:00Z", "max_age_days":7,
        "description":"Wait for a close no greater than 95 in this synthetic decision.", "on_trigger":"enter_probe", **changes}


def candidate(**changes):
    result = {"sector":"industrials", "topic_key":"orders-cash-conversion", "title":"Orders and cash conversion",
        "scope":"sector", "theme":"industrials", "proxy":"XLI",
        "hypothesis":"Broad order growth and easing costs support the sector over 90 days.",
        "mechanism":"Deliverable orders convert into revenue with lower input cost pressure.",
        "investment_view":"bullish", "thesis_status":"supported", "vehicle_fit":"matched",
        "vehicle_reason":"Broad sector vehicle matches the sector survey.", "action":"enter_probe",
        "action_reason":"Begin phased exposure; revisit on weaker order conversion.", "rank":1,
        "comparison":"Industrial orders have corroborating evidence; no supplied evidence supports an alternative sector.",
        "horizon_days":90, "confidence":{"level":"moderate","reason":"Broad evidence but conversion remains uncertain."},
        "main_scenario":{"explanation":"Orders convert into revenue.","evidence_ids":["S1"]},
        "alternative_scenario":{"explanation":"Costs absorb revenue growth.","evidence_ids":["S1"]},
        "support":[{"claim":"Orders improved across the sector.","evidence_ids":["S1"]}],
        "counterarguments":[{"claim":"Costs and delivery constraints remain.","evidence_ids":["S1"],"kind":"observed"}],
        "pricing":{"assessment":"100 is an observed close, not fair value; valuation is unknown.","source_ids":["P-XLI-2022-02-28"],"valuation_status":"unknown"},
        "breadth":{"scope":"sector_data","evidence_ids":["S1"],"explanation":"The evidence covers the industrial sector.","coverage":[]},
        "method_applications":[{"method_id":"K1","application":"Test order to cash conversion.","evidence_ids":["S1"]}],
        "skill_applications":[{"skill_id":"compare","application":"Prefer corroborated industrial evidence to unsupported alternatives.","evidence_ids":["S1"]}],
        "conditions":[], "condition_logic":{"entry":"all","invalidation":"any","catalyst":"any"}, "review_at":"2022-03-08T00:00:00Z",
        "invalidation":"Reverse if orders contract and costs prevent conversion.","evidence_questions":[], **changes}
    result["breadth"].setdefault("coverage", [])
    return result


def output(item=None, monthly=False):
    return {"opportunities":[candidate() if item is None else item], "summary":"Explicit research recommendation with a testable thesis.",
        "no_opportunity_reason":"", "postmortems":[], "sector_reviews":[{"sector":s,"assessment":"needs_research",
        "reason":"No additional evidence in the supplied fixture.","source_ids":[]} for s in SECTORS] if monthly else []}


class InvestmentAdviceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = OpportunityStore(Path(self.temp.name)/"ledger.sqlite3")
        self.addCleanup(self.store.close)
        self.calls = []

    def model(self, result=None):
        def call(**kwargs):
            self.calls.append(deepcopy(kwargs))
            return deepcopy(result or output())
        return call

    def cycle(self, **changes):
        options = dict(news=[source()], as_of=ASOF, model=self.model(), method_context=METHODS, store=self.store,
            pricing=instrument_price_context(prices(), ASOF, CATALOG), instrument_catalog=CATALOG,
            observations=price_observations(prices(), ASOF, CATALOG), research_profile="investment_v2",
            method_validator=lambda c:c==METHODS)
        return run_cycle(**{**options, **changes})

    def test_recommends_without_inventing_missing_valuation(self):
        result = self.cycle()
        self.assertEqual(result["status"], "completed", result)
        case = result["candidates"][0]
        self.assertEqual((case["investment_view"],case["action"]), ("bullish","enter_probe"))
        self.assertEqual(case["pricing"]["valuation_status"], "unknown")
        self.assertEqual(case["gate_reasons"], [])
        self.assertTrue(case["skill_receipt"]["sha256"])

    def test_wait_then_price_trigger_then_new_action_and_invalidation(self):
        first = self.cycle(model=self.model(output(candidate(conditions=[condition()]))))
        self.assertEqual(first["status"], "completed", first)
        wait = first["candidates"][0]
        self.assertEqual((wait["investment_view"],wait["action"]),("bullish","wait"))
        later = "2022-03-03T00:00:00Z"
        new_prices = prices(94,"2022-03-02")
        observations = price_observations(new_prices,later,CATALOG)
        due = collect_due_reviews(self.store, observations, later, {o["source_id"] for o in observations})
        self.assertEqual(len(due),1)
        due[0].update(sector=wait["sector"], topic_key=wait["topic_key"])
        second_item = candidate(conditions=[condition()],pricing={**candidate()["pricing"],"source_ids":[observations[0]["source_id"]]})
        second = self.cycle(as_of=later, model=self.model(output(second_item)), observations=observations,
            pricing=instrument_price_context(new_prices,later,CATALOG),due_reviews=due)
        self.assertEqual(second["status"], "completed", second)
        self.assertEqual(second["candidates"][0]["action"],"enter_probe")
        self.assertEqual(second["candidates"][0]["version"],2)
        self.assertFalse(collect_due_reviews(self.store, observations, later, {o["source_id"] for o in observations}))
        self.assertEqual([c["action"] for c in self.store.history(wait["case_id"])],["wait","enter_probe"])
        invalid = condition(id="capital-loss",role="invalidation",threshold=95,on_trigger="invalidate")
        failed = self.cycle(as_of=later,model=self.model(output({**second_item,"conditions":[invalid]})),
            observations=observations,pricing=instrument_price_context(new_prices,later,CATALOG))
        self.assertEqual(failed["candidates"][0]["thesis_status"],"broken")
        self.assertNotIn(failed["candidates"][0]["action"],{"enter_probe","enter","add"})

    def test_theme_mismatch_keeps_direction_without_recommending_wrong_vehicle(self):
        result = self.cycle(model=self.model(output(candidate(scope="theme",theme="robotics"))))
        case = result["candidates"][0]
        self.assertEqual(case["investment_view"],"bullish")
        self.assertEqual(case["action"],"wait")
        self.assertIn("theme_exposure_not_matched",case["gate_reasons"])

    def test_future_market_evidence_is_not_visible(self):
        result = self.cycle(news=[source(),source("FUTURE",available_at="2022-04-01T00:00:00Z")])
        self.assertEqual(result["excluded_future_source_ids"],["FUTURE"])
        self.assertNotIn("FUTURE",{s["id"] for s in self.calls[0]["payload"]["sources"]})

    def test_catalogue_based_skill_application_needs_no_fake_news_reference(self):
        item = candidate(skill_applications=[{"skill_id":"etf-analysis",
            "application":"The verified catalogue matches broad industrial exposure.","evidence_ids":[]}])
        result = self.cycle(model=self.model(output(item)))
        self.assertEqual(result["status"],"completed",result)
        self.assertEqual(result["candidates"][0]["action"],"enter_probe")
        self.assertEqual(result["candidates"][0]["context_only_skill_applications"],["etf-analysis"])

    def test_large_chinese_news_context_fits_actual_request_budget_before_submit(self):
        from early_winter.sector_service import SectorModel
        from early_winter.workbench.research_api import Budget
        sent=[]
        def transport(url,request,headers):
            sent.append(deepcopy(request))
            return {"id":"offline-context-check","status":"completed","model":"gpt-6.1-sol",
                "usage":{"input_tokens":100,"output_tokens":100},
                "output":[{"type":"function_call","name":"submit_sector_research","arguments":json.dumps(output())}]}
        budget=Budget(Path(self.temp.name)/"budget.json",max_usd=1,max_requests=1,timeout_seconds=60)
        model=SectorModel("offline-test-value",budget,Path(self.temp.name)/"requests",profile="investment_v2",transport=transport)
        news=[source(), *[source("LONG"+str(i), available_at="2022-02-20T12:00:00Z",
            text="這是較早的產業資料，必須按資料時點及來源判斷，不能當作未來資訊。"*400) for i in range(40)]]
        result=self.cycle(news=news,model=model)
        self.assertEqual(result["status"],"completed",result)
        self.assertEqual(len(sent),1)
        size=len(json.dumps(sent[0],ensure_ascii=False,allow_nan=False).encode("utf-8"))
        self.assertLessEqual(size*2+8192,250000)
        payload=json.loads(sent[0]["input"][1]["content"])
        from test_investment_context import restore_provider_rows
        source_rows=restore_provider_rows(payload["sources"])
        self.assertIn("S1",{s["id"] for s in source_rows})
        self.assertTrue(any(s["source_excerpt"] for s in source_rows))
        self.assertNotIn("skill_instructions",payload)
        self.assertEqual(result["candidates"][0]["action"],"enter_probe")

    def test_no_opportunity_requires_an_explicit_reason(self):
        empty={"opportunities":[],"summary":"No attractive relative opportunity.","no_opportunity_reason":"", "postmortems":[], "sector_reviews":[]}
        result=self.cycle(model=self.model(empty))
        self.assertEqual(result["status"],"failed")
        self.assertEqual(result["errors"],[{"code":"no_opportunity_requires_comparison_reason"}])

    def test_due_case_cannot_be_silently_dropped(self):
        result=self.cycle(due_reviews=[{"case_id":"sector:energy:oil","sector":"energy","topic_key":"oil"}])
        self.assertEqual(result["status"],"failed")
        self.assertEqual(result["errors"],[{"code":"due_thesis_must_be_reassessed"}])

    def test_date_due_dispatches_without_new_news_and_unchanged_poll_is_free(self):
        from early_winter.sector_service import dispatch_investment_inbox
        self.cycle(model=self.model(output(monthly=True)))
        kwargs=dict(news_db=Path(self.temp.name)/"missing.db",knowledge_db="test.db",store=self.store,
            model=self.model(output(candidate(review_at="2022-03-15T00:00:00Z"),monthly=True)),
            pricing=instrument_price_context(prices(100,"2022-03-07"),"2022-03-08T00:00:00Z",CATALOG),instrument_catalog=CATALOG)
        with patch("early_winter.sector_knowledge.build_method_context",return_value=METHODS), patch("early_winter.sector_knowledge.validate_method_context",return_value=True):
            idle = dispatch_investment_inbox(**{**kwargs,"as_of":"2022-03-02T00:00:00Z", "pricing":{}})
            self.assertEqual(idle["model_calls"],0)
            # Model must cite the newly visible price packet.
            item = candidate(review_at="2022-03-15T00:00:00Z",pricing={**candidate()["pricing"],"source_ids":["P-XLI-2022-03-07"]})
            kwargs["model"]=self.model(output(item,monthly=True))
            result=dispatch_investment_inbox(**kwargs,as_of="2022-03-08T00:00:00Z")
        self.assertEqual(result["status"],"completed",result)
        self.assertEqual(result["candidates"][0]["version"],2)
        self.assertIn("review_date_due", result["condition_checks"][0]["due_reasons"])
        self.assertEqual(len(self.calls),2)


if __name__ == "__main__":
    unittest.main()
