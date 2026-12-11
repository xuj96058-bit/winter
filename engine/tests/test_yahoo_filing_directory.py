import tempfile
import unittest
from unittest.mock import Mock, patch

from early_winter.investment_agent import InvestmentResearchTools
from early_winter.yahoo_mcp import filing_directory, periodic_filing_leads, validate_request


TICKER = "HD"
CIK = "354950"
ACCN = "0001628280-26-038247"
URL = "https://finance.yahoo.com/sec-filing/HD/" + ACCN + "_" + CIK
MIRROR = "https://cdn.yahoofinance.com/prod/sec-filings/0000354950/000162828026038247/hd-20260503.htm"
CUTOFF = "2026-05-28T12:00:00Z"


def raw(**changes):
    return {"date": "2026-05-27", "type": "10-Q", "url": URL, "exhibits": {"10-Q": MIRROR}, **changes}


class FilingDirectoryTests(unittest.TestCase):
    def test_allowlisted_tool_and_accession_checked_for_both_links(self):
        self.assertEqual(validate_request("get_sec_filings", {"symbol":"hd", "limit":100}), {"symbol":"HD", "limit":100})
        with self.assertRaises(ValueError):
            validate_request("get_sec_filings", {"symbol": "HD", "limit": 101})
        rows = filing_directory({"symbol": TICKER, "filings": [
            raw(), raw(date="2026-05-29"), raw(url=URL.replace("/HD/", "/AAA/")),
            raw(date="bad"), raw(url=URL.replace("finance.yahoo.com", "finance.yahoo.com.other.test")),
            raw(exhibits={"10-Q": MIRROR.replace("000162828026038247", "000162828026038246")})]}, TICKER, CUTOFF)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["documents"]["10-Q"]["sec_url"],
            "https://www.sec.gov/Archives/edgar/data/354950/000162828026038247/hd-20260503.htm")
        self.assertFalse(rows[1]["documents"])
        self.assertEqual(periodic_filing_leads(rows, "2026-05-03", "2026-05-27T19:00:00Z"), [])
        extra = raw(date="2026-06-01", exhibits={"10-Q": MIRROR.replace("hd-20260503", "hd-20260531")})
        rows.extend(filing_directory({"symbol": TICKER, "filings": [extra]}, TICKER, "2026-06-02T12:00:00Z"))
        selected = periodic_filing_leads(rows, "2026-05-03")
        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0]["primary_document_url"], MIRROR)
        self.assertTrue(selected[0]["filename_matches_period_end"])

    def test_directory_is_a_current_provider_receipt_and_fallback_leads_do_not_create_facts(self):
        directory = filing_directory({"symbol": TICKER, "filings": [raw()]}, TICKER, CUTOFF)
        yahoo = Mock()
        yahoo.call.return_value = {"status":"ok", "data":{"symbol":TICKER, "filings":directory},
            "provider":"Yahoo MCP", "captured_at":"2026-05-28T11:00:00Z", "source_url":URL}
        with tempfile.TemporaryDirectory() as root:
            runtime = InvestmentResearchTools(yahoo=yahoo, knowledge_db=None, records_dir=root, as_of=CUTOFF)
            result = runtime.execute("query_yahoo", {"tool":"get_sec_filings",
                                      "arguments_json":'{"symbol":"HD","limit":100}'})
            self.assertEqual(runtime.evidence[result["id"]]["content_scope"], "provider_filing_directory")
            before = set(runtime.evidence)
            with patch("early_winter.investment_agent.fetch_filing_financials",
                       return_value={"documents":[], "diagnostics":["unavailable"]}), patch.object(
                    runtime, "_company_disclosures", return_value={"evidence_ids":[], "diagnostics":[]}):
                data = runtime.execute("research_filing_financials",
                                       {"symbol":"HD", "metrics":["revenue"], "period_end":"2026-05-03"})
            self.assertFalse(data["evidence_ids"])
            self.assertFalse(data["facts"])
            self.assertEqual(set(runtime.evidence), before)
            self.assertEqual(data["filing_leads"][0]["accession"], ACCN)
