import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from early_winter.investment_agent import InvestmentResearchTools, load_public_result, run_investment_research


STAMP = "2025-05-08T12:00:00Z"
CUTOFF = "2025-05-09T12:00:00Z"
PERIOD = "2025-03-31"
REPORT = "https://www.sec.gov/Archives/edgar/data/123/filing.htm"


def filing(symbol, as_of, *, metrics, period_end):
    assert (symbol, as_of, period_end) == ("ABC", CUTOFF, PERIOD)
    metric, = metrics
    value = {"operating_income": 10, "operating_cash_flow": -2}[metric]
    summary = f"quarter ({PERIOD}): {value} USD"
    data = {"symbol": symbol, "metric": metric, "unit": "USD", "report_end": period_end,
            "summary": summary, "periods": {"quarter": {"value": value, "end": period_end, "basis": "filed",
            "sources": [{"url": REPORT, "accession": "test-0001", "accepted_at": STAMP, "value": value}]}}, "yoy": {}}
    return {"documents": [{"data": data, "content_scope": "official_filing_facts", "title": metric,
            "url": REPORT, "available_at": STAMP, "provider": "SEC EDGAR"}], "diagnostics": []}


def query(metric):
    return {"symbol": "ABC", "metrics": [metric], "period_end": PERIOD}


class FilingWorkflowTests(unittest.TestCase):
    def test_a1_can_reopen_a_cited_review_when_the_persona_asked_in_prose(self):
        replies = iter([
            {"signal": "neutral", "confidence": 50, "reasoning": "Income rose [E1]. Did it convert into cash?",
             "evidence_ids": ["E1"]},
            {"signal": "neutral", "confidence": 75, "reasoning": "Cash [E2] did not corroborate income [E1].",
             "evidence_ids": ["E1", "E2"]},
        ])
        packets = []
        def model(*, messages, **options):
            packets.append(messages[-1]["content"])
            return {"text": json.dumps(next(replies))}

        with tempfile.TemporaryDirectory() as root, patch("early_winter.investment_agent.fetch_filing_financials",
                                                         side_effect=filing):
            runtime = InvestmentResearchTools(yahoo=None, knowledge_db=None, records_dir=root, as_of=CUTOFF,
                                              model=model)
            runtime.execute("research_filing_financials", query("operating_income"))
            first = runtime.execute("consult_analyst", {"analyst_id": "buffett", "scope": "company", "subject": "ABC",
                                    "question": "Did income convert into cash?", "evidence_ids": ["E1"]})
            self.assertNotIn("follow_up", first)
            runtime.execute("research_filing_financials", query("operating_cash_flow"))
            with self.assertRaisesRegex(ValueError, "requires_additional_evidence"):
                runtime.execute("reassess_analyst", {"prior_review_id": first["review_id"], "evidence_ids": ["E1"]})
            second = runtime.execute("reassess_analyst", {"prior_review_id": first["review_id"], "evidence_ids": ["E2", "E1"]})
            self.assertEqual(second["reassessment_of"], first["review_id"])
            self.assertEqual(second["new_evidence_ids"], ["E2"])
            self.assertIn(first["reasoning"], packets[-1])

    def test_two_personas_can_consult_the_same_source_and_request_new_facts(self):
        first_question = "Did profits convert into cash?"
        follow_up = {"question": "Can cash generation corroborate earnings?",
                     "reconsider_if": "A negative cash inflow would weaken the conclusion.", "evidence_ids": ["E1"]}
        first_reply = {"signal": "neutral", "confidence": 50, "reasoning": "Profits rose [E1].",
                       "evidence_ids": ["E1"], "follow_up": follow_up}
        def consult(analyst):
            return {"analyst_id": analyst, "scope": "company", "subject": "ABC",
                    "question": first_question, "evidence_ids": ["E1"]}
        steps = iter([
            ("research_filing_financials", query("operating_income")),
            ("consult_analyst", consult("lynch")), ("consult_analyst", consult("buffett")),
            ("research_filing_financials", query("operating_cash_flow")),
            ("reassess_analyst", {"prior_review_id": "R1", "evidence_ids": ["E2"]}),
            ("record_research_turn", {"disposition": "supported", "finding": "Cash and operating profit diverged.",
                 "evidence_ids": ["E1", "E2"], "next_question": "", "boundary": "One quarter only.",
                 "reconsider_if": "Cash conversion recovers."}),
            ("prepare_conclusion", {"skill_ids": [], "memory_query": "earnings quality"}),
            ("submit_conclusion", {"summary": "Profits improved but cash did not corroborate the improvement.",
                 "scope": "ABC fiscal quarter", "horizon": "Quarter", "evidence_ids": ["E1", "E2"],
                 "recommendations": [], "no_opportunity_reason": "Financial assessment only.", "applied_skills": [],
                 "memory_application": {"memory_ids": [], "finding": ""}}),
        ])
        reviews = []
        dispatched = []
        def model(*, messages, tools, **kwargs):
            if not tools:
                reviews.append(messages[-1]["content"])
                self.assertIn("operating_income", reviews[-1])
                if len(reviews) == 3:
                    self.assertIn(follow_up["question"], reviews[-1])
                    self.assertIn("operating_cash_flow", reviews[-1])
                    reply = {"signal": "neutral", "confidence": 61,
                             "reasoning": "Income [E1] did not convert to cash [E2].", "evidence_ids": ["E1", "E2"]}
                else:
                    reply = first_reply
                return {"text": json.dumps(reply)}
            tool, args = next(steps)
            self.assertIn(tool, [definition["name"] for definition in tools])
            return {"calls": [{"name": tool, "arguments": args, "call_id": "test_call"}]}

        with tempfile.TemporaryDirectory() as root, patch("early_winter.investment_agent.fetch_filing_financials",
                                                          side_effect=filing) as fetch:
            result = run_investment_research(first_question, model=model, as_of=CUTOFF, records_dir=root,
                                             open_research_required=True,
                                             on_analyst_dispatch=lambda name, again: dispatched.append((name, again)))
            events = json.loads((Path(root) / "result.json").read_text(encoding="utf-8"))["events"]
            self.assertEqual(result["status"], "completed", events)
            self.assertEqual(fetch.call_count, 2)
            self.assertEqual(len(reviews), 3)
            self.assertEqual(dispatched, [("lynch", False), ("buffett", False), ("lynch", True)])
            before, other, after = result["company_reviews"]
            self.assertEqual(before["review_id"], "R1")
            self.assertEqual(before["follow_up"], follow_up)
            self.assertEqual(before["evidence_ids"], other["evidence_ids"])
            self.assertEqual(after["reassessment_of"], before["review_id"])
            self.assertEqual(after["new_evidence_ids"], ["E2"])
            cash = result["sources"][1]["filing_fact"]["periods"]["quarter"]
            self.assertEqual((cash["value"], cash["sources"][0]["url"]), (-2, REPORT))
            self.assertEqual(load_public_result(Path(root) / "result.json"), result)

    def test_lookup_is_cached_and_missing_structured_data_is_distinguished_from_excerpts(self):
        rows = ["Cash flows (in millions of USD) | March quarter 2025 | March quarter 2024 | OCF | 5 | 4"]
        excerpt = {"data": {"symbol": "ABC", "excerpts": ["Cash table excerpt."], "financial_table_rows": rows}, "url": REPORT,
                   "content_scope": "official_document_excerpt", "provider": "ABC", "title": "Earnings release",
                   "available_at": STAMP}
        with tempfile.TemporaryDirectory() as root:
            runtime = InvestmentResearchTools(yahoo=None, knowledge_db=None, records_dir=root, as_of=CUTOFF)
            with patch("early_winter.investment_agent.fetch_filing_financials", return_value={
                    "documents": [], "diagnostics": ["missing filing"]}) as sec, patch(
                    "early_winter.investment_primary_sources.fetch_company_disclosures", return_value={
                    "documents": [excerpt], "diagnostics": []}) as issuer:
                result = runtime.execute("research_filing_financials", query("operating_cash_flow"))
                self.assertEqual((result["status"], result["facts"], result["evidence_ids"]), ("partial", [], ["E1"]))
                self.assertEqual(runtime.evidence["E1"]["content_scope"], "official_document_excerpt")
                self.assertEqual(runtime.evidence["E1"]["tool"], "research_company_disclosures")
                self.assertEqual(result["issuer_tables"], [{"evidence_id": "E1", "rows": rows}])
                self.assertEqual(runtime.selected_fields["E1"]["fields"][0]["value"], rows)
                self.assertTrue(runtime.execute("research_filing_financials", query("operating_cash_flow"))["cached"])
                self.assertEqual((sec.call_count, issuer.call_count), (1, 1))

    def test_issuer_table_reports_publish_only_the_original_valid_document_digest(self):
        for provided_hash in ("e" * 64, None, "invalid"):
            with self.subTest(provided_hash=provided_hash), tempfile.TemporaryDirectory() as root:
                doc = {"data": {"symbol": "ABC", "excerpts": ["Filed cash was USD 5m."],
                                "financial_table_rows": ["Q1 2025, USD millions: operating cash 5"],
                                "document_sha256": provided_hash},
                       "url": REPORT, "content_scope": "official_document_excerpt", "provider": "ABC",
                       "title": "Earnings release", "available_at": STAMP}
                steps = iter([("research_filing_financials", query("operating_cash_flow")),
                              ("prepare_conclusion", {"skill_ids": [], "memory_query": "cash generation"}),
                              ("submit_conclusion", {"summary": "Cash generation was positive.", "scope": "ABC",
                                  "horizon": "Quarter", "evidence_ids": ["E1"], "recommendations": [],
                                  "no_opportunity_reason": "Report only.", "applied_skills": [],
                                  "memory_application": {"memory_ids": [], "finding": ""}})])
                def model(**kwargs):
                    tool, args = next(steps)
                    return {"calls": [{"name": tool, "arguments": args, "call_id": "id"}]}
                with patch("early_winter.investment_agent.fetch_filing_financials",
                           return_value={"documents": [], "diagnostics": ["missing filing"]}), patch(
                        "early_winter.investment_primary_sources.fetch_company_disclosures",
                        return_value={"documents": [doc], "diagnostics": []}):
                    result = run_investment_research("What did the company file?", as_of=CUTOFF,
                                                     records_dir=root, model=model)
                self.assertEqual(result["status"], "completed")
                source, = result["sources"]
                self.assertEqual(source["url"], REPORT)
                if provided_hash == "e" * 64:
                    self.assertEqual(source["document_sha256"], provided_hash)
                    self.assertNotEqual(source["sha256"], provided_hash)
                else:
                    self.assertNotIn("document_sha256", source)

    def test_newer_earnings_notice_triggers_disclosure_check_even_with_complete_periodic_facts(self):
        docs = filing("ABC", CUTOFF, metrics=["operating_income"], period_end=PERIOD)
        docs.update(check_newer_release=True, diagnostics=["Later 8-K earnings notice"], missing_metrics=[])
        with tempfile.TemporaryDirectory() as root:
            runtime = InvestmentResearchTools(yahoo=None, knowledge_db=None, records_dir=root, as_of=CUTOFF)
            with patch("early_winter.investment_agent.fetch_filing_financials", return_value=docs), patch.object(
                    runtime, "_company_disclosures", return_value={"evidence_ids": [], "diagnostics":[]}) as followup:
                result = runtime.execute("research_filing_financials", query("operating_income"))
                self.assertTrue(result["check_newer_release"])
                self.assertIn("latest earnings release", followup.call_args.args[0]["query"])
                self.assertEqual(result["evidence_ids"], ["E1"])
                self.assertEqual(result["facts"][0]["metric"], "operating_income")
                self.assertIn("Confirm the period", result["instruction"])


if __name__ == "__main__":
    unittest.main()
