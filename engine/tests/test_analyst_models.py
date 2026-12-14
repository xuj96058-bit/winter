"""Offline numerical checks with small, independently calculated annual examples."""
from copy import deepcopy
from datetime import datetime, timezone
import json
import unittest

from early_winter.analyst_models import SCHEMAS, brief, calculate_model, summary
from early_winter.analyst_models_segments import segment_fields
from early_winter.analyst_valuation import calculate_valuation


OBS = "2025-08-15T14:00:00Z"
NOW = datetime(2025, 8, 15, 14, tzinfo=timezone.utc)
END = "2025-06-30"
BASIS = dict(reporting_currency="USD", reason="analyst prose must not enter public records")
SPLIT = [dict(name="Software", weight=.6, ev_sales=5), dict(name="Devices", weight=.4, ev_sales=3)]
URL = "https://www.sec.gov/Archives/edgar/data/123/000000012325000001/aaa-20250630.htm"


def filing():
    """A minimal inline filing. Also includes a non-additive geographic breakdown."""
    header = """
    <html xmlns:xbrldi="http://xbrl.org/2006/xbrldi" xmlns:xbrli="http://www.xbrl.org/2003/instance"
          xmlns:ix="http://www.xbrl.org/2013/inlineXBRL" xmlns:us-gaap="http://fasb.org/us-gaap/2024"
          xmlns:dei="http://xbrl.sec.gov/dei/2024" xmlns:iso4217="http://www.xbrl.org/2003/iso4217"
          xmlns:ixt="http://www.xbrl.org/inlineXBRL/transformation/2022-02-16" xmlns:aaa="http://example.com/20250630">
    <body><ix:header>
    <xbrli:unit id="U_USD"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>
    <ix:nonNumeric name="dei:DocumentType" contextRef="C0">10-K</ix:nonNumeric>
    <ix:nonNumeric name="dei:EntityCentralIndexKey" contextRef="C0">0000000123</ix:nonNumeric>
    <ix:nonNumeric name="dei:TradingSymbol" contextRef="C0"><span>AAA</span></ix:nonNumeric>
    <ix:nonNumeric name="dei:DocumentFiscalPeriodFocus" contextRef="C0">FY</ix:nonNumeric>
    """
    facts = []
    for i, (member, amount) in enumerate([("", "0.500"), ("Software", "0.300"), ("Devices", "0.200"),
                                          ("Europe", "0.250")]):
        axis = "StatementGeographicalAxis" if i == 3 else "StatementBusinessSegmentsAxis"
        segment = (f'<xbrli:segment><xbrldi:explicitMember dimension="us-gaap:{axis}">'
                   f'aaa:{member}Member</xbrldi:explicitMember></xbrli:segment>') if member else ""
        header += f"""
        <xbrli:context id="C{i}"><xbrli:entity>
         <xbrli:identifier scheme="http://www.sec.gov/CIK">0000000123</xbrli:identifier>{segment}
        </xbrli:entity><xbrli:period><xbrli:startDate>2024-07-01</xbrli:startDate>
        <xbrli:endDate>2025-06-30</xbrli:endDate></xbrli:period></xbrli:context>
        """
        facts.append(f"""<ix:nonFraction name="us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax"
          contextRef="C{i}" unitRef="U_USD" scale="3" decimals="0" format="ixt:num-dot-decimal">{amount}</ix:nonFraction>""")
    return (header + "</ix:header>" + "".join(facts) + facts[0] + "</body></html>").encode()


def issuer(sources, symbol, first, cap):
    assignment = dict(symbol=symbol, period=END)
    for i, (role, fields) in enumerate({
        "profile": dict(marketCap=cap, currency="USD"),
        "income": {"Operating Income": 125, "Net Income": 80, "Total Revenue": 500},
        "balance": {"Total Assets": 500, "Total Liabilities Net Minority Interest": 260, "Stockholders Equity": 240,
                    "Cash And Cash Equivalents": 30, "Total Debt": 200, "Ordinary Shares Number": 40,
                    "Accounts Receivable": 70, "Accounts Payable": 30, "Inventory": 10, "Net PPE": 220},
        "cashflow": {"Beginning Cash Position": 20, "Operating Cash Flow": 110, "Investing Cash Flow": -70,
                     "Financing Cash Flow": -25, "Effect Of Exchange Rate Changes": -5, "End Cash Position": 30,
                     "Changes In Cash": 15, "Capital Expenditure": -35, "Change In Working Capital": -5,
                     "Depreciation And Amortization": 20},
    }.items(), first):
        eid = f"E{i}"
        args = dict(symbol=symbol)
        if role == "profile":
            tool, data = "get_company_info", dict(args, **fields)
        else:
            tool = "get_financials"
            args.update(freq="annual", statement=role)
            data = dict(args, rows=[{"item": k, END: v} for k, v in fields.items()])
        sources[eid] = dict(id=eid, tool=tool, arguments=args, data=data, available_at=OBS)
        if role != "cashflow":
            assignment[role] = eid
    return assignment


class Models(unittest.TestCase):
    def setUp(self):
        self.src = {}
        self.target = issuer(self.src, "AAA", 1, 800)
        self.peers = [issuer(self.src, "BBB", 5, 830), issuer(self.src, "CCC", 9, 1830)]
        self.specs = {
            "statements": dict(self.target, cashflow="E4", assumptions=dict(
                BASIS, revenue_growth=[.1, 0], operating_margin=.25, interest_rate=.05,
                da_sales=.04, capex_sales=.08, nwc_sales=.1, payout=.2, tax=.2)),
            "reverse_dcf": dict(self.target, cashflow="E4", assumptions=dict(
                BASIS, tax=.2, wacc=.08, terminal_growth=.02, years=5)),
            "peers": dict(self.target, peers=self.peers, assumptions=BASIS.copy()),
            "sotp": dict(self.target, assumptions=dict(BASIS, parts=deepcopy(SPLIT), corporate_cost_pv=100)),
        }

    def model(self, kind):
        spec = self.specs[kind]
        original = deepcopy((spec, self.src))
        out = calculate_model(kind, spec, self.src, NOW)
        saved = brief(kind, out, spec)
        self.assertNotIn(BASIS["reason"], json.dumps(saved, allow_nan=False))
        self.assertNotIn("facts", saved)
        if saved.get("segment_basis") != "reported":
            self.assertNotIn("Software", json.dumps(saved))
        for language in (0, 1):
            lines = summary(kind, saved, lambda *args: args[language])
            self.assertTrue(lines and all(isinstance(line, str) and line for line in lines))
        self.assertEqual(original, (spec, self.src))
        return out

    def test_examples_parse(self):
        self.assertEqual(set(SCHEMAS), set(self.specs))
        for kind, description in SCHEMAS.items():
            example, offset = json.JSONDecoder().raw_decode(description)
            self.assertGreater(len(description), offset)
            self.assertEqual(set(example["assumptions"]), set(self.specs[kind]["assumptions"]))

    def test_annual_statements_and_eps(self):
        out = self.model("statements")
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["share_basis"], "year_end_ordinary")
        self.assertEqual(out["evidence_ids"], ["E1", "E2", "E3", "E4"])
        self.assertEqual(out["facts"]["AAA"]["Net PPE"]["path"], "/rows/9/2025-06-30")
        self.assertEqual(out["base"]["eps"], 2)
        year, final = out["years"]
        self.assertEqual(year["period"], "2026-06-30")
        self.assertEqual((year["revenue"], year["ebit"], year["interest"], year["tax"]), (550, 137.5, 10, 25.5))
        self.assertEqual((year["net_income"], year["eps"], year["dividends"]), (102, 2.55, 20.4))
        self.assertEqual((year["cfo"], year["cfi"], year["cff"], year["cash"]), (119, -44, -20.4, 84.6))
        self.assertEqual((year["ppe"], year["ar_inventory"], year["ap"]), (242, 88, 33))
        self.assertEqual((year["assets"], year["liabilities"], year["equity"]), (584.6, 263, 321.6))
        self.assertEqual((final["cash"], final["equity"], final["delta_nwc"]), (144.2, 403.2, 0))
        for row in out["years"]:
            self.assertAlmostEqual(row["assets"], row["liabilities"] + row["equity"])
            self.assertEqual((row["balance_error"], row["cash_error"]), (0, 0))

    def test_dilution_and_unfunded_shortfall_are_not_hidden(self):
        self.src["E2"]["data"]["rows"].append({"item": "Diluted Average Shares", END: 50})
        self.specs["statements"]["assumptions"].update(operating_margin=-.2, capex_sales=.5)
        out = self.model("statements")
        self.assertEqual((out["status"], out["share_basis"]), ("limited", "weighted_diluted"))
        row = out["years"][0]
        self.assertEqual((row["tax"], row["dividends"], row["eps"]), (0, 0, -2.4))
        self.assertGreater(row["funding_gap"], 0)
        self.assertEqual(row["funding_gap"], -row["cash"])
        self.assertEqual(row["debt"], out["base"]["debt"])

    def test_elapsed_forecast_year_and_different_peer_sector_are_limited(self):
        cutoff = datetime(2026, 7, 1, tzinfo=timezone.utc)
        self.src["E1"]["available_at"] = cutoff.isoformat()
        out = calculate_model("statements", self.specs["statements"], self.src, cutoff)
        self.assertEqual(out["status"], "limited")
        self.assertTrue(any("already ended" in reason for reason in out["warnings"]))
        self.src["E1"]["available_at"] = OBS
        self.src["E9"]["data"]["sector"] = "Healthcare"
        self.assertEqual(self.model("peers")["status"], "limited")

    def test_opening_imbalance_and_missing_cashflow_details_fail_closed(self):
        for eid, index in [("E3", 0), ("E3", 3), ("E4", 0), ("E4", 4), ("E4", 6)]:
            row = self.src[eid]["data"]["rows"][index]
            row[END] += 1
            with self.subTest(row=row["item"]), self.assertRaises(ValueError):
                self.model("statements")
            row[END] -= 1
        self.src["E4"]["data"]["rows"][2][END] = None
        with self.assertRaises(ValueError):
            self.model("statements")

    def test_reverse_dcf_reprices_forward_model(self):
        spec = self.specs["reverse_dcf"]
        for rate in (-.15, .06, .55):
            flows = [80 * (1+rate)**i for i in range(1, 6)]
            target = sum(v/(1.08**n) for n, v in enumerate(flows, 1)) + flows[-1]*1.02/.06/1.08**5 - 170
            self.src["E1"]["data"]["marketCap"] = target
            out = self.model("reverse_dcf")
            self.assertEqual(out["status"], "ok")
            self.assertAlmostEqual(out["implied_growth"], rate)
            self.assertAlmostEqual(out["modeled_equity"], target)
            self.assertLess(out["relative_error"], 1e-12)
            forward = deepcopy(spec)
            a = forward["assumptions"]
            a["growth"] = [out["implied_growth"]] * a.pop("years")
            price = calculate_valuation("dcf", forward, self.src, NOW)
            self.assertAlmostEqual(price["equity_value"], target)

    def test_reverse_unattainable_target_is_not_clipped(self):
        self.src["E1"]["data"]["marketCap"] = 1e11
        out = self.model("reverse_dcf")
        self.assertEqual(out["status"], "limited")
        self.assertIsNone(out["implied_growth"])
        self.assertIsNone(out["relative_error"])

    def test_peer_medians_exclude_target_and_reconcile_ev_to_equity(self):
        out = self.model("peers")
        self.assertEqual(out["target"]["ev_sales"], 1.94)
        self.assertEqual(out["medians"], {"ev_sales": 3, "pe": 16.625})
        self.assertEqual(out["implied_equity"], {"ev_sales": 1330, "pe": 1330})
        self.assertEqual(out["per_share"]["pe"], 33.25)
        self.assertEqual(len(out["evidence_ids"]), 9)
        self.src["E6"]["data"]["rows"][1][END] = -5
        out = self.model("peers")
        self.assertEqual(out["status"], "limited")
        self.assertIsNone(out["medians"]["pe"])
        self.assertIsNone(out["per_share"]["pe"])
        self.assertEqual(out["medians"]["ev_sales"], 3)

    def test_peer_identity_time_and_denominators(self):
        self.src["E6"]["data"]["rows"][2]["item"] = "Operating Revenue"
        with self.assertRaises(ValueError):
            self.model("peers")
        for eid in ("E2", "E10"):
            self.src[eid]["data"]["rows"][2]["item"] = "Operating Revenue"
        self.assertEqual(self.model("peers")["sales_basis"], "Operating Revenue")
        self.src["E5"]["available_at"] = "2025-08-14T13:59:59Z"
        with self.assertRaisesRegex(ValueError, "aligned"):
            self.model("peers")
        self.src["E5"]["available_at"] = OBS
        self.peers[0]["period"] = "2025-02-28"
        with self.assertRaisesRegex(ValueError, "aligned"):
            self.model("peers")
        self.peers[0] = self.target
        with self.assertRaisesRegex(ValueError, "distinct"):
            self.model("peers")

    def test_unreported_segment_scenarios_require_total_sales(self):
        out = self.model("sotp")
        self.assertEqual((out["status"], out["segment_basis"]), ("limited", "assumed"))
        self.assertEqual((out["enterprise_value"], out["equity_value"], out["per_share"]), (2000, 1830, 45.75))
        a = self.specs["sotp"]["assumptions"]
        for part in a["parts"]:
            part["revenue"] = 500 * part.pop("weight")
        out = self.model("sotp")
        self.assertEqual((out["status"], out["segment_basis"]), ("limited", "supplied"))
        self.assertEqual(out["per_share"], 45.75)
        a["parts"][0]["revenue"] -= 1
        with self.assertRaisesRegex(ValueError, "reconcile"):
            self.model("sotp")

    def test_inline_xbrl_annual_segments_and_issuer_reconciliation(self):
        fields = segment_fields(filing(), "AAA", END, URL)
        self.assertEqual(fields["segment_reconciliation"]["revenue"], 500)
        self.assertEqual([r["revenue"] for r in fields["segments"]], [200, 300])
        data = dict(fields, form="10-K", report_date=END, symbol="AAA", document_sha256="1"*64,
                    accession="0000000123-25-000001")
        self.src["E13"] = dict(id="E13", tool="research_company_disclosures", data=data, url=URL,
                               arguments=dict(symbol="AAA"), available_at=OBS)
        spec = self.specs["sotp"]
        spec["segment_source"] = "E13"
        with self.assertRaises(ValueError):
            self.model("sotp")  # reported and assumed weights cannot be combined
        for part in spec["assumptions"]["parts"]:
            del part["weight"]
        out = self.model("sotp")
        self.assertEqual((out["status"], out["segment_basis"]), ("ok", "reported"))
        self.assertEqual(out["per_share"], 45.75)
        self.assertEqual(out["parts"][0]["revenue"], 300)
        self.assertEqual(out["facts"]["AAA"]["segment_1"]["id"], "E13")
        self.assertEqual(brief("sotp", out, spec)["parts"][0]["source"], "E13/segments/1/revenue")
        for key, bad in [("accession", "0000000123-25-000002"), ("report_date", "2024-06-30"),
                         ("form", "10-Q"), ("currency", "JPY"), ("segment_reconciliation", None)]:
            old, data[key] = data[key], bad
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.model("sotp")
            data[key] = old
        self.src["E2"]["data"]["rows"][2][END] = 501
        with self.assertRaisesRegex(ValueError, "Conflicting SEC"):
            self.model("sotp")

    def test_inline_xbrl_failures_leave_original_disclosure_unenriched(self):
        doc = filing()
        for old, new in [(b"0.300", b"0.301"), (b"0.500", b"0.501"), (b'unitRef="U_USD"', b'unitRef="Unknown"'),
                         (b"iso4217:USD", b"iso4217:GBP"), (b"2024-07-01", b"2025-04-01"),
                         (b"0000000123", b"0000000124"), (b"10-K", b"10-Q"), (b">FY<", b">Q2<"),
                         (b">AAA<", b">BBB<"), (b"StatementBusinessSegmentsAxis", b"ProductOrServiceAxis"),
                         (b"SoftwareMember", b"DevicesMember"), (b'scale="3"', b'sign="-" scale="3"'),
                         (b'context id="C1"', b'context id="C2"'), (b"<html ", b"<!DOCTYPE html><html ")]:
            with self.subTest(old=old):
                self.assertFalse(segment_fields(doc.replace(old, new, 1), "AAA", END, URL))
        self.assertFalse(segment_fields(doc, "AAA", END, URL.replace("www.sec.gov", "example.org")))
        self.assertFalse(segment_fields(doc, "AAA", END, URL.replace("/123/", "/456/")))
        self.assertFalse(segment_fields(doc, "AAA", "2024-06-30", URL))
        self.assertFalse(segment_fields(b"<html>", "AAA", END, URL))

    def test_fail_closed_on_unauthorized_inputs_and_unsupported_assumptions(self):
        for kind, key, bad in [
                ("statements", "revenue_growth", [True, 0]), ("statements", "revenue_growth", [0]),
                ("statements", "revenue_growth", [0, -1]), ("statements", "nwc_sales", -.8),
                ("statements", "da_sales", 1), ("statements", "interest_rate", "5%"),
                ("reverse_dcf", "years", True), ("reverse_dcf", "years", 11),
                ("reverse_dcf", "wacc", .02), ("reverse_dcf", "tax", float("inf")),
                ("sotp", "parts", [SPLIT[0], SPLIT[0]]), ("sotp", "corporate_cost_pv", -1),
                ("peers", "reporting_currency", "JPY"), ("peers", "reason", "")]:
            a = self.specs[kind]["assumptions"]
            old, a[key] = a[key], bad
            with self.subTest(key=key, bad=bad), self.assertRaises(ValueError):
                self.model(kind)
            a[key] = old
        self.specs["statements"]["revenue"] = 500
        with self.assertRaises(ValueError):
            self.model("statements")

    def test_evidence_integrity_and_fiscal_basis(self):
        for eid, key, bad in [("E1", "sector", "Financial Services"), ("E2", "freq", "quarterly"),
                              ("E3", "currency", "HKD"), ("E4", "scale", 1000), ("E4", "symbol", "BBB")]:
            old = self.src[eid]["data"]
            self.src[eid]["data"] = {**old, key: bad}
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.model("statements")
            self.src[eid]["data"] = old
        self.src["E2"]["available_at"] = "2025-08-15T14:00:01Z"
        with self.assertRaises(ValueError):
            self.model("statements")
        self.src["E2"]["available_at"] = OBS
        self.src["E1"]["sha256"] = "0"*64
        with self.assertRaises(ValueError):
            self.model("statements")
