"""Financial identities, evidence timing, and counterexamples for offline research."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from early_winter.research_engine import calculate_model, discover_candidates, evaluate_metrics


ASOF = "2024-06-01T00:00:00+00:00"


def source(identifier="s1", **changes):
    return {"id": identifier, "title": "Synthetic test evidence", "url": f"https://example.test/{identifier}",
            "published_at": "2024-05-01T00:00:00+00:00", "available_at": "2024-05-01T00:00:00+00:00",
            "origin_id": identifier, "sector": "ai_infrastructure", "entities": ["TEST"],
            "drivers": [], "text": "FY2024 revenue was $100 million. Gross margin was 40%.", **changes}


def assumption(value, unit="ratio", period="FY2025"):
    return {"value": value, "unit": unit, "period": period, "assumption": True,
            "source_ids": [], "reason": "Synthetic sensitivity assumption, not an observed forecast."}


def ai_model():
    return {"kind": "ai_capacity", "period": "FY2025", "base_period": "FY2024", "currency": "USD",
            "inputs": {"base_revenue": {"value": 100_000_000, "unit": "USD", "period": "FY2024",
                                         "source_ids": ["s1"], "evidence_quote": "$100 million"},
                       "exposed_share": assumption(.2, period="FY2024"),
                       "demand_growth": assumption(.1), "realization_rate": assumption(.5),
                       "incremental_margin": assumption(.4), "incremental_opex": assumption(100_000, "USD"),
                       "incremental_capex": assumption(50_000, "USD"),
                       "incremental_working_capital": assumption(25_000, "USD")}}


def retail_model():
    return {"kind": "retail_sales", "period": "FY2025", "base_period": "FY2024", "currency": "USD",
            "inputs": {"base_revenue": ai_model()["inputs"]["base_revenue"],
                       "comparable_share": assumption(.8, period="FY2024"),
                       "traffic_growth": assumption(.1), "ticket_growth": assumption(.2),
                       "new_space_growth": assumption(.02),
                       "base_gross_margin": {"value": .4, "unit": "ratio", "period": "FY2024",
                                             "source_ids": ["s1"], "evidence_quote": "Gross margin was 40%."},
                       "gross_margin_change": assumption(-.01),
                       "incremental_opex": assumption(100_000, "USD"),
                       "incremental_capex": assumption(50_000, "USD"),
                       "incremental_working_capital": assumption(25_000, "USD")}}


def research_case():
    return {"as_of": ASOF, "deadline": "2025-03-01", "mode": "historical_replay",
            "metrics": [{"target": "TEST", "metric": "revenue", "operator": "gte", "value": 105_000_000,
                         "unit": "USD", "period": "FY2025"}]}


def outcome_source(**changes):
    return source("o1", published_at="2025-02-01T00:00:00+00:00", available_at="2025-02-01T00:00:00+00:00",
                  text="FY2025 revenue was $110 million. Gross margin was 30%.", **changes)


def observation(**changes):
    return {"target": "TEST", "metric": "revenue", "value": 110_000_000, "unit": "USD", "period": "FY2025",
            "source_ids": ["o1"], "evidence_quote": "FY2025 revenue was $110 million.", **changes}


class DiscoveryTests(unittest.TestCase):
    def test_related_demand_and_capacity_form_reviewable_lead(self):
        sources = [source(text="Orders and demand increased."), source("s2", text="Delivery capacity is constrained.")]
        result = discover_candidates(sources, "ai_infrastructure", ASOF)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["source_ids"], ["s1", "s2"])
        self.assertEqual(result[0]["status"], "research_lead")
        self.assertTrue(result[0]["requires_review"])
        self.assertEqual(result[0]["discovery_method"], "rules_based")

    def test_reposts_and_url_variants_are_one_independent_source(self):
        sources = [source(text="Orders increased.", origin_id="release"),
                   source("s2", text="Delivery capacity constrained.", origin_id="release")]
        self.assertEqual(discover_candidates(sources, "ai_infrastructure", ASOF), [])
        sources[1]["origin_id"] = "other"
        sources[1]["url"] = sources[0]["url"] + "?utm_source=news#heading"
        self.assertEqual(discover_candidates(sources, "ai_infrastructure", ASOF), [])

    def test_identical_body_across_urls_is_not_independent_evidence(self):
        body = "Orders increased but delivery capacity remains constrained."
        sources = [source(text=body), source("s2", text=body)]
        self.assertEqual(discover_candidates(sources, "ai_infrastructure", ASOF), [])

    def test_generic_ai_tag_does_not_connect_unrelated_companies(self):
        sources = [source(text="AI orders increased.", entities=["A"], drivers=["AI"]),
                   source("s2", text="AI capacity increased.", entities=["B"], drivers=["AI"])]
        self.assertEqual(discover_candidates(sources, "ai_infrastructure", ASOF), [])
        for item in sources:
            item["drivers"].append("customer_project_alpha")
        self.assertTrue(discover_candidates(sources, "ai_infrastructure", ASOF))

    def test_future_availability_and_missing_timezone(self):
        sources = [source(text="Orders increased."), source("s2", text="Capacity constrained.", available_at="2024-07-01T00:00:00Z")]
        self.assertEqual(discover_candidates(sources, "ai_infrastructure", ASOF), [])
        with self.assertRaises(ValueError):
            discover_candidates(sources, "ai_infrastructure", "2024-06-01T00:00:00")

    def test_no_relevant_evidence_and_retail_mechanism(self):
        self.assertEqual(discover_candidates([source(), source("s2")], "ai_infrastructure", ASOF), [])
        sources = [source(sector="consumer_retail", text="Same-store traffic and ticket increased."),
                   source("s2", sector="consumer_retail", text="Inventory and gross margin weakened.")]
        result = discover_candidates(sources, "consumer_retail", ASOF)
        self.assertEqual(len(result), 2)


class FinancialModelTests(unittest.TestCase):
    def test_ai_financial_bridge_and_missing_consensus(self):
        result = calculate_model(ai_model(), [source()], ASOF)
        self.assertEqual(result["base"]["revenue_delta"], 1_000_000)
        self.assertEqual(result["base"]["operating_profit_delta"], 300_000)
        self.assertEqual(result["base"]["fcf_proxy_delta"], 225_000)
        self.assertEqual(result["expectation_comparison"]["status"], "missing")
        self.assertEqual(result["status"], "research_lead")
        self.assertEqual(result["source_ids"], ["s1"])

    def test_traffic_and_ticket_multiply_and_new_space_is_incremental(self):
        result = calculate_model(retail_model(), [source()], ASOF)["base"]
        self.assertEqual(result["revenue_growth"], .276)
        self.assertEqual(result["revenue"], 127_600_000)
        self.assertEqual(result["gross_profit_delta"], 9_764_000)
        self.assertEqual(result["fcf_proxy_delta"], 9_589_000)

    def test_scenario_recomputes_without_mutating_original(self):
        spec = ai_model()
        spec["scenarios"] = [{"name": "full_delivery", "overrides": {"realization_rate": assumption(1)}}]
        original = deepcopy(spec)
        result = calculate_model(spec, [source()], ASOF)
        self.assertEqual(result["scenarios"][0]["revenue_delta"], 2_000_000)
        self.assertEqual(spec, original)

    def test_source_quote_cannot_support_fabricated_number_or_wrong_scale(self):
        for bad_value in (100, 99_000_000):
            spec = ai_model()
            spec["inputs"]["base_revenue"]["value"] = bad_value
            with self.assertRaises(ValueError):
                calculate_model(spec, [source()], ASOF)
        spec = ai_model()
        spec["inputs"]["base_revenue"]["evidence_quote"] = "Invented quote $100 million"
        with self.assertRaises(ValueError):
            calculate_model(spec, [source()], ASOF)

    def test_currency_in_evidence_cannot_be_silently_changed(self):
        spec = ai_model()
        spec["inputs"]["base_revenue"]["evidence_quote"] = "EUR 100 million"
        with self.assertRaises(ValueError):
            calculate_model(spec, [source(text="FY2024 revenue was EUR 100 million.")], ASOF)

    def test_explicit_quote_scale_and_percentage(self):
        spec = ai_model()
        spec["inputs"]["base_revenue"].update(evidence_value=100, evidence_scale=1_000_000)
        calculate_model(spec, [source()], ASOF)
        spec["inputs"]["base_revenue"]["evidence_scale"] = 1
        with self.assertRaises(ValueError):
            calculate_model(spec, [source()], ASOF)
        self.assertEqual(calculate_model(retail_model(), [source()], ASOF)["input_trace"]["base_gross_margin"]["value"], .4)

    def test_unit_period_timezone_and_unknown_or_future_sources(self):
        for field, wrong in (("unit", "USD_millions"), ("period", "FY2023"), ("source_ids", ["missing"])):
            with self.subTest(field=field):
                spec = ai_model()
                spec["inputs"]["base_revenue"][field] = wrong
                with self.assertRaises(ValueError):
                    calculate_model(spec, [source()], ASOF)
        with self.assertRaises(ValueError):
            calculate_model(ai_model(), [source(available_at="2024-07-01T00:00:00Z")], ASOF)

    def test_numeric_validation_and_missing_assumption_reason(self):
        for wrong in (True, float("nan"), float("inf"), "0.1"):
            spec = ai_model()
            spec["inputs"]["demand_growth"]["value"] = wrong
            with self.assertRaises(ValueError):
                calculate_model(spec, [source()], ASOF)
        spec = ai_model()
        spec["inputs"]["demand_growth"]["reason"] = ""
        with self.assertRaises(ValueError):
            calculate_model(spec, [source()], ASOF)

    def test_bounds_and_incomplete_inputs(self):
        for name, value in (("exposed_share", 1.1), ("realization_rate", -.1), ("demand_growth", -1.1)):
            spec = ai_model()
            spec["inputs"][name]["value"] = value
            with self.assertRaises(ValueError):
                calculate_model(spec, [source()], ASOF)
        spec = retail_model()
        spec["inputs"]["gross_margin_change"]["value"] = .8
        with self.assertRaises(ValueError):
            calculate_model(spec, [source()], ASOF)
        spec = ai_model()
        del spec["inputs"]["incremental_capex"]
        with self.assertRaises(ValueError):
            calculate_model(spec, [source()], ASOF)

    def test_guidance_not_relabelled_consensus_and_expected_period_checked(self):
        spec = ai_model()
        spec["expectation"] = {"metric": "revenue", "value": 102_000_000, "unit": "USD", "period": "FY2025",
                               "source_type": "company_guidance", "source_ids": ["guide"],
                               "evidence_quote": "FY2025 revenue guidance is $102 million."}
        sources = [source(), source("guide", text="FY2025 revenue guidance is $102 million.")]
        comparison = calculate_model(spec, sources, ASOF)["expectation_comparison"]
        self.assertEqual(comparison["difference"], -1_000_000)
        self.assertFalse(comparison["is_market_consensus"])
        spec["expectation"]["period"] = "FY2024"
        with self.assertRaises(ValueError):
            calculate_model(spec, sources, ASOF)


class MetricReviewTests(unittest.TestCase):
    def test_complete_outcome_and_predeadline_provisional(self):
        case, sources = research_case(), [outcome_source()]
        result = evaluate_metrics(case, [observation()], sources, "2025-03-02T00:00:00Z")
        self.assertEqual(result["verdict"], "supported")
        self.assertEqual(result["status"], "final")
        self.assertEqual(result["source_ids"], ["o1"])
        self.assertEqual(result["evaluation_scope"], "business_metrics_only")
        interim = evaluate_metrics(case, [observation()], sources, "2025-02-15T00:00:00Z")
        self.assertEqual(interim["status"], "provisional")

    def test_deadline_day_must_complete_before_review_is_final(self):
        for observed in ("2025-03-01T00:00:00Z", "2025-03-01T23:59:59Z"):
            result = evaluate_metrics(research_case(), [observation()], [outcome_source()], observed)
            self.assertEqual(result["status"], "provisional")
        for observed in ("2025-03-01T23:59:59.999999Z", "2025-03-02T00:00:00Z"):
            result = evaluate_metrics(research_case(), [observation()], [outcome_source()], observed)
            self.assertEqual(result["status"], "final")

    def test_missing_and_wrong_period_or_unit_stay_pending(self):
        for obs in ([], [observation(period="FY2024")], [observation(unit="USD_million")]):
            result = evaluate_metrics(research_case(), obs, [outcome_source()], "2025-03-02T00:00:00Z")
            self.assertEqual(result["verdict"], "pending")

    def test_future_and_preexisting_evidence_cannot_validate_forecast(self):
        result = evaluate_metrics(research_case(), [observation()], [outcome_source()], "2025-01-01T00:00:00Z")
        self.assertEqual(result["verdict"], "pending")
        previous = source("o1", text="FY2025 revenue was $110 million.")
        result = evaluate_metrics(research_case(), [observation()], [previous], "2025-03-02T00:00:00Z")
        self.assertEqual(result["verdict"], "pending")

    def test_fabricated_quote_and_conflicting_observations_do_not_pass(self):
        result = evaluate_metrics(research_case(), [observation(value=120_000_000)], [outcome_source()], "2025-03-02T00:00:00Z")
        self.assertEqual(result["verdict"], "pending")
        second = source("o2", text="FY2025 revenue was $90 million.", published_at="2025-02-02T00:00:00Z", available_at="2025-02-02T00:00:00Z")
        obs = observation(value=90_000_000, source_ids=["o2"], evidence_quote="FY2025 revenue was $90 million.")
        result = evaluate_metrics(research_case(), [observation(), obs], [outcome_source(), second], "2025-03-02T00:00:00Z")
        self.assertEqual(result["verdict"], "pending")
        self.assertEqual(result["source_ids"], ["o1", "o2"])

    def test_partial_evidence_cannot_mark_whole_case_success_and_mixed_is_explicit(self):
        case = research_case()
        case["metrics"].append({"target": "TEST", "metric": "gross_margin", "operator": "between", "low": .35, "high": .45, "unit": "ratio", "period": "FY2025"})
        partial = evaluate_metrics(case, [observation()], [outcome_source()], "2025-03-02T00:00:00Z")
        self.assertEqual(partial["verdict"], "pending")
        margin = {"target": "TEST", "metric": "gross_margin", "value": .3, "unit": "ratio", "period": "FY2025",
                  "source_ids": ["o1"], "evidence_quote": "Gross margin was 30%."}
        complete = evaluate_metrics(case, [observation(), margin], [outcome_source()], "2025-03-02T00:00:00Z")
        self.assertEqual(complete["verdict"], "mixed")
        self.assertEqual([r["status"] for r in complete["results"]], ["supported", "refuted"])

    def test_invalid_threshold_and_review_before_original_cutoff_rejected(self):
        case = research_case()
        case["metrics"][0]["value"] = True
        with self.assertRaises(ValueError):
            evaluate_metrics(case, [], [], "2025-03-02T00:00:00Z")
        with self.assertRaises(ValueError):
            evaluate_metrics(research_case(), [], [], "2024-01-01T00:00:00Z")
        case = research_case()
        case["metrics"].append(deepcopy(case["metrics"][0]))
        with self.assertRaises(ValueError):
            evaluate_metrics(case, [], [], "2025-03-02T00:00:00Z")


if __name__ == "__main__":
    unittest.main()
