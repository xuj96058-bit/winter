"""Offline end-to-end coverage of page evidence in departmental investment research."""
from datetime import datetime, timezone
from io import BytesIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from early_winter.document_library import delete_document, index_pdf, read_page_pdf
from early_winter.investment_agent import InvestmentResearchTools, load_public_result, run_investment_research
from early_winter.investment_primary_sources import _document


def example_pdf():
    writer = PdfWriter()
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    for text in ("Illustrative quarterly report. Corporate directory.",
                 "Operating income rose to 42 million USD for the quarter ended March 31."):
        page = writer.add_blank_page(width=600, height=300)
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 10 Tf 12 200 Td ({text}) Tj ET".encode("ascii"))
        page[NameObject("/Contents")] = stream
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


class DepartmentPdfResearch(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db = self.root / "test.sqlite"
        self.enterContext(patch.dict(os.environ, {"EARLY_WINTER_KNOWLEDGE_DB": str(self.db)}))
        self.body = example_pdf()

    def test_official_disclosure_registers_real_matching_page_and_respects_cutoff(self):
        stamp = datetime(2024, 4, 24, 13, tzinfo=timezone.utc)
        url = "https://example.org/reports/XYZ-Q1.pdf"
        disclosure = _document(self.body, "application/pdf", url, "Quarterly results", stamp,
                               "XYZ", "Example Issuer", "issuer earnings release", "Operating income")
        page, = disclosure["data"]["pdf_pages"]
        self.assertEqual(page["page"], 2)
        self.assertIn("42 million USD", page["excerpt"])
        single = PdfReader(BytesIO(read_page_pdf(page["doc_id"], 2)))
        self.assertEqual(len(single.pages), 1)
        self.assertIn("42 million USD", single.pages[0].extract_text())
        runtime = InvestmentResearchTools(yahoo=None, knowledge_db=self.db, records_dir=self.root,
                                          as_of="2024-04-24T12:59:59Z")
        query = {"query": "operating income", "doc_id": ""}
        self.assertEqual(runtime.execute("search_department_documents", query)["evidence_ids"], [])
        runtime.as_of = stamp.isoformat()
        filing = runtime._register_documents("research_company_disclosures", {"documents": [disclosure]})
        self.assertEqual(filing["evidence_ids"], ["E1"])
        local = runtime.execute("search_department_documents", query)
        self.assertEqual(local["evidence_ids"], ["E2"])
        self.assertEqual(runtime.execute("search_department_documents", query)["evidence_ids"], ["E2"])
        self.assertEqual(runtime.evidence["E2"]["content_scope"], "official_document_excerpt")
        self.assertEqual(runtime.evidence["E2"]["arguments"]["symbol"], "XYZ")
        self.assertEqual(runtime.evidence["E2"]["url"], url)

    def test_uploaded_page_reaches_company_analyst_and_saved_report_obeys_unsharing(self):
        doc_id = index_pdf(self.body, "XYZ Q1.pdf")
        sequence = iter([
            ("search_department_documents", {"query": "operating income", "doc_id": ""}),
            ("consult_analyst", {"analyst_id": "lynch", "scope": "company", "subject": "XYZ",
                "question": "What does the shared file report?", "evidence_ids": ["E1"]}),
            ("prepare_conclusion", {"skill_ids": [], "memory_query": "operating income"}),
            ("submit_conclusion", {"summary": "The shared report states 42 million USD.",
                "scope": "One quarterly disclosure", "horizon": "Quarter", "evidence_ids": ["E1"],
                "recommendations": [], "no_opportunity_reason": "Document reading only.",
                "applied_skills": [], "memory_application": {"memory_ids": [], "finding": ""}}),
        ])
        reviews = []
        def model(*, messages, tools, **kwargs):
            if not tools:
                reviews.append(messages[-1]["content"])
                return {"text": json.dumps({"signal": "neutral", "confidence": 60,
                    "reasoning": "Reported operating income was 42 million USD [E1].", "evidence_ids": ["E1"]})}
            name, args = next(sequence)
            self.assertIn(name, [tool["name"] for tool in tools])
            return {"calls": [{"name": name, "arguments": args, "call_id": name}]}

        folder = self.root / "research"
        def no_memories(*args, **kwargs):
            return {"status": "not_found", "memories": [], "receipts": []}
        result = run_investment_research("Read operating income in the shared PDF.", model=model,
            knowledge_db=self.db, records_dir=folder, memory_search=no_memories)
        self.assertEqual(result["status"], "completed", (folder / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(len(reviews), 1)
        for expected in ("PDF p. 2", "42 million USD", "user_document_excerpt"):
            self.assertIn(expected, reviews[0])
        self.assertEqual(result["sources"][0]["pdf_pages"], [{"doc_id": doc_id, "page": 2}])
        self.assertEqual(result["company_reviews"][0]["status"], "reviewed")
        self.assertIsNotNone(load_public_result(folder / "result.json", knowledge_db=self.db))
        delete_document(doc_id, store_path=self.db)
        self.assertIsNone(load_public_result(folder / "result.json", knowledge_db=self.db))

    def test_figure_evidence_separates_ocr_labels_from_parser_warning(self):
        labels = "Operating income, USD millions. 12 18 24."
        warning = "Verify the legend and scale. OCR text order does not establish value-to-series mapping."
        doc_id = index_pdf(self.body, "XYZ-chart.pdf", pages=[
            {"page": 1, "kind": "text", "text": "Quarterly report", "parser": "pdfplumber"},
            {"page": 2, "kind": "image", "text": labels, "parser": "pdfplumber+raganything/rapidocr",
             "warnings": [warning]}])
        runtime = InvestmentResearchTools(yahoo=None, knowledge_db=self.db, records_dir=self.root, model=object())
        result = runtime.execute("search_department_documents", {"query": "operating income", "doc_id": doc_id})
        page, = result["pages"]
        self.assertEqual((page["kind"], page["parser"], page["warnings"]),
                         ("image", "pdfplumber+raganything/rapidocr", [warning]))
        with patch("early_winter.investment_agent.review_with_analyst", return_value={"status": "abstained"}) as reviewer:
            runtime.execute("consult_analyst", {"analyst_id": "lynch", "scope": "company", "subject": "XYZ",
                "question": "What does this chart show?", "evidence_ids": result["evidence_ids"]})
        packet = reviewer.call_args.args[1]
        evidence, = json.loads(packet["sources"][0]["content"])["pdf_pages"]
        self.assertEqual(evidence, {"locator": "PDF p. 2", "kind": "image", "parser": "pdfplumber+raganything/rapidocr",
                                    "source_excerpt": labels, "extraction_warnings": [warning]})


if __name__ == "__main__":
    unittest.main()
