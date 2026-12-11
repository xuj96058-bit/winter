from datetime import date, timedelta
from email.message import Message
from io import BytesIO
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
from early_winter import filing_mcp as mcp


def filing(end, accepted, form, seq):
    return dict(period_of_report=end, filing_date=accepted, form_type=form,
                accession_number=f"0000000123-{accepted[2:4]}-{seq:06d}", acceptance_datetime=accepted + "T20:00:00Z")


class HostedFixture:
    def __init__(self):
        self.requests = []
        self.entries = []
        for year in (2023, 2024, 2025):
            for n, suffix in enumerate(("03-31", "06-30", "09-30", "12-31"), start=1):
                end = f"{year}-{suffix}"
                public = (date.fromisoformat(end) + timedelta(days=25)).isoformat()
                self.entries.append(filing(end, public, "10-K" if n == 4 else "10-Q", n))
        self.change_metric = lambda info: info

    def call(self, name, args):
        self.requests.append((name, args.copy()))
        if name == "get_filing_metadata":
            return {"filings": self.entries}
        yr, quarter = args["fiscal_year"], int(args["fiscal_period"][1])
        if yr not in {2024, 2025} or quarter != 2:
            return {"metrics": {}}
        orig = next(r for r in self.entries if r["period_of_report"] == f"{yr}-06-30")
        prev = next(r for r in self.entries if r["period_of_report"] == f"{yr}-03-31")
        def operand(row, period, value):
            return {"fiscal_period": period, "accession": row["accession_number"],
                    "knowledge_from": row["acceptance_datetime"], "value": value}
        base = dict(fiscal_year=yr, fiscal_period="Q2", source_accession=orig["accession_number"],
                    knowledge_from=orig["acceptance_datetime"], unit="USD")
        items = {"revenue": {**base, "value": 2050 if yr == 2025 else 1640, "provenance": "xbrl"},
                 "operating_cash_flow": {**base, "value": 125, "provenance": "derived",
                    "derivation": {"method": "ytd_minus_prior_ytd", "inputs": [
                        operand(prev, "Q1", 175), operand(orig, "YTD6", 300)]}}}
        return {"metrics": {key: self.change_metric(value) for key, value in items.items() if key in args["metrics"]}}


class HostedFinancialTests(unittest.TestCase):
    def setUp(self):
        self.client = HostedFixture()
        self.enterContext(patch.object(mcp, "_issuer_ciks", return_value={"FIX": 678}))

    def run_facts(self, metrics=("revenue", "operating_cash_flow"), *, end="2025-06-30", as_of="2025-08-20T00:00:00Z"):
        return mcp.fetch_mcp_financials("FIX", as_of, metrics=metrics, period_end=end, client=self.client)

    def test_period_bounds_accession_party_and_calculations(self):
        result = self.run_facts()
        self.assertEqual(result["status"], "ok")
        revenue, cash = result["documents"]
        self.assertIn("/data/678/000000012325000002/", revenue["url"])
        self.assertEqual(revenue["data"]["yoy"]["quarter"], {"value": 25, "unit": "%"})
        self.assertNotIn("fiscal_ytd", revenue["data"]["periods"])
        self.assertEqual(cash["data"]["periods"]["quarter"]["start"], "2025-04-01")
        self.assertEqual(cash["data"]["periods"]["fiscal_ytd"]["start"], "2025-01-01")
        self.assertEqual(cash["data"]["periods"]["quarter"]["formula"], "300 - 175")
        self.assertEqual([r["filed_on"] for r in cash["data"]["periods"]["quarter"]["sources"]],
                         ["2025-07-25", "2025-04-25"])
        self.assertEqual(cash["available_at"], "2025-07-25T20:00:00+00:00")
        self.assertEqual([p["as_of_date"] for n, p in self.client.requests if n == "get_fundamentals"],
                         ["2025-07-25", "2024-07-25"])

    def test_invalid_fact_coordinate_timing_units_or_provenance_is_omitted(self):
        for wrong in ({"fiscal_period": "FY"}, {"fiscal_year": 2000}, {"unit": "CAD"},
                      {"provenance": "estimated"}, {"source_accession": "0000000123-25-000099"},
                      {"knowledge_from": "2026-09-01T00:00:00Z"}):
            with self.subTest(wrong=wrong):
                self.client.change_metric = lambda field: {**field, **wrong}
                self.assertFalse(self.run_facts()["documents"])
        self.client.change_metric = lambda field: {**field, "value": 126}
        self.assertFalse(self.run_facts(["operating_cash_flow"])["documents"])

    def test_historical_acceptance_and_later_8k(self):
        self.assertEqual(self.run_facts(as_of="2025-07-25T12:00:00Z")["documents"], [])
        self.client.entries.append(filing("2025-08-01", "2025-08-02", "8-K", 7))
        latest = self.run_facts(end=None)
        self.assertTrue(latest["documents"])
        self.assertTrue(any(d.startswith("mcp_newer_8k") for d in latest["diagnostics"]))
        stale = self.run_facts(end=None, as_of="2026-11-20T00:00:00Z")
        self.assertEqual(stale["diagnostics"], ["mcp_last_filing_stale"])

    def test_unmapped_issuer_never_uses_accession_prefix_as_company_cik(self):
        with patch.object(mcp, "_issuer_ciks", return_value={}):
            result = self.run_facts()
        self.assertEqual(result["diagnostics"], ["mcp_issuer_cik_not_verified"])
        self.assertFalse(self.client.requests)

    def test_protocol_matches_responses_and_refuses_wrong_issuer(self):
        payload = {"jsonrpc": "2.0", "id": 55, "result": {"answer": "wrong request"}}
        response = BytesIO(b"data: " + json.dumps(payload).encode() + b"\n\n")
        response.headers = Message()
        response.headers["Content-Type"] = "text/event-stream"
        client = mcp._Client()
        with patch.object(client.opener, "open", return_value=response):
            with self.assertRaisesRegex(ValueError, "response_mismatch"):
                client._post("tools/list", {})
        client.ready = True
        with patch.object(client, "_post", return_value={"structuredContent": {"ticker": "OTHER"}}):
            with self.assertRaisesRegex(ValueError, "query_mismatch"):
                client.call("get_filing_metadata", {"ticker": "FIX", "as_of_date": "2025-07-25"})
        with self.assertRaisesRegex(ValueError, "tool_unavailable"):
            client.call("unlisted_tool", {})


if __name__ == "__main__":
    unittest.main()
