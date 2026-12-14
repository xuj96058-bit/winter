"""Offline A1 receipt shapes and independently worked financial identities."""
from copy import deepcopy
from datetime import datetime, timezone
import json
import unittest

from early_winter.analyst_valuation import SCHEMAS, calculate_valuation


END = "2025-06-30"
OBS = "2025-08-15T14:00:00Z"
NOW = datetime(2025, 8, 15, 14, tzinfo=timezone.utc)
BASIS = dict(reporting_currency="USD", reason="USD single-currency illustration, no FX adjustment")
RATES = dict(BASIS, tax=.2, rf=.035, erp=.05, debt_cost=.05)


def statement(eid, name, fields):
    dimensions = dict(symbol="ABC", statement=name, freq="annual")
    rows = [{"item": item, END: value, "2024-06-30": 99} for item, value in fields]
    return dict(id=eid, tool="get_financials", arguments=dimensions.copy(), available_at=OBS,
                data=dict(dimensions, rows=rows))


def sec(eid, metric, tag, value):
    origin = dict(form="10-K", accession="0000001234-25-000001", accepted_at=OBS, tag=tag,
                  start="2024-07-01", end=END, value=value, unit="USD")
    item = dict(start=origin["start"], end=END, value=value, basis="filed", sources=[origin])
    return dict(id=eid, tool="research_filing_financials", arguments={"symbol": "ABC"}, available_at=OBS,
                data=dict(symbol="ABC", metric=metric, unit="USD", report_end=END, periods=dict(fiscal_ytd=item)))


class ValuationTests(unittest.TestCase):
    def setUp(self):
        self.sources = {
            "E1": dict(id="E1", tool="get_company_info", arguments=dict(symbol="ABC"), available_at=OBS,
                       data=dict(symbol="ABC", currency="USD", marketCap=800, beta=1.1, trailingPE=12,
                                 forwardPE=10, priceToBook=2.5)),
            "E2": statement("E2", "income", [("Operating Income", 125), ("Net Income", 80),
                                             ("Total Revenue", 500), ("EBITDA", 145)]),
            "E3": statement("E3", "balance", [("Total Debt", 200), ("Cash And Cash Equivalents", 30),
                                               ("Ordinary Shares Number", 40)]),
            "E4": statement("E4", "cashflow", [("Capital Expenditure", -35), ("Change In Working Capital", -5),
                                               ("Depreciation And Amortization", 20)]),
            "E5": sec("E5", "operating_income", "OperatingIncomeLoss", 125),
            "E6": sec("E6", "revenue", "Revenues", 500),
            "E7": sec("E7", "net_income", "NetIncomeLoss", 80),
        }
        self.profile = dict(symbol="ABC", profile="E1")
        self.fy = dict(self.profile, period=END, balance="E3")
        self.spec = dict(self.fy, income="E2", cashflow="E4",
                         assumptions=dict(RATES, growth=[.10, .05], terminal_growth=.02))

    def run_calc(self, kind="dcf", spec=None):
        result = calculate_valuation(kind, self.spec if spec is None else spec, self.sources, NOW)
        json.dumps(result, allow_nan=False)
        return result

    def test_market_weighted_wacc(self):
        self.assertEqual(set(SCHEMAS), {"dcf", "wacc", "multiples"})
        result = self.run_calc("wacc", dict(self.fy, assumptions=RATES))
        self.assertEqual(result["cost_of_equity"], .09)
        self.assertEqual(result["after_tax_debt_cost"], .04)
        self.assertAlmostEqual(result["wacc"], .8*.09+.2*.04)
        self.assertEqual(result["facts"]["Total Debt"]["path"], "/rows/0/2025-06-30")
        self.assertEqual(result["evidence_ids"], ["E1", "E3"])

    def test_fcff_terminal_value_and_two_axes(self):
        original = deepcopy((self.spec, self.sources))
        result = self.run_calc()
        self.assertEqual(result["base_fcff"], 100+20-35-5)
        self.assertEqual(result["fcff"], [88, 92.4])
        tv = 92.4*1.02/(.08-.02)
        price = (88/1.08+(92.4+tv)/1.08**2-170)/40
        self.assertAlmostEqual(result["terminal_value"], tv)
        self.assertAlmostEqual(result["per_share"], price)
        grid = result["sensitivity"]["per_share"]
        self.assertAlmostEqual(grid[1][1], price)
        self.assertLess(grid[2][1], price)
        self.assertGreater(grid[1][2], price)
        self.assertTrue(any("75%" in warning for warning in result["warnings"]))
        self.assertTrue(any("currency" in warning for warning in result["warnings"]))
        self.assertEqual(original, (self.spec, self.sources))

    def test_gordon_singular_cells_explicitly_unavailable(self):
        self.spec["assumptions"] = dict(BASIS, growth=[0], tax=.2, wacc=.03, terminal_growth=.02)
        result = self.run_calc()
        self.assertIsNone(result["sensitivity"]["per_share"][0][1])
        self.assertIsNone(result["sensitivity"]["per_share"][1][2])
        self.assertNotIn("beta", result["facts"])

    def test_profile_and_recomputed_fiscal_multiples_have_distinct_denominators(self):
        basic = self.run_calc("multiples", self.profile)
        self.assertEqual(basic["multiples"], {"trailingPE":12, "forwardPE":10, "priceToBook":2.5})
        spec = dict(self.fy, income="E2", assumptions=BASIS)
        full = self.run_calc("multiples", spec)["multiples"]
        self.assertEqual(full["market_cap_net_income_fy"], 10)
        self.assertAlmostEqual(full["ev_sales_fy"], 970/500)
        self.assertAlmostEqual(full["ev_ebitda_fy"], 970/145)
        rows = self.sources["E2"]["data"]["rows"]
        rows[2]["item"], rows[3]["item"] = "Operating Revenue", "Normalized EBITDA"
        adjusted = self.run_calc("multiples", spec)["multiples"]
        self.assertNotIn("ev_sales_fy", adjusted)
        self.assertNotIn("ev_ebitda_fy", adjusted)
        self.assertEqual(adjusted["ev_operating_revenue_fy"], full["ev_sales_fy"])
        self.assertEqual(adjusted["ev_normalized_ebitda_fy"], full["ev_ebitda_fy"])

    def test_annual_sec_facts_can_replace_yahoo(self):
        del self.spec["income"]
        self.spec["sec"] = {"operating_income":"E5"}
        result = self.run_calc()
        self.assertEqual(set(result["evidence_ids"]), {"E1", "E3", "E4", "E5"})
        self.assertEqual(result["facts"]["operating_income"]["path"], "/periods/fiscal_ytd/value")
        self.assertEqual(result["base_fcff"], 80)
        other = dict(self.fy, sec=dict(revenue="E6", net_income="E7"), assumptions=BASIS)
        self.assertEqual(self.run_calc("multiples", other)["multiples"]["price_sales_fy"], 1.6)

    def test_reject_forged_or_incompatible_filing(self):
        del self.spec["income"]
        self.spec["sec"] = {"operating_income":"E5"}
        data = self.sources["E5"]["data"]
        source = data["periods"]["fiscal_ytd"]["sources"][0]
        for target, key, bad in [(data,"unit","EUR"), (data,"metric","net_income"),
                (source,"form","10-Q"), (source,"tag","NetIncomeLoss"), (source,"value",1),
                (source,"start","2025-01-01"), (source,"accepted_at","2025-08-15T14:00:01Z")]:
            old = target[key]
            target[key] = bad
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.run_calc()
            target[key] = old

    def test_same_metric_disagreement_and_scale_do_not_silently_pass(self):
        self.spec["sec"] = {"operating_income":"E5"}
        result = self.run_calc()
        self.assertEqual(set(result["evidence_ids"]), set(self.sources) - {"E6", "E7"})
        reported = self.sources["E2"]["data"]["rows"][0]
        reported[END] = 124
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            self.run_calc()
        reported[END] = 125
        for key, bad in (("scale", 1000), ("unit", "USD million"), ("currency", "JPY")):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "unit"):
                reported[key] = bad
                self.run_calc()
            del reported[key]

    def test_reject_invalid_scope_identity_time_and_currency(self):
        with self.assertRaises(ValueError):
            calculate_valuation("dcf", self.spec, self.sources, NOW.replace(tzinfo=None))
        for eid, key, bad in [("E1","symbol","XYZ"), ("E1","resolved_symbol","XYZ"),
                ("E3","freq","quarterly"), ("E4","statement","balance"), ("E4","currency","JPY"),
                ("E1","financialCurrency","CNY"), ("E1","quoteType","ETF"), ("E1","sector","Financial Services")]:
            old = self.sources[eid]["data"]
            self.sources[eid]["data"] = {**old, key:bad}
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.run_calc()
            self.sources[eid]["data"] = old
        for key, bad in [("id","E8"), ("tool","get_history"), ("sha256","0"*64),
                         ("available_at","2025-08-15T14:00:01Z")]:
            old = self.sources["E2"]
            self.sources["E2"] = {**old, key:bad}
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.run_calc()
            self.sources["E2"] = old

    def test_fail_closed_on_unusable_cashflow_and_assumption_inputs(self):
        for key, bad in [("growth",[]), ("growth",[True]), ("growth",[-1]), ("growth",[float("nan")]),
                ("tax",21), ("reason"," "), ("terminal_growth",.08), ("wacc",.08),
                ("reporting_currency","EUR"), ("debt_cost",float("inf"))]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.run_calc(spec=dict(self.spec, assumptions={**self.spec["assumptions"], key:bad}))
        for eid, i, bad in [("E4",0,35), ("E4",0,-500), ("E4",1,None), ("E3",2,0), ("E3",0,-100)]:
            row = self.sources[eid]["data"]["rows"][i]
            old, row[END] = row[END], bad
            with self.subTest(row=i), self.assertRaises(ValueError):
                self.run_calc()
            row[END] = old
        rows = self.sources["E2"]["data"]["rows"]
        rows.append(rows[0].copy())
        with self.assertRaisesRegex(ValueError, "Ambiguous"):
            self.run_calc()
