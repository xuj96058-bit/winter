import copy
from decimal import Decimal
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from early_winter.research_valuation import analyze_company, compare_expectations


ASOF = "2025-03-04T10:00:00+00:00"


def assumption(value, period, unit="ratio"):
    return {"value": value, "unit": unit, "period": period, "assumption": True,
            "reason": "Explicit diagnostic scenario, not a market forecast."}


def inputs(sector="ai_infrastructure"):
    lines = []
    def fact(name, value, unit="USD", period="FY2024"):
        quote = f"{name}: {value} {unit}."
        lines.append(quote)
        return {"value": value, "unit": unit, "period": period, "source_ids": ["annual"], "evidence_quote": quote}
    base = {name: fact(name, number) for name, number in {
        "revenue": 1000, "gross_profit": 500, "operating_expenses": 200,
        "operating_income": 300, "depreciation_amortization": 20,
        "capital_expenditure": 30, "operating_working_capital": 100, "cash": 20, "debt": 50,
    }.items()}
    base["diluted_shares"] = fact("diluted_shares", 100, "shares")
    ratios = {"gross_margin": .5, "opex_ratio": .2, "tax_rate": .2, "da_ratio": .02,
              "capex_ratio": .03, "nwc_ratio": .1, "dilution_rate": .01}
    if sector == "ai_infrastructure":
        ratios.update(exposed_share=.5, demand_growth=.1, realization_rate=.8, other_growth=.02)
    else:
        ratios.update(comparable_share=.9, traffic_growth=.03, ticket_growth=.02, new_space_growth=.01)
    forecasts = [{"period": f"Y{year}", "inputs": {name: assumption(value, f"Y{year}") for name, value in ratios.items()}}
                 for year in range(1, 6)]
    sources = [{"id": "annual", "published_at": "2025-02-01T12:00:00+00:00", "available_at": "2025-02-01T12:00:00+00:00",
                "url": "https://example.org/annual", "text": "\n".join(lines)},
               {"id": "price", "published_at": "2025-03-03T21:00:00+00:00", "text": "XYZ closing price USD 50 per share.",
                "url": "https://example.org/price"}]
    spec = {"company": "XYZ", "sector": sector, "currency": "USD", "base_period": "FY2024", "base": base,
            "forecasts": forecasts, "valuation": {
                "cashflow_timing": "forward_12_month_periods",
                "wacc": assumption(.1, "valuation"), "terminal_growth": assumption(.02, "valuation"),
                "terminal_roic": assumption(.15, "valuation"),
                "price": {"value": 50, "unit": "USD/share", "period": "2025-03-03", "source_ids": ["price"],
                          "evidence_quote": "XYZ closing price USD 50 per share.", "observed_at": "2025-03-03T21:00:00+00:00"}},
            "scenarios": [{"name": "downside", "overrides": {"gross_margin": assumption(.4, "forecast")}},
                          {"name": "upside", "overrides": {"gross_margin": assumption(.6, "forecast")}}]}
    return spec, sources


def expectations():
    metadata = {"company": "XYZ", "metric": "revenue", "period": "FY2024Q4", "unit": "USD", "basis": "GAAP_total"}
    def val(number, sid, quote):
        return {**metadata, "value": number, "source_ids": [sid], "evidence_quote": quote}
    sources = [{"id": "outcome", "published_at": "2025-02-20T21:00:00+00:00", "text": "Revenue USD 110.", "url": "https://example.org/outcome"},
               {"id": "guidance", "published_at": "2024-11-20T21:00:00+00:00", "text": "Revenue guidance USD 95 to USD 105.", "url": "https://example.org/guide"},
               {"id": "consensus", "published_at": "2025-02-19T21:00:00+00:00", "text": "Consensus revenue USD 108.", "url": "https://example.org/consensus"}]
    spec = {**metadata, "actual": {**val(110, "outcome", "Revenue USD 110."), "reported_at": "2025-02-20T21:00:00+00:00"},
            "benchmarks": [{"kind": "company_guidance", "issued_at": "2024-11-20T21:00:00+00:00",
                "range": {"low": val(95, "guidance", "Revenue guidance USD 95 to USD 105."),
                          "high": val(105, "guidance", "Revenue guidance USD 95 to USD 105.")}},
                {"kind": "analyst_consensus", "issued_at": "2025-02-19T21:00:00+00:00", "provider": "Example provider",
                 "contributor_count": 12, "estimate": val(108, "consensus", "Consensus revenue USD 108.")}]}
    return spec, sources


class CompanyModelTests(unittest.TestCase):
    def test_replay_survives_json_key_sorting_with_multi_variable_scenarios(self):
        spec, sources = inputs()
        spec['scenarios'][0]['overrides'] = {'opex_ratio': assumption(.25, 'forecast'),
                                           'gross_margin': assumption(.4, 'forecast')}
        spec['scenarios'][0]['valuation_overrides'] = {'wacc': assumption(.11, 'valuation'),
                                                      'terminal_growth': assumption(.01, 'valuation')}
        restored = json.loads(json.dumps(spec, sort_keys=True))
        self.assertEqual(analyze_company(spec, sources, ASOF), analyze_company(restored, sources, ASOF))

    def test_ai_revenue_cashflow_and_dilution_bridge(self):
        spec, sources = inputs()
        result = analyze_company(spec, sources, ASOF)
        first = result["forecasts"][0]
        self.assertEqual(first["revenue"], 1050)
        self.assertEqual(first["ebit"], 315)
        self.assertEqual(first["nopat"], 252)
        self.assertEqual(first["fcff"], 236.5)
        self.assertEqual(first["diluted_shares"], 101)
        self.assertEqual(first["period_start"], "2025-03-04")
        self.assertEqual(first["period_end"], "2026-03-04")
        self.assertEqual(result["base_reconciliation"]["status"], "consistent")
        self.assertEqual(result["base"]["net_debt"], 30)
        self.assertEqual(set(result["source_hashes"]), {"annual", "price"})
        self.assertEqual(analyze_company(spec, sources, ASOF), result)
        json.dumps(result)

    def test_retail_comparable_and_new_space_do_not_duplicate_revenue(self):
        spec, sources = inputs("consumer_retail")
        result = analyze_company(spec, sources, ASOF)
        self.assertAlmostEqual(result["forecasts"][0]["growth"], .05554)
        self.assertAlmostEqual(result["forecasts"][0]["revenue"], 1055.54)

    def test_terminal_growth_funds_reinvestment_and_ev_bridge(self):
        spec, sources = inputs()
        result = analyze_company(spec, sources, ASOF)
        val = result["valuation"]
        terminal_nopat = result["forecasts"][-1]["nopat"] * 1.02
        self.assertAlmostEqual(val["terminal_fcff"], terminal_nopat * (1 - .02 / .15))
        self.assertAlmostEqual(val["equity_value"], val["enterprise_value"] - 30)
        self.assertAlmostEqual(val["per_share"], val["equity_value"] / (100 * 1.01 ** 5))
        self.assertLess(result["scenarios"][1]["valuation"]["per_share"], val["per_share"])
        self.assertGreater(result["scenarios"][2]["valuation"]["per_share"], val["per_share"])

    def test_net_cash_is_added_not_subtracted(self):
        spec, sources = inputs()
        spec["base"]["cash"]["value"] = 80
        spec["base"]["cash"]["evidence_quote"] = "Cash USD 80."
        sources[0]["text"] += " Cash USD 80."
        result = analyze_company(spec, sources, ASOF)
        self.assertEqual(result["base"]["net_debt"], -30)
        self.assertAlmostEqual(result["valuation"]["equity_value"], result["valuation"]["enterprise_value"] + 30)

    def test_negative_operating_working_capital_supported(self):
        spec, sources = inputs("consumer_retail")
        spec["base"]["operating_working_capital"] = assumption(-30, "FY2024", "USD")
        for forecast in spec["forecasts"]:
            forecast["inputs"]["nwc_ratio"] = assumption(-.03, forecast["period"])
        result = analyze_company(spec, sources, ASOF)
        self.assertLess(result["forecasts"][0]["change_working_capital"], 0)
        self.assertTrue(any("基期仍包含假設" in x for x in result["limitations"]))

    def test_missing_or_future_evidence_rejected(self):
        spec, sources = inputs()
        sources[0]["available_at"] = "2025-04-01T00:00:00+00:00"
        with self.assertRaisesRegex(ValueError, "future"):
            analyze_company(spec, sources, ASOF)

    def test_wrong_currency_or_million_scale_rejected(self):
        spec, sources = inputs()
        spec["base"]["revenue"]["evidence_quote"] = "Revenue USD 1000 million."
        sources[0]["text"] += " Revenue USD 1000 million."
        with self.assertRaisesRegex(ValueError, "scale"):
            analyze_company(spec, sources, ASOF)
        spec, sources = inputs()
        sources[1]["text"] = "XYZ price EUR 50."
        spec["valuation"]["price"]["evidence_quote"] = "XYZ price EUR 50."
        with self.assertRaisesRegex(ValueError, "currency"):
            analyze_company(spec, sources, ASOF)

    def test_nonfinite_bool_and_period_mismatch_rejected(self):
        for value in [float("nan"), float("inf"), True, "1000"]:
            spec, sources = inputs()
            spec["base"]["revenue"]["value"] = value
            with self.assertRaises(ValueError):
                analyze_company(spec, sources, ASOF)
        spec, sources = inputs()
        spec["forecasts"][0]["inputs"]["tax_rate"]["period"] = "FY2024"
        with self.assertRaisesRegex(ValueError, "period"):
            analyze_company(spec, sources, ASOF)

    def test_operating_income_reconciliation_rejects_plug(self):
        spec, sources = inputs()
        spec["base"]["operating_income"]["value"] = 301
        spec["base"]["operating_income"]["evidence_quote"] = "EBIT USD 301."
        sources[0]["text"] += " EBIT USD 301."
        with self.assertRaisesRegex(ValueError, "reconcile"):
            analyze_company(spec, sources, ASOF)

    def test_wacc_growth_and_terminal_roic_consistency(self):
        for field, number in [("wacc", 0), ("terminal_growth", .1), ("terminal_roic", .02)]:
            spec, sources = inputs()
            spec["valuation"][field]["value"] = number
            with self.assertRaises(ValueError):
                analyze_company(spec, sources, ASOF)

    def test_price_cannot_be_assumed_future_or_before_market_close(self):
        for field, value in [("observed_at", "2025-03-05T21:00:00+00:00"),
                             ("observed_at", "2025-03-03T14:00:00+00:00"), ("assumption", True)]:
            spec, sources = inputs()
            spec["valuation"]["price"][field] = value
            with self.assertRaises(ValueError):
                analyze_company(spec, sources, ASOF)

    def test_zero_shares_and_nonconsecutive_years_rejected(self):
        spec, sources = inputs()
        spec["base"]["diluted_shares"] = assumption(0, "FY2024", "shares")
        with self.assertRaisesRegex(ValueError, "positive"):
            analyze_company(spec, sources, ASOF)
        spec, sources = inputs()
        spec["forecasts"] = [spec["forecasts"][0], spec["forecasts"][2]]
        with self.assertRaisesRegex(ValueError, "consecutive"):
            analyze_company(spec, sources, ASOF)

    def test_derived_disclosure_checked_and_linked(self):
        spec, sources = inputs()
        original = copy.deepcopy(spec["base"]["gross_profit"])
        cost = {"value": 500, "unit": "USD", "period": "FY2024", "source_ids": ["annual"], "evidence_quote": "COGS USD 500."}
        sources[0]["text"] += " COGS USD 500."
        spec["base"]["gross_profit"] = {"value": 500, "unit": "USD", "period": "FY2024", "derivation": {
            "operation": "subtract", "items": [spec["base"]["revenue"], cost]}}
        result = analyze_company(spec, sources, ASOF)
        node = next(x for x in result["trace"] if x["field"] == "base.gross_profit")
        self.assertEqual(node["source_ids"], ["annual"])
        spec["base"]["gross_profit"]["value"] = 499
        with self.assertRaisesRegex(ValueError, "reconcile"):
            analyze_company(spec, sources, ASOF)

    def test_reverse_implied_growth_is_explicit_conditional_sensitivity(self):
        spec, sources = inputs()
        result = analyze_company(spec, sources, ASOF)
        self.assertEqual(result["reverse_valuation"]["status"], "solved")
        self.assertIn("不是實際分析師共識", result["reverse_valuation"]["interpretation"])
        growth = result["reverse_valuation"]["required_constant_revenue_growth"]
        for row in spec["forecasts"]:
            row["inputs"]["exposed_share"]["value"] = 1
            row["inputs"]["realization_rate"]["value"] = 1
            row["inputs"]["demand_growth"]["value"] = growth
        self.assertAlmostEqual(analyze_company(spec, sources, ASOF)["valuation"]["per_share"], 50, places=8)

    def test_partial_fiscal_year_cannot_be_discounted_as_whole_future_year(self):
        spec, sources = inputs()
        spec["valuation"].pop("cashflow_timing")
        with self.assertRaisesRegex(ValueError, "partly elapsed"):
            analyze_company(spec, sources, ASOF)
        spec, sources = inputs()
        spec["forecasts"][0]["period"] = "FY2025"
        with self.assertRaisesRegex(ValueError, "consecutive"):
            analyze_company(spec, sources, ASOF)

    def test_table_unit_heading_is_exact_same_source_and_correct_scope(self):
        spec, sources = inputs()
        # 0.001 million USD = 1,000 USD. The heading is separate from the row.
        sources[0]["text"] += " USD millions except diluted shares in thousands. Revenue 0.001."
        spec["base"]["revenue"].update(evidence_quote="Revenue 0.001.", evidence_value=.001,
            evidence_scale=1000000, evidence_unit_quote="USD millions except diluted shares in thousands.")
        self.assertEqual(analyze_company(spec, sources, ASOF)["base"]["revenue"], 1000)
        spec["base"]["revenue"]["evidence_unit_quote"] = "USD billions"
        with self.assertRaisesRegex(ValueError, "same cited source"):
            analyze_company(spec, sources, ASOF)
        spec["base"]["revenue"]["evidence_unit_quote"] = "diluted shares in thousands"
        with self.assertRaisesRegex(ValueError, "unit heading"):
            analyze_company(spec, sources, ASOF)

    def test_table_heading_cannot_be_borrowed_from_another_source(self):
        spec, sources = inputs()
        sources[0]["text"] += " Revenue 0.001."
        sources[1]["text"] += " USD millions."
        spec["base"]["revenue"].update(source_ids=["annual", "price"], evidence_quote="Revenue 0.001.",
            evidence_value=.001, evidence_scale=1000000, evidence_unit_quote="USD millions.")
        with self.assertRaisesRegex(ValueError, "same cited source"):
            analyze_company(spec, sources, ASOF)


class ExpectationsTests(unittest.TestCase):
    def test_prior_guidance_and_consensus_separate(self):
        spec, sources = expectations()
        result = compare_expectations(spec, sources, ASOF)
        self.assertEqual(result["guidance_status"], "available")
        self.assertEqual(result["consensus_status"], "available")
        self.assertEqual(result["comparisons"][0]["status"], "above")
        self.assertEqual(result["comparisons"][0]["difference_from_midpoint"], 10)
        self.assertEqual(result["comparisons"][1]["difference"], 2)
        self.assertAlmostEqual(result["comparisons"][1]["relative_difference"], 2/108)

    def test_missing_consensus_remains_missing(self):
        spec, sources = expectations()
        spec["benchmarks"] = spec["benchmarks"][:1]
        self.assertEqual(compare_expectations(spec, sources, ASOF)["consensus_status"], "missing")

    def test_undisclosed_consensus_count_remains_unknown(self):
        spec, sources = expectations()
        spec["benchmarks"][1]["contributor_count"] = None
        result = compare_expectations(spec, sources, ASOF)
        self.assertEqual(result["consensus_status"], "available")
        self.assertEqual(result["consensus_coverage_status"], "count_unknown")

    def test_company_period_metric_or_basis_mismatch_rejected(self):
        for field, value in [("company", "ABC"), ("period", "FY2025Q4"), ("metric", "sales"), ("basis", "constant_currency")]:
            spec, sources = expectations()
            spec["benchmarks"][1]["estimate"][field] = value
            with self.assertRaisesRegex(ValueError, "must match"):
                compare_expectations(spec, sources, ASOF)

    def test_late_benchmark_and_backdated_issued_at_rejected(self):
        spec, sources = expectations()
        spec["benchmarks"][1]["issued_at"] = "2025-02-20T21:01:00+00:00"
        with self.assertRaisesRegex(ValueError, "precede"):
            compare_expectations(spec, sources, ASOF)
        spec, sources = expectations()
        sources[2]["available_at"] = "2025-02-21T00:00:00+00:00"
        with self.assertRaisesRegex(ValueError, "not available"):
            compare_expectations(spec, sources, ASOF)

    def test_one_analyst_or_fabricated_actual_not_consensus(self):
        spec, sources = expectations()
        spec["benchmarks"][1]["contributor_count"] = 1
        with self.assertRaisesRegex(ValueError, "two"):
            compare_expectations(spec, sources, ASOF)
        spec, sources = expectations()
        spec["actual"]["assumption"] = True
        with self.assertRaisesRegex(ValueError, "assumptions"):
            compare_expectations(spec, sources, ASOF)

    def test_cannot_move_actual_date_forward_to_admit_late_estimate(self):
        spec, sources = expectations()
        spec["actual"]["reported_at"] = "2025-02-22T21:00:00+00:00"
        with self.assertRaisesRegex(ValueError, "later than"):
            compare_expectations(spec, sources, ASOF)

    def test_range_reversal_and_untyped_benchmark_rejected(self):
        spec, sources = expectations()
        spec["benchmarks"][0]["range"]["low"], spec["benchmarks"][0]["range"]["high"] = spec["benchmarks"][0]["range"]["high"], spec["benchmarks"][0]["range"]["low"]
        with self.assertRaisesRegex(ValueError, "reversed"):
            compare_expectations(spec, sources, ASOF)
        spec, sources = expectations()
        spec["benchmarks"][0]["kind"] = "model_assumption"
        with self.assertRaisesRegex(ValueError, "kind"):
            compare_expectations(spec, sources, ASOF)


if __name__ == "__main__":
    unittest.main()
