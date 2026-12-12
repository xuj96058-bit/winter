from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from winter_agents import native_research as native


class FilingReportTests(unittest.TestCase):
    def setUp(self):
        engine = Path(native.__file__).resolve().parents[1] / "engine"
        self.enterContext(patch.object(sys, "path", [str(engine / "src"), str(engine), *sys.path]))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(native, "RUNS", self.root))
        self.url = "https://www.sec.gov/Archives/edgar/data/123/000000012326000007/test.htm"
        operand = {"url": self.url, "tag": "OperatingCashFlow", "value": 300,
                   "start": "2026-01-01", "end": "2026-06-30", "private": "PRIVATE_OPERAND"}
        self.fact = {"symbol": "XYZ", "metric": "operating_cash_flow", "unit": "USD",
                     "report_end": "2026-06-30", "summary": "PRIVATE_UNCHECKED_SUMMARY",
                     "periods": {"quarter": {"value": 200, "start": "2026-04-01", "end": "2026-06-30",
                                             "basis": "derived", "formula": "300 - 100",
                                             "sources": [operand, {**operand, "end": "2026-03-31", "value": 100}]},
                                 "internal": {"summary": "PRIVATE_PERIOD"}},
                     "yoy": {"quarter": {"value": 12.2, "unit": "%"}}}
        source = {"id": "E1", "title": "Income", "url": self.url}
        request = {"question": "How much was collected?", "reconsider_if": "Falling cash would weaken the thesis.",
                   "evidence_ids": ["E1"]}
        review = {"status": "reviewed", "analyst": "lynch", "subject": "XYZ", "evidence_ids": ["E1"],
                  "scope": "company", "reasoning": "Revenue rose [E1].", "signal": "neutral", "review_id": "R1",
                  "follow_up": request}
        self.raw = {"status": "completed", "answer": {"summary": "Obtained filed data.", "recommendations": []},
                    "as_of": "2026-09-12", "knowledge_receipts": [], "sources": [source, {
                        **source, "id": "E2", "title": "Cash flow", "tool": "research_filing_financials", "filing_fact": self.fact}],
                    "company_reviews": [review, {**review, "review_id": "R2", "reassessment_of": "R1",
                        "new_evidence_ids": ["E2"], "evidence_ids": ["E1", "E2"], "follow_up": None,
                        "reasoning": "Cash rose also [E2]."}]}

    def project(self, raw, language="en"):
        run = self.root / ("winter-" + "a" * 64)
        run.mkdir(exist_ok=True)
        body = json.dumps(raw).encode()
        (run / "result.json").write_bytes(body)
        artifact = native._reference(run, raw["as_of"], raw["status"], {"model": native.MODEL},
                                     sha256(body).hexdigest(), language)
        return native.project_native_artifact(artifact)

    def test_filing_and_persona_chain_with_operands_in_both_languages(self):
        for language, quarter, role in (("en", "Quarter", "Question for A1"), ("zh-Hant", "單季", "人物請 A1 補查")):
            result = self.project(self.raw, language)
            markdown = result["markdown"]
            self.assertIn(role, markdown)
            self.assertIn("How much was collected?", markdown)
            self.assertIn("Falling cash", markdown)
            self.assertIn("R1", markdown)
            self.assertIn("R2", markdown)
            self.assertIn("E2", markdown)
            self.assertIn(quarter + " 200 USD", markdown)
            details = result["evidence"][1]["filing_detail"]
            for value in ("300 - 100", "2026-04-01", self.url, "OperatingCashFlow", "+12.2%"):
                self.assertIn(value, details)
            self.assertNotIn("PRIVATE_", repr(result))

    def test_nonfiling_source_old_reviews_and_incomplete_results(self):
        self.raw["sources"][1]["tool"] = "query_yahoo"
        self.raw["company_reviews"] = [{"status": "reviewed", "reasoning": "Old opinion [E1].",
                                        "evidence_ids": ["E1"], "ticker": "XYZ"}]
        result = self.project(self.raw)
        self.assertIn("Old opinion", result["markdown"])
        self.assertNotIn("filing_detail", result["evidence"][1])
        self.assertNotIn("Question for A1", result["markdown"])
        self.raw["status"] = "incomplete"
        self.assertEqual(self.project(self.raw)["evidence"], [])

    def test_official_table_excerpts_keep_literal_headers_without_extra_raw_data(self):
        row = "Three months ended | Six months ended\n2026 | 2025\nOperating cash flow | 200 | 180"
        self.raw["sources"][0].update(content_scope="official_document_excerpt", financial_table_rows=[row], raw="PRIVATE")
        self.raw["sources"][1].update(financial_table_rows=["PRIVATE_UNOFFICIAL"])
        result = self.project(self.raw)
        self.assertEqual(result["evidence"][0]["financial_table_rows"], [row])
        self.assertNotIn("financial_table_rows", result["evidence"][1])
        self.assertNotIn("PRIVATE", repr(result))

    def test_revocation_removes_figures_formulas_and_requests(self):
        with patch("early_winter.investment_agent._receipts_valid", return_value=False):
            result = self.project(self.raw)
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["evidence"], [])
        for text in ("300 - 100", self.url, "How much was collected?", "OperatingCashFlow"):
            self.assertNotIn(text, repr(result))

    def test_mcp_filing_provider_and_directory_display_distinct_dates_and_links(self):
        from winter_agents import chat_ui

        filing = self.raw["sources"][1]
        filing.update(provider="PtData MCP · SEC EDGAR", content_scope="official_filing_financials",
                      available_at="2026-08-10T20:30:00Z")
        for operand in self.fact["periods"]["quarter"]["sources"]:
            operand["filed_on"] = "2026-08-07"
        directory = {"symbol": "XYZ", "filings": [{"form": "10-Q", "accession": "0000000123-26-000007",
            "filed_on": "2026-08-07", "cik": "123", "listing_url": "https://finance.yahoo.com/sec-filing/XYZ/0000000123-26-000007_123",
            "documents": {"10-Q": {"url": "https://cdn.yahoofinance.com/prod/sec-filings/0000000123/000000012326000007/test.htm",
                                   "sec_url": self.url}}}]}
        folder = self.root / ("winter-" + "a" * 64) / "evidence"
        folder.mkdir(parents=True)
        (folder / "E1.json").write_text(json.dumps({"id": "E1", "data": directory}))
        self.raw["sources"][0].update(tool="get_sec_filings", content_scope="provider_filing_directory",
            provider="Yahoo Finance via benethos MCP", sha256=native._digest(directory),
            url="https://finance.yahoo.com/quote/XYZ/sec-filings/", available_at="2026-09-11T01:02:03Z")
        result = self.project(self.raw)
        listing, numbers = result["evidence"]
        self.assertEqual(numbers["filing_provider"], "PtData MCP")
        self.assertEqual(numbers["filed_on"], "2026-08-07")
        self.assertEqual(listing["filing_links"][0]["url"], self.url)
        self.assertEqual(listing["document_scope"], "provider_filing_directory")
        self.assertNotIn("filed_on", listing)
        with patch.object(chat_ui, "st") as st, patch.object(chat_ui, "tr", side_effect=lambda zh, en: en):
            chat_ui._show_document([numbers], "x")
            chat_ui._show_document([listing], "y")
            captions = [c.args[0] for c in st.caption.call_args_list]
            self.assertIn("E2 · SEC filing data · PtData MCP · Filed 2026-08-07", captions)
            self.assertIn("E1 · Yahoo Finance MCP filing directory snapshot · 2026-09-11T01:02:03Z", captions)
        self.raw["sources"][0]["sha256"] = "0" * 64
        self.assertNotIn("filing_links", self.project(self.raw)["evidence"][0])

    def test_verified_pdf_rows_point_to_saved_page_and_publisher_anchor(self):
        from winter_agents import chat_ui
        from early_winter.document_library import index_pdf
        from io import BytesIO
        from pypdf import PdfReader, PdfWriter
        import os

        out = BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(width=300, height=300)
        writer.add_blank_page(width=330, height=300)
        writer.write(out)
        db = self.root / "local.sqlite"
        self.enterContext(patch.dict(os.environ, {"EARLY_WINTER_KNOWLEDGE_DB": str(db)}))
        pages = [{"page": n, "kind": "text", "text": f"Sample wording on page {n}"} for n in (1, 2)]
        doc_id = index_pdf(out.getvalue(), "sample.pdf", pages=pages)
        content = {"pdf_pages": [{"doc_id": doc_id, "page": 2, "excerpt": "Sample wording on page 2"}],
                   "document_sha256": doc_id}
        folder = self.root / ("winter-" + "a" * 64) / "evidence"
        folder.mkdir(parents=True)
        url = "https://issuer.example/report.pdf#view=Fit"
        self.raw["sources"] = []
        for eid, source_url, scope in (("E1", url, "official_document_excerpt"), ("E2", "", "user_document_excerpt")):
            (folder / (eid + ".json")).write_text(json.dumps({"id": eid, "data": content}), encoding="utf-8")
            self.raw["sources"].append({"id": eid, "url": source_url, "title": "sample.pdf", "content_scope": scope,
                "sha256": native._digest(content), "pdf_pages": [{"doc_id": doc_id, "page": 2}]})
        report = self.project(self.raw)
        with patch.object(chat_ui, "st") as st, patch.object(chat_ui, "tr", side_effect=lambda zh, en: en):
            for group in chat_ui._source_documents(report["evidence"]):
                chat_ui._show_document(group, "report")
            self.assertIn("https://issuer.example/report.pdf#page=2", [c.args[1] for c in st.link_button.call_args_list])
            self.assertEqual(st.download_button.call_count, 2)
            download = st.download_button.call_args.args[1]()
            reader = PdfReader(BytesIO(download))
            self.assertEqual((len(reader.pages), reader.pages[0].mediabox.width), (1, 330))
            self.assertEqual([c.args[0] for c in st.text.call_args_list], ["Sample wording on page 2"] * 2)
        self.raw["sources"][0]["sha256"] = "0" * 64
        self.assertNotIn("pdf_pages", self.project(self.raw)["evidence"][0])

    def test_one_official_link_retains_receipts_distinct_snapshots_and_rows(self):
        from winter_agents import chat_ui

        common = {"url": self.url, "title": "Q2 earnings", "available_at": "2026-09-01T12:05:00Z",
                  "content_scope": "official_document_excerpt", "financial_table_rows": ["same reported row"]}
        folder = self.root / ("winter-" + "a" * 64) / "evidence"
        folder.mkdir(parents=True)
        self.raw["sources"] = []
        for i, version in enumerate(("a", "b", "a"), start=1):
            eid = f"E{i}"
            data = {"document_sha256": version * 64, "excerpts": [f"PRIVATE EXCERPT {i}"]}
            source = dict(common, id=eid, sha256=native._digest(data))
            if i == 2:
                source["financial_table_rows"] = ["same reported row", "second row"]
            self.raw["sources"].append(source)
            (folder / (eid + ".json")).write_text(json.dumps({"id": eid, "data": data}), encoding="utf-8")
        self.raw["sources"].append(dict(common, id="E4", available_at="2026-09-02T12:05:00Z"))
        self.raw["sources"].append(dict(common, id="E5", content_scope="attributed_summary"))
        self.raw["sources"].append(dict(common, id="E6", content_scope="attributed_summary"))
        result = self.project(self.raw)
        self.assertEqual(result["evidence_ids"], ["E1", "E2", "E3", "E4", "E5", "E6"])
        groups = chat_ui._source_documents(result["evidence"])
        self.assertEqual([[r["id"] for r in group] for group in groups], [["E1", "E2", "E3"], ["E4"], ["E5"], ["E6"]])
        with patch.object(chat_ui, "st") as st, patch.object(chat_ui, "tr", side_effect=lambda zh, en: en):
            chat_ui._show_document(groups[0], "m1")
            st.link_button.assert_called_once()
            self.assertEqual([args.args[0] for args in st.text.call_args_list], ["same reported row", "second row"])
            captions = [args.args[0] for args in st.caption.call_args_list]
            self.assertIn("Document snapshot · SHA-256 aaaaaaaaaaaa · E1, E3", captions)
            self.assertIn("Document snapshot · SHA-256 bbbbbbbbbbbb · E2", captions)
        self.assertNotIn("PRIVATE EXCERPT", repr(result))
        self.raw["sources"][0]["sha256"] = "f" * 64
        self.assertNotIn("document_sha256", self.project(self.raw)["evidence"][0])


if __name__ == "__main__":
    unittest.main()
