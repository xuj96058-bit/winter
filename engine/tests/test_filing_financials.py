"""Point-in-time tests for A1's issuer filing financials."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from early_winter.filing_financials import fetch_filing_financials


CIK = 1234
TICKER = "STUB"
ENDS = ("2022-12-31", "2023-03-31", "2023-06-30", "2023-09-30", "2023-12-31",
        "2024-03-31", "2024-06-30", "2024-09-30", "2024-12-31")
TAGS = {"cash": "NetCashProvidedByUsedInOperatingActivities", "sales": "Revenues",
        "profit": "OperatingIncomeLoss", "eps": "EarningsPerShareDiluted",
        "inventory": "InventoryNet"}


class CapturedSEC:
    def __init__(self):
        self.reports = []
        self.facts = {}
        for number, end in enumerate(ENDS, start=1):
            year, month = int(end[:4]), int(end[5:7])
            next_month = month % 12 + 1
            filed = f"{year + (month == 12)}-{next_month:02d}-20"
            self.report(end, "10-K" if month == 12 else "10-Q", filed)

    def report(self, end, form, filed):
        number = len(self.reports) + 1
        row = dict(accessionNumber=f"0000001234-24-{number:06d}", form=form, filingDate=filed,
                   acceptanceDateTime=filed + "T18:15:00Z", reportDate=end,
                   primaryDocument=f"stub{number}.htm", items="")
        self.reports.append(row)
        return number - 1

    def fact(self, metric, report, start, end, value):
        row = self.reports[report]
        fact = dict(accn=row["accessionNumber"], form=row["form"], filed=row["filingDate"], end=end, val=value)
        if start:
            fact["start"] = start
        unit = "USD/shares" if metric == "eps" else "USD"
        units = self.facts.setdefault(TAGS[metric], {"units": {}})["units"]
        units.setdefault(unit, []).append(fact)

    def __call__(self, url):
        if url.endswith("/company_tickers.json"):
            doc = {"0": {"cik_str": CIK, "ticker": TICKER}}
        elif "/submissions/" in url:
            recent = {key: [r[key] for r in self.reports] for key in self.reports[0]}
            doc = {"cik": CIK, "tickers": [TICKER], "filings": {"recent": recent}}
        elif "/companyfacts/" in url:
            doc = {"cik": CIK, "facts": {"us-gaap": self.facts}}
        else:
            raise AssertionError("unexpected URL: " + url)
        return json.dumps(doc).encode(), "application/json"

    def result(self, metrics, end="2024-06-30", cutoff="2024-11-01T00:00:00Z"):
        return fetch_filing_financials(TICKER, cutoff, metrics=metrics, period_end=end, fetch=self)


class FilingFinancialTests(unittest.TestCase):
    def setUp(self):
        self.sec = CapturedSEC()
        for i, year, q1, ytd, sales, profit in (
                (1,2023,100,200,400,40), (5,2024,130,215,600,72)):
            self.sec.fact("cash", i, f"{year}-01-01", f"{year}-03-31", q1)
            self.sec.fact("cash", i+1, f"{year}-01-01", f"{year}-06-30", ytd)
            for metric, value in (("sales", sales), ("profit", profit)):
                self.sec.fact(metric, i+1, f"{year}-01-01", f"{year}-06-30", 2*value)
                self.sec.fact(metric, i+1, f"{year}-04-01", f"{year}-06-30", value)
            self.sec.fact("inventory", i+1, None, f"{year}-06-30", sales // 10)

    def test_single_quarter_and_half_year_have_independent_comparisons_and_sources(self):
        result = self.sec.result(["operating_cash_flow", "operating_margin", "inventory"])
        self.assertEqual(result["status"], "ok", result["diagnostics"])
        cash, margin, inventory = (doc["data"] for doc in result["documents"])
        quarter = cash["periods"]["quarter"]
        self.assertEqual((quarter["value"], quarter["formula"], quarter["start"]),
                         (85, "215 - 130", "2024-04-01"))
        self.assertEqual(len({s["url"] for s in quarter["sources"]}), 2)
        self.assertEqual(cash["periods"]["fiscal_ytd"]["basis"], "filed")
        self.assertEqual(cash["yoy"]["quarter"]["value"], -15)
        self.assertEqual(cash["yoy"]["fiscal_ytd"]["value"], 7.5)
        self.assertEqual(margin["yoy"]["quarter"], {"value": 2, "unit": "pp"})
        self.assertEqual(inventory["periods"]["period_end"]["value"], 60)
        self.assertNotIn("start", inventory["periods"]["period_end"])

    def test_future_restatements_and_intraday_cutoff(self):
        amendment = self.sec.report("2024-06-30", "10-Q/A", "2024-08-05")
        self.sec.fact("cash", amendment, "2024-01-01", "2024-06-30", 300)
        prior = self.sec.result(["operating_cash_flow"], cutoff="2024-08-05T18:14:59Z")
        after = self.sec.result(["operating_cash_flow"], cutoff="2024-08-05T18:15:01Z")
        self.assertEqual(prior["documents"][0]["data"]["periods"]["quarter"]["value"], 85)
        self.assertEqual(after["documents"][0]["data"]["periods"]["quarter"]["value"], 170)
        before = self.sec.result(["revenue"], cutoff="2024-07-20T18:14:59Z")
        self.assertEqual(before["status"], "unavailable")

    def test_annual_minus_nine_months_but_no_derived_eps(self):
        for metric, ytd, year in (("cash", 400, 525), ("eps", 3.3, 4.6)):
            self.sec.fact(metric, 7, "2024-01-01", "2024-09-30", ytd)
            self.sec.fact(metric, 8, "2024-01-01", "2024-12-31", year)
        result = self.sec.result(["operating_cash_flow","diluted_eps"], end="2024-12-31",
                                 cutoff="2025-02-22T18:15:00Z")
        cash, eps = (d["data"] for d in result["documents"])
        self.assertEqual(cash["periods"]["quarter"]["value"], 125)
        self.assertNotIn("quarter", eps["periods"])
        self.assertEqual(eps["periods"]["fiscal_ytd"]["value"], 4.6)

    def test_conflicts_or_wrong_units_cannot_create_zero_or_fake_comparison(self):
        self.sec.fact("cash", 6, "2024-01-01", "2024-06-30", 9999)
        units = self.sec.facts[TAGS["sales"]]["units"]
        units["EUR"] = units.pop("USD")
        result = self.sec.result(["operating_cash_flow","revenue"])
        self.assertEqual(result["status"], "unavailable")
        self.assertTrue(result["diagnostics"])

    def test_public_surface_returns_explained_failure_without_identity(self):
        remote = Mock(return_value={"documents": [], "diagnostics": ["remote_offline"]})
        with patch.dict("os.environ", {"SEC_USER_AGENT": ""}), patch.dict(
                "sys.modules", {"early_winter.filing_mcp": SimpleNamespace(fetch_mcp_financials=remote)}):
            result = fetch_filing_financials(TICKER, metrics=["revenue"])
        remote.assert_called_once()
        self.assertEqual(result["diagnostics"], ["sec_contact_not_configured", "remote_offline"])
        self.assertEqual(result["missing_metrics"], ["revenue"])
        self.assertEqual(self.sec.result(["injected_metric"])["diagnostics"], ["unknown_financial_metric"])

    def test_anonymous_remote_fallback_preserves_date_and_one_query_per_batch(self):
        recorded = self.sec.result(["revenue", "operating_cash_flow"])
        remote = Mock(return_value=recorded)
        with patch.dict("os.environ", {"SEC_USER_AGENT": ""}), patch.dict(
                "sys.modules", {"early_winter.filing_mcp": SimpleNamespace(fetch_mcp_financials=remote)}):
            result = fetch_filing_financials(TICKER, "2024-11-01T00:00:00Z", metrics=["revenue","operating_cash_flow"],
                                             period_end="2024-06-30")
            self.sec.result(["inventory"])  # Replay with an injected fetch is fully offline.
        remote.assert_called_once_with(TICKER, "2024-11-01T00:00:00+00:00",
                                       metrics=["revenue","operating_cash_flow"], period_end="2024-06-30")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["documents"], recorded["documents"])
        self.assertEqual(result["missing_metrics"], [])

    def test_remote_input_cannot_overwrite_direct_evidence_or_shift_its_date(self):
        from datetime import datetime, timezone
        from copy import deepcopy
        from early_winter.filing_financials import _supplement_from_mcp
        base = self.sec.result(["operating_cash_flow"])["documents"]
        remote_doc = deepcopy(base[0])
        del base[0]["data"]["periods"]["quarter"]
        other = deepcopy(remote_doc)
        other["data"]["report_end"] = "2024-09-30"
        future = deepcopy(remote_doc)
        future["available_at"] = "2025-05-01T00:00:00Z"
        response = {"documents": [other, future, remote_doc], "diagnostics": []}
        remote = Mock(return_value=response)
        with patch.dict("sys.modules", {"early_winter.filing_mcp": SimpleNamespace(fetch_mcp_financials=remote)}):
            docs, issues = _supplement_from_mcp(TICKER, datetime(2024,11,1,tzinfo=timezone.utc),
                ["operating_cash_flow"], "2024-06-30", base,
                ["operating_cash_flow.quarter: comparable SEC fact unavailable"])
        self.assertEqual(issues, [])
        self.assertEqual(len(docs), 2)
        self.assertEqual(docs[0], base[0])
        self.assertEqual(set(docs[1]["data"]["periods"]), {"quarter"})
        self.assertNotIn("YoY", docs[1]["data"]["summary"])

    def test_later_earnings_release_prevents_false_latest_claim(self):
        report = self.sec.report("2024-07-30", "8-K", "2024-07-30")
        self.sec.reports[report]["items"] = "2.02,9.01"
        result = self.sec.result(["revenue"], end="", cutoff="2024-07-31T00:00:00Z")
        self.assertEqual(result["status"], "partial")
        self.assertIn("earnings 8-K", result["diagnostics"][0])
        self.assertTrue(result["diagnostics"][0].endswith(self.sec.reports[report]["primaryDocument"]))
        self.assertTrue(result["check_newer_release"])
        earlier = self.sec.result(["revenue"], end="", cutoff="2024-07-30T12:00:00Z")
        self.assertEqual(earlier["status"], "ok")
        self.assertFalse(earlier["check_newer_release"])

    def test_oversize_companyfacts_falls_back_to_official_concept_endpoint(self):
        queried = []
        def fetch(url):
            if "/companyfacts/" in url:
                raise ValueError("document_size_limit")
            if "/companyconcept/" in url:
                tag = url.rsplit("/", 1)[-1][:-5]
                queried.append(tag)
                if tag not in self.sec.facts:
                    raise ValueError("http_404")
                doc = dict(cik=CIK, tag=tag, taxonomy="us-gaap", units=self.sec.facts[tag]["units"])
                return json.dumps(doc).encode(), "application/json"
            return self.sec(url)
        result = fetch_filing_financials(TICKER, "2024-08-10T00:00:00Z", metrics=["revenue", "operating_cash_flow"],
                                         period_end="2024-06-30", fetch=fetch)
        self.assertEqual(result["status"], "ok", result["diagnostics"])
        self.assertIn("Revenues", queried)
        self.assertEqual(result["documents"][1]["data"]["periods"]["quarter"]["value"], 85)


if __name__ == "__main__":
    unittest.main()
