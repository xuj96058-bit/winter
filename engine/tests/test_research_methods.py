"""Executable procedures must calculate, preserve provenance, and expose gaps."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from early_winter.research_methods import method_catalog, select_method_plan, execute_method_plan

ASOF = "2025-06-01T00:00:00+00:00"


def source(sid="s1", **overrides):
    return {"id": sid, "title": "Synthetic finance evidence", "text":
            "Revenue 100. Gross profit 40. Operating expenses 20. D&A 5. Capex 8. NWC 10. "
            "Cash 15. Debt 20. Shares 10. Price 12. Forecast 110. Retail gross profit 20. Invested capital 100. "
            "Demand supports delivery. Price competition offsets margin. "
            "Qualified supply expected 2025-07-01. Substitute supply available. "
            "Customer operating cash funds purchases. Final customers paid. "
            "Flow 10. Flow 5. Equity 100. Equity 110. Yield 3%. Yield 4%.",
            "published_at": "2025-05-01T00:00:00+00:00",
            "available_at": "2025-05-01T00:00:00+00:00", "url": "https://example.test/" + sid,
            "origin_id": sid, "sector": "ai_infrastructure", **overrides}


def fact(value, quote, *, unit="USD", period="FY2024", sid="s1", **extra):
    return {"value": value, "unit": unit, "period": period, "source_ids": [sid],
            "evidence_quote": quote, **extra}


def quote(text, sid="s1"):
    return {"source_ids": [sid], "evidence_quote": text}


def assumption(value, period, unit="ratio"):
    return {"value": value, "unit": unit, "period": period,
            "assumption": True, "reason": "Synthetic scenario assumption, not observation."}


def company():
    base = {name: fact(value, text) for name, value, text in [
        ("revenue", 100, "Revenue 100."), ("gross_profit", 40, "Gross profit 40."),
        ("operating_expenses", 20, "Operating expenses 20."),
        ("depreciation_amortization", 5, "D&A 5."), ("capital_expenditure", 8, "Capex 8."),
        ("operating_working_capital", 10, "NWC 10."), ("cash", 15, "Cash 15."), ("debt", 20, "Debt 20.")]}
    base["diluted_shares"] = fact(10, "Shares 10.", unit="shares")
    rows = []
    for period in ("Y1", "Y2"):
        values = {"gross_margin": .4, "opex_ratio": .2, "tax_rate": .2, "da_ratio": .05,
                  "capex_ratio": .08, "nwc_ratio": .1, "dilution_rate": .01,
                  "exposed_share": .5, "demand_growth": .2, "realization_rate": .8, "other_growth": .02}
        rows.append({"period": period, "inputs": {key: assumption(value, period) for key, value in values.items()}})
    return {"company": "TEST", "sector": "ai_infrastructure", "currency": "USD", "base_period": "FY2024",
            "base": base, "forecasts": rows,
            "valuation": {"cashflow_timing": "forward_12_month_periods",
                          "wacc": assumption(.1, "valuation"), "terminal_growth": assumption(.02, "valuation"),
                          "terminal_roic": assumption(.15, "valuation"),
                          "price": fact(12, "Price 12.", unit="USD/share", period="2025-05-01",
                                        observed_at="2025-05-01T20:00:00+00:00")},
            "scenarios": [{"name": "slower", "overrides": {"demand_growth": assumption(.1, "forecast")}},
                          {"name": "faster", "overrides": {"demand_growth": assumption(.3, "forecast")}}]}


def case():
    return {"sector": "ai_infrastructure", "as_of": ASOF, "deadline": "2026-06-01",
            "invalidation": "Revenue falls below the stated threshold.",
            "metrics": [{"target": "TEST", "metric": "revenue", "period": "FY2025", "unit": "USD",
                         "operator": "gte", "value": 110}], "company_model": {"spec": company()}, "method_evidence": {}}


def plan(*ids):
    return {"as_of": ASOF, "sector": "ai_infrastructure", "selected": [
        {"method_id": mid, "reason": "Synthetic test selects relevant documented procedure.", "trigger_source_ids": ["s1"]}
        for mid in ids]}


def execute(mid, payload=None, data=None, sources=None):
    data = deepcopy(data or case())
    if payload is not None:
        data["method_evidence"][mid] = payload
    return execute_method_plan(plan(mid), sources or [source()], data, ASOF)


class CatalogAndSelectionTests(unittest.TestCase):
    def test_catalog_preserves_exact_teacher_note_ids_and_is_independent_copy(self):
        catalog = method_catalog()
        self.assertEqual([r["parent_memory_id"] for r in catalog], list(range(575, 586)))
        self.assertEqual(len({r["id"] for r in catalog}), 11)
        self.assertTrue(all(r["original_memory_ids"] and r["teacher_source_ids"] and r["stop_criteria"] for r in catalog))
        catalog[0]["original_memory_ids"].clear()
        self.assertTrue(method_catalog()[0]["original_memory_ids"])

    def test_selector_is_bounded_and_never_uses_future_source(self):
        late = source("late", text="Short interest liquidation credit spread", published_at="2025-07-01T00:00:00+00:00",
                      available_at="2025-07-01T00:00:00+00:00")
        result = select_method_plan([source(), late], "ai_infrastructure", ASOF)
        self.assertLess(len(result["selected"]), 11)
        self.assertIn("late", result["excluded_future_source_ids"])
        self.assertNotIn("wk09", [m["method_id"] for m in result["selected"]])
        self.assertTrue(all("late" not in m["trigger_source_ids"] for m in result["selected"]))

    def test_unknown_duplicate_or_future_selection_rejected(self):
        for p in (plan("wk12"), plan("wk04", "wk04")):
            with self.assertRaises(ValueError):
                execute_method_plan(p, [source()], case(), ASOF)
        p = plan("wk04"); p["selected"][0]["trigger_source_ids"] = ["late"]
        with self.assertRaises(ValueError):
            execute_method_plan(p, [source()], case(), ASOF)

    def test_missing_method_data_requests_evidence_not_pass(self):
        result = execute("wk03")
        self.assertEqual(result["status"], "needs_evidence")
        self.assertEqual(result["results"][0]["status"], "unresolved")
        self.assertEqual(result["actions"][-1]["action"], "request_evidence")

    def test_explicit_selection_can_reach_all_methods_but_never_bypass_evidence(self):
        requested = [m["id"] for m in method_catalog()]
        p = select_method_plan([source()], "ai_infrastructure", ASOF, requested_method_ids=requested)
        self.assertEqual([m["method_id"] for m in p["selected"]], requested)
        result = execute_method_plan(p, [source()], case(), ASOF)
        self.assertEqual(next(r for r in result["results"] if r["method_id"] == "wk09")["status"], "unresolved")
        for invalid in ([], ["wk99"], ["wk01", "wk01"], "wk01"):
            with self.assertRaises(ValueError):
                select_method_plan([source()], "ai_infrastructure", ASOF, requested_method_ids=invalid)


class MechanismTests(unittest.TestCase):
    def chain(self):
        return {"links": [
            {"from": "demand", "to": "delivery", "direction": "positive", "lag_days": 30,
             "alternative": "capacity may constrain output", **quote("Demand supports delivery.")},
            {"from": "competition", "to": "delivery", "direction": "negative", "lag_days": 10,
             "alternative": "volume may compensate", **quote("Price competition offsets margin.")}]}

    def test_connected_countervailing_chain_records_actual_citation_checks(self):
        result = execute("wk02", self.chain())
        self.assertEqual(result["results"][0]["status"], "pass")
        self.assertEqual(result["results"][0]["output"]["nodes"], 3)
        self.assertEqual(sum(a["action"] == "validate_source_quote" for a in result["actions"]), 2)

    def test_disconnected_or_false_quote_is_blocked(self):
        payload = self.chain(); payload["links"][1]["to"] = "unrelated"
        self.assertEqual(execute("wk02", payload)["status"], "blocked")
        payload = self.chain(); payload["links"][0]["evidence_quote"] = "Invented assertion"
        self.assertEqual(execute("wk02", payload)["status"], "blocked")

    def test_positive_only_chain_exposes_missing_counterevidence(self):
        payload = self.chain(); payload["links"][1]["direction"] = "positive"
        self.assertEqual(execute("wk02", payload)["status"], "needs_evidence")

    def test_capacity_dates_calculate_delay_and_cannot_claim_future_delivery(self):
        payload = {"required_by": "2025-06-01", "stages": [{"name": "supply", "stage": "qualified",
                   "expected_date": "2025-07-01", **quote("Qualified supply expected 2025-07-01.")}],
                   "substitute": quote("Substitute supply available.")}
        result = execute("wk03", payload)
        self.assertEqual(result["results"][0]["output"][0]["days_after_requirement"], 30)
        payload["stages"][0]["stage"] = "delivered"
        self.assertEqual(execute("wk03", payload)["status"], "blocked")

    def test_layers_compute_separate_margins_and_reject_period_mixing(self):
        payload = {"layers": [{"name": "supplier", "revenue": fact(100, "Revenue 100."),
                               "gross_profit": fact(40, "Gross profit 40.")},
                              {"name": "retailer", "revenue": fact(100, "Revenue 100."),
                               "gross_profit": fact(20, "Retail gross profit 20.")}]}
        result = execute("wk06", payload)
        self.assertEqual([r["gross_margin"] for r in result["results"][0]["output"]], [.4, .2])
        payload["layers"][1]["revenue"]["period"] = "FY2023"
        self.assertEqual(execute("wk06", payload)["status"], "blocked")

    def test_future_evidence_cannot_enter_method_computation(self):
        late = source("s2", published_at="2025-07-01T00:00:00+00:00", available_at="2025-07-01T00:00:00+00:00")
        payload = self.chain(); payload["links"][0]["source_ids"] = ["s2"]
        self.assertEqual(execute("wk02", payload, sources=[source(), late])["status"], "blocked")

    def test_table_scale_requires_same_source_currency_heading(self):
        table = source(text="USD millions. Revenue 100. Gross profit 40. Other revenue 80. Other gross profit 20.")
        def scaled(value, text):
            return fact(value * 1000000, text, evidence_value=value, evidence_scale=1000000,
                        evidence_unit_quote="USD millions.")
        payload = {"layers": [{"name": "supplier", "revenue": scaled(100, "Revenue 100."),
                               "gross_profit": scaled(40, "Gross profit 40.")},
                              {"name": "retailer", "revenue": scaled(80, "Other revenue 80."),
                               "gross_profit": scaled(20, "Other gross profit 20.")}]}
        result = execute("wk06", payload, sources=[table])
        self.assertEqual(result["results"][0]["status"], "pass")
        self.assertEqual([r["gross_margin"] for r in result["results"][0]["output"]], [.4, .25])
        payload["layers"][0]["revenue"]["evidence_unit_quote"] = "USD thousands."
        self.assertEqual(execute("wk06", payload, sources=[table])["status"], "blocked")


class FinancialProcedureTests(unittest.TestCase):
    def test_numeric_and_cashflow_methods_recompute_instead_of_trusting_saved_result(self):
        data = case(); data["company_model"]["result"] = {"valuation": {"per_share": 999999}}
        result = execute("wk07", data=data)
        self.assertEqual(result["results"][0]["status"], "pass")
        self.assertNotEqual(result["results"][0]["output"]["per_share_value"], 999999)
        self.assertIn("recompute_company_model", [a["action"] for a in result["actions"]])
        data["company_model"]["spec"]["base"]["revenue"]["value"] = 999999
        self.assertEqual(execute("wk04", data=data)["status"], "blocked")

    def test_valuation_outputs_price_comparison_not_trade_signal(self):
        result = execute("wk08")
        self.assertEqual(result["results"][0]["status"], "pass")
        self.assertIn("upside_ratio", result["results"][0]["output"]["valuation"])
        self.assertNotIn("buy", result["results"][0]["output"])

    def test_cashflow_does_not_substitute_for_payer_evidence(self):
        result = execute("wk05")
        self.assertEqual(result["status"], "needs_evidence")
        self.assertTrue(result["results"][0]["output"]["forecast_cash_gaps"])
        payload = {"payer_chain": [{"payer": "customer", "payee": "supplier", "funding_type": "operating_cash",
                    **quote("Customer operating cash funds purchases.")}], "end_customer": quote("Final customers paid."),
                   "return_requirement": {"scope": "Synthetic supplier invested capital, not annual capex",
                    "invested_capital": fact(100, "Invested capital 100."),
                    "required_roic": assumption(.1, "annual"), "after_tax_operating_margin": assumption(.2, "annual")}}
        result = execute("wk05", payload)["results"][0]
        self.assertEqual(result["status"], "pass")
        self.assertEqual(result["output"]["capital_return_check"]["required_annual_revenue"], 50)

    def test_capital_return_reverse_calculation_rejects_currency_or_zero_margin(self):
        payload = {"return_requirement": {"scope": "Synthetic capital",
                    "invested_capital": fact(100, "Invested capital 100.", unit="EUR"),
                    "required_roic": assumption(.1, "annual"), "after_tax_operating_margin": assumption(.2, "annual")}}
        self.assertEqual(execute("wk05", payload)["status"], "blocked")
        payload["return_requirement"]["invested_capital"]["unit"] = "USD"
        payload["return_requirement"]["after_tax_operating_margin"]["value"] = 0
        self.assertEqual(execute("wk05", payload)["status"], "blocked")

    def test_expectation_comparison_keeps_guidance_distinct_from_missing_consensus(self):
        metadata = {"company": "TEST", "metric": "revenue", "period": "FY2025Q1", "unit": "USD", "basis": "GAAP"}
        actual = {**metadata, **fact(110, "Forecast 110.", period="FY2025Q1"), "reported_at": "2025-05-01T00:00:00+00:00"}
        estimate = {**metadata, **fact(100, "Revenue 100.", period="FY2025Q1", sid="early")}
        spec = {**metadata, "actual": actual, "benchmarks": [{"kind": "company_guidance",
                "issued_at": "2025-04-01T00:00:00+00:00", "estimate": estimate}]}
        early = source("early", published_at="2025-04-01T00:00:00+00:00", available_at="2025-04-01T00:00:00+00:00")
        data = case(); data["expectations"] = [{"spec": spec, "result": {"consensus_status": "available"}}]
        result = execute("wk01", data=data, sources=[source(), early])
        self.assertEqual(result["status"], "needs_evidence")
        self.assertFalse(result["results"][0]["output"]["market_consensus_available"])
        self.assertEqual(result["results"][0]["output"]["comparisons"][0]["comparisons"][0]["difference"], 10)


class FlowMarketAndVersionTests(unittest.TestCase):
    def test_flow_calculation_rejects_stock_and_unequal_window_substitution(self):
        payload = {"participant": "fund", "measure": "net_flow",
                   "before": fact(10, "Flow 10.", period="April", basis="same fund", window_days=30),
                   "after": fact(5, "Flow 5.", period="May", basis="same fund", window_days=30),
                   "catalyst": quote("Substitute supply available.")}
        self.assertEqual(execute("wk09", payload)["results"][0]["output"]["difference"], -5)
        payload["after"]["window_days"] = 31
        self.assertEqual(execute("wk09", payload)["status"], "blocked")
        payload["after"]["window_days"] = 30; payload["measure"] = "position_market_value"
        self.assertEqual(execute("wk09", payload)["status"], "blocked")

    def markets(self):
        return {"series": [
            {"name": "equity", "kind": "price", "start": fact(100, "Equity 100.", period="2025-04-01", date="2025-04-01"),
             "end": fact(110, "Equity 110.", period="2025-05-01", date="2025-05-01")},
            {"name": "yield", "kind": "yield", "start": fact(.03, "Yield 3%.", unit="ratio", period="2025-04-01", date="2025-04-01"),
             "end": fact(.04, "Yield 4%.", unit="ratio", period="2025-05-01", date="2025-05-01")}],
                "alternative_explanations": ["duration", "growth expectations"]}

    def test_market_changes_keep_percent_and_basis_points_separate(self):
        result = execute("wk10", self.markets())["results"][0]
        self.assertEqual(result["status"], "pass")
        self.assertEqual([(x["change"], x["change_unit"]) for x in result["output"]], [(10, "percent"), (100, "basis_points")])

    def test_market_dates_must_match(self):
        payload = self.markets(); payload["series"][1]["end"]["date"] = "2025-05-02"
        self.assertEqual(execute("wk10", payload)["status"], "blocked")

    def test_first_version_valid_but_result_does_not_claim_immutable_registration(self):
        result = execute("wk11")
        self.assertEqual(result["results"][0]["status"], "pass")
        self.assertEqual(result["results"][0]["output"]["prior_versions_checked"], 0)
        self.assertNotIn("registered_at", result)

    def test_store_added_fields_and_cached_results_do_not_change_replay(self):
        data = case()
        p = plan("wk04", "wk07", "wk08", "wk11")
        before = execute_method_plan(p, [source()], data, ASOF)
        data.update(id="case:test", version=1, created_at="2025-06-02T00:00:00+00:00", registered_at="2025-06-02T00:00:00+00:00")
        data["company_model"]["result"] = {"forged": True}
        data["analyst_methods"] = {"plan": p, "result": before}
        self.assertEqual(before, execute_method_plan(p, [source()], data, ASOF))

    def test_tampered_old_snapshot_and_reversed_metric_range_block(self):
        previous = {"version": 1, "as_of": "2025-05-01T00:00:00+00:00", "hypothesis": "old"}
        digest = hashlib.sha256(json.dumps(previous, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
        payload = {"prior_versions": [{"version": 1, "as_of": previous["as_of"], "snapshot": previous, "snapshot_sha256": digest}]}
        self.assertEqual(execute("wk11", payload)["results"][0]["status"], "pass")
        payload["prior_versions"][0]["snapshot"]["hypothesis"] = "rewritten"
        self.assertEqual(execute("wk11", payload)["status"], "blocked")
        data = case(); data["metrics"][0].update(operator="between", low=2, high=1)
        self.assertEqual(execute("wk11", data=data)["status"], "blocked")


if __name__ == "__main__":
    unittest.main()
