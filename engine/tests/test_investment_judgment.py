"""Regression scenarios from the failed analyst experiment; no paid calls."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from early_winter.investment_agent import InvestmentResearchTools, run_investment_research, ConclusionFieldError
from early_winter.investment_submission import SubmissionValidationError
from early_winter.investment_agent_model import ResponsesInvestmentAgentModel
from test_investment_agent import conclusion, memories, STAMP


class Data:
    def call(self, tool, args):
        values = {
            "get_sector": {"key": "industrials", "name": "Industrials"},
            "get_news": {"symbol": "AAA", "articles": [{"title": "Demand increased"}]},
            "get_company_info": {"symbol": "AAA", "longBusinessSummary": "Makes equipment", "forwardPE": 18},
            "get_financials": {"symbol": "AAA", "currency": "USD", "freq": "quarterly", "rows": [
                {"item": "Diluted EPS", "2026-09-30": 1.23},
                {"item": "Operating Cash Flow", "2026-09-30": 302800000}]},
            "get_estimates": {"symbol": "AAA", "methodology": "normalized",
                "quarter": {"eps": 1.52, "period": "2026Q3"}},
        }
        return {"status": "ok", "data": values[tool], "captured_at": STAMP}


def query(runtime, tool):
    return runtime.execute("query_yahoo", {"tool": tool, "arguments_json": json.dumps(
        {"key": "industrials"} if tool == "get_sector" else {"symbol": "AAA"})})


def fact(evidence_id, pointer, **changes):
    return {"evidence_id": evidence_id, "pointer": pointer, "label": "", "period": "", "basis": "",
            "currency": "", "instruments": ["AAA"], **changes}


def note(text, **changes):
    return {"kind": "gap", "text": text, "evidence_ids": ["E1"], "fact_ids": [], "instruments": ["AAA"],
            "impact": "valuation", "status": "open", "decision": "verify", "supersedes": [], **changes}


class JudgmentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name)
        self.runtime = InvestmentResearchTools(yahoo=Data(), knowledge_db=None, records_dir=self.path, memory_search=memories)

    def tearDown(self):
        self.temp.cleanup()

    def prepared(self):
        query(self.runtime, "get_sector")
        query(self.runtime, "get_news")
        query(self.runtime, "get_company_info")
        self.runtime.execute("update_candidates", {"candidates": [{"direction": "Equipment preferred", "instrument": "AAA",
            "thesis": "Demand supports the base case", "counterargument": "Margins could decline",
            "missing": ["Exact event date"], "evidence_ids": ["E3"]}]})
        self.runtime.execute("prepare_conclusion", {"memory_query": "equipment", "skill_ids": []})
        args = conclusion()
        args["evidence_ids"] = ["E1", "E2", "E3"]
        args["recommendations"][0].update(instrument="AAA", key_evidence=["E3"],
            direction="Equipment preferred over the next 3–6 months",
            reason="Base case: demand supports earnings. Margin stability is an assumption; the missing date affects timing only.")
        args["applied_skills"] = []
        return args

    def test_background_methods_and_local_gap_do_not_veto_direction(self):
        args = self.prepared()
        self.assertNotIn("industry-map", self.runtime.skills)
        self.assertNotIn("market-news-analyst", self.runtime.skills)
        result = self.runtime.execute("submit_conclusion", args)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["answer"]["recommendations"][0]["direction"], args["recommendations"][0]["direction"])
        self.assertTrue(result["method_warnings"])

    def test_reference_failure_names_all_fields_without_private_prose(self):
        args = self.prepared()
        args["evidence_ids"].append("E404")
        args["recommendations"][0]["key_evidence"] = ["E405"]
        args["applied_skills"] = [{"skill_id": "compare", "evidence_ids": ["private-sentinel"], "finding": "private-sentinel"}]
        with self.assertRaises(SubmissionValidationError) as caught:
            self.runtime.execute("submit_conclusion", args)
        response = caught.exception.to_tool_result()
        self.assertEqual(len(response["issues"]), 3)
        self.assertEqual(response["known_ids"], ["E1", "E2", "E3"])
        self.runtime.checkpoint(1)
        self.assertNotIn("private-sentinel", json.dumps(response))
        self.assertNotIn("private-sentinel", (self.path / "progress.json").read_text())
        self.assertEqual(self.runtime.submission_attempts[-1]["reference_issues"][1]["field"], "recommendations[0].key_evidence")

    def test_missing_entry_quote_is_local_and_direction_can_be_retained(self):
        args = self.prepared()
        args["recommendations"][0]["action"] = "enter"
        with self.assertRaises(ConclusionFieldError) as caught:
            self.runtime.execute("submit_conclusion", args)
        self.assertEqual(caught.exception.code, "entry_requires_current_numeric_instrument_quote")
        self.assertEqual(caught.exception.field, "recommendations[0].action")
        args["recommendations"][0]["action"] = "wait"
        args["recommendations"][0]["entry_condition"] = "Confirm a current executable quote and reassess valuation before entry."
        self.assertEqual(self.runtime.execute("submit_conclusion", args)["status"], "completed")

    def test_exact_values_and_resolved_basis_survive_history_compaction(self):
        query(self.runtime, "get_financials")
        query(self.runtime, "get_estimates")
        self.runtime.execute("record_research_notes", {"facts": [fact("E1", "/rows/0/2026-09-30"),
            fact("E2", "/quarter/eps")], "notes": [note("Reported and normalized EPS need reconciliation")]})
        self.runtime.execute("record_research_notes", {"facts": [], "notes": [note("Different stated accounting bases; not a numerical conflict.",
            kind="resolution", status="resolved", evidence_ids=["E1", "E2"], fact_ids=["F1", "F2"], supersedes=["N1"])]})
        state = json.loads(self.runtime.messages("Equipment outlook", [], steps_left=4, tools_left=8)[1]["content"])
        self.assertEqual([f["value"] for f in state["research_state"]["facts"]], [1.23, 1.52])
        self.assertEqual(state["research_state"]["notes"][0]["status"], "resolved")
        self.assertEqual(state["research_state"]["notes"][0]["resolved_by"], ["N2"])
        self.assertEqual(state["research_state"]["facts"][1]["source_labels"]["basis"]["value"], "normalized")

    def test_batch_facts_have_no_implicit_twenty_four_item_quota(self):
        query(self.runtime, "get_company_info")
        result = self.runtime.execute("record_research_notes", {"facts": [fact("E1", "/forwardPE", label=f"Annotation {i}") for i in range(30)], "notes": []})
        self.assertEqual(len(result["facts"]), 30)

    def test_focused_reads_and_calculations_are_reusable_without_fake_progress(self):
        query(self.runtime, "get_financials")
        args = {"evidence_id": "E1", "pointers": ["/rows/0/2026-09-30"]}
        before = self.runtime.progress_fingerprint()
        self.runtime.execute("read_evidence_fields", args)
        after = self.runtime.progress_fingerprint()
        self.assertNotEqual(before, after)
        self.runtime.execute("read_evidence_fields", args)
        self.assertEqual(after, self.runtime.progress_fingerprint())
        state = json.loads(self.runtime.messages("EPS basis", [], steps_left=3, tools_left=5)[1]["content"])
        self.assertEqual(state["evidence_catalog"][0]["selected_fields"][0]["value"], 1.23)
        query(self.runtime, "get_estimates")
        calc = {"left_id": "E1", "left_path": "/rows/0/2026-09-30", "right_id": "E2", "right_path": "/quarter/eps",
                "operation": "difference", "basis": "Same quarter, distinct accounting bases; difference is not a surprise measure."}
        before = self.runtime.progress_fingerprint()
        self.runtime.execute("calculate_comparison", calc)
        after = self.runtime.progress_fingerprint()
        self.assertNotEqual(before, after)
        self.runtime.execute("calculate_comparison", calc)
        self.assertEqual(after, self.runtime.progress_fingerprint())

    def test_note_content_is_transient_and_invalid_schema_does_not_echo_it(self):
        query(self.runtime, "get_company_info")
        self.runtime.execute("record_research_notes", {"facts": [], "notes": [note("private-analysis-sentinel")]})
        self.runtime.checkpoint(1)
        self.assertNotIn("private-analysis-sentinel", (self.path / "progress.json").read_text())
        bad = {"facts": [], "notes": [note("private-analysis-sentinel", kind="private-invalid-kind")]}
        with self.assertRaisesRegex(ValueError, "^research_tool_invalid_arguments$"):
            self.runtime.execute("record_research_notes", bad)

    def test_provider_request_accepts_new_tools_and_context_without_network(self):
        query(self.runtime, "get_company_info")
        provider = ResponsesInvestmentAgentModel("offline-only-credential", None, self.path / "requests")
        messages = self.runtime.messages("Equipment outlook", [], steps_left=4, tools_left=8)
        payload = provider.prepare_request(messages=messages, tools=self.runtime.definitions())
        self.assertTrue({"record_research_notes", "read_evidence_fields"}.issubset({t["name"] for t in payload["tools"]}))

    def test_failed_citation_is_repaired_without_restarting_research(self):
        sequence = [("query_yahoo", {"tool": "get_company_info", "arguments_json": '{"symbol":"AAA"}'}),
            ("prepare_conclusion", {"memory_query": "Equipment demand", "skill_ids": []})]
        seen = []
        good = conclusion()
        good.update(evidence_ids=["E1"], applied_skills=[])
        good["recommendations"][0].update(instrument="AAA", key_evidence=["E1"])
        bad = deepcopy(good)
        bad["recommendations"][0]["key_evidence"] = ["E999"]
        sequence += [("submit_conclusion", bad), ("submit_conclusion", good)]
        def model(**kwargs):
            index = len(seen)
            seen.append(json.loads(kwargs["messages"][1]["content"]))
            if index == 3:
                self.assertEqual(seen[-1]["submission_feedback"]["field"], "recommendations[0].key_evidence")
                self.assertEqual(seen[-1]["submission_feedback"]["unknown_ids"], ["E999"])
            name, args = sequence[index]
            return {"calls": [{"name": name, "arguments": args, "call_id": "repair_" + str(index)}]}
        result = run_investment_research("Find a supported direction", model=model, yahoo=Data(),
            records_dir=self.path, memory_search=memories, max_steps=10)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(len(seen), 4)
        saved = json.loads((self.path / "progress.json").read_text())
        self.assertEqual(len(saved["submission_attempts"]), 2)
        self.assertEqual(saved["submission_attempts"][0]["reference_issues"][0]["unknown_ids"], ["E999"])

    def test_known_counterexample_survives_unavailable_or_empty_final_search(self):
        counter = {"id": "Kcounter", "role": "counterexamples", "revision": 7,
            "text": "Equipment demand can grow while supplier margins collapse; examine both before forming a view.",
            "offset": 0, "retrieval_match": {"semantic_score": 0.8}}
        for empty_status in ("unavailable", "ok"):
            for previously_prepared in (False, True):
                with self.subTest(status=empty_status, previously_prepared=previously_prepared):
                    runtime = InvestmentResearchTools(yahoo=Data(), knowledge_db=None,
                        records_dir=self.path / (empty_status + str(previously_prepared)),
                        memory_search=lambda *a, **k: {"status": "ok", "memories": [deepcopy(counter)], "receipts": []})
                    query(runtime, "get_company_info")
                    if previously_prepared:
                        runtime.execute("prepare_conclusion", {"memory_query": "equipment demand margins", "skill_ids": []})
                        self.assertIn("Kcounter", runtime.required_memory_ids)
                    runtime.memory_search = lambda *a, **k: {"status": empty_status, "memories": [], "receipts": []}
                    runtime.execute("prepare_conclusion", {"memory_query": "equipment demand margins", "skill_ids": []})
                    self.assertIn("Kcounter", runtime.required_memory_ids)
                    retained = {row["id"]: row for row in runtime.memory["memories"]}
                    self.assertEqual(retained["Kcounter"]["text"], counter["text"])
                    self.assertEqual(retained["Kcounter"]["revision"], 7)
                    state = json.loads(runtime.messages("Equipment outlook", [], steps_left=3, tools_left=5)[1]["content"])
                    self.assertIn("Kcounter", state["required_counterexamples"])
                    self.assertIn(counter["text"], [row["text"] for row in state["memory"]["memories"]])

    def test_deferred_known_counterexample_still_blocks_after_empty_final_search(self):
        for empty_status in ("unavailable", "ok"):
            with self.subTest(status=empty_status):
                runtime = InvestmentResearchTools(yahoo=Data(), knowledge_db=None,
                    records_dir=self.path / empty_status,
                    memory_search=lambda *a, **k: {"status": "ok", "memories": [{
                        "id": "Kcounter", "role": "counterexamples", "revision": 1,
                        "text": "Equipment demand growth can coexist with deteriorating margins."}], "receipts": []})
                query(runtime, "get_company_info")
                runtime.execute("prepare_conclusion", {"memory_query": "equipment demand margins", "skill_ids": []})
                runtime.memory_search = lambda *a, **k: {"status": empty_status, "memories": [], "receipts": []}
                runtime.execute("prepare_conclusion", {"memory_query": "equipment demand margins", "skill_ids": []})
                args = conclusion()
                args.update(evidence_ids=["E1"], applied_skills=[])
                args["recommendations"][0].update(instrument="AAA", key_evidence=["E1"])
                args["memory_application"] = {"memory_ids": [], "finding": "Do not claim a historical memory that was not delivered."}
                # Mirror a capacity fit that omits the known counterexample.
                runtime.delivered_memory_ids, runtime.delivered_memory_spans = set(), {}
                with self.assertRaisesRegex(ValueError, "^conclusion_requires_selected_caveats$"):
                    runtime.execute("submit_conclusion", args)
                runtime.messages("Equipment outlook", [], steps_left=2, tools_left=3)
                self.assertEqual(runtime.execute("submit_conclusion", args)["status"], "completed")

    def test_explicit_detail_survives_empty_search_and_partial_delivery_cannot_bypass(self):
        original = "Opening context. " * 20 + "IMPORTANT CONDITION: confirm cash conversion before using an earnings multiple. " * 5
        start, size = 240, 220
        for empty_status in ("unavailable", "ok"):
            for previously_prepared in (False, True):
                with self.subTest(status=empty_status, previously_prepared=previously_prepared):
                    runtime = InvestmentResearchTools(yahoo=Data(), knowledge_db=None,
                        records_dir=self.path / (empty_status + str(previously_prepared)),
                        memory_search=lambda *a, **k: {"status": "ok", "memories": [{
                            "id": "Kdetail", "role": "methods", "revision": 4, "text": original,
                            "offset": 0, "total_chars": len(original)}], "receipts": []})
                    query(runtime, "get_company_info")
                    runtime.execute("read_memory", {"memory_id": "Kdetail", "offset": start, "max_chars": size})
                    if previously_prepared:
                        runtime.execute("prepare_conclusion", {"memory_query": "equipment cash conversion", "skill_ids": []})
                    runtime.memory_search = lambda *a, **k: {"status": empty_status, "memories": [], "receipts": []}
                    runtime.execute("prepare_conclusion", {"memory_query": "equipment cash conversion", "skill_ids": []})
                    self.assertEqual(runtime.required_memory_spans["Kdetail"], (start, start + size))
                    retained = {row["id"]: row for row in runtime.memory["memories"]}["Kdetail"]
                    self.assertEqual(retained["text"], original[start:start + size])
                    self.assertEqual(retained["offset"], start)
                    self.assertEqual(retained["total_chars"], len(original))
                    self.assertEqual(retained["revision"], 4)
                    args = conclusion()
                    args.update(evidence_ids=["E1"], applied_skills=[])
                    args["recommendations"][0].update(instrument="AAA", key_evidence=["E1"])
                    args["memory_application"] = {"memory_ids": ["Kdetail"], "finding": "Cash conversion qualifies the valuation comparison."}
                    runtime.delivered_memory_ids = {"Kdetail"}
                    runtime.delivered_memory_spans = {"Kdetail": (start + 1, start + size)}
                    with self.assertRaisesRegex(ValueError, "^conclusion_requires_selected_caveats$"):
                        runtime.execute("submit_conclusion", args)
                    runtime.messages("Equipment outlook", [], steps_left=2, tools_left=3)
                    self.assertEqual(runtime.execute("submit_conclusion", args)["status"], "completed")

    def test_never_found_optional_memory_does_not_block_supported_direction(self):
        for empty_status in ("unavailable", "ok"):
            with self.subTest(status=empty_status):
                runtime = InvestmentResearchTools(yahoo=Data(), knowledge_db=None,
                    records_dir=self.path / empty_status,
                    memory_search=lambda *a, **k: {"status": empty_status, "memories": [], "receipts": []})
                query(runtime, "get_company_info")
                runtime.execute("prepare_conclusion", {"memory_query": "equipment demand", "skill_ids": []})
                self.assertFalse(runtime.required_memory_ids)
                self.assertFalse(runtime.required_memory_spans)
                args = conclusion()
                args.update(evidence_ids=["E1"], applied_skills=[])
                args["recommendations"][0].update(instrument="AAA", key_evidence=["E1"])
                args["memory_application"] = {"memory_ids": [], "finding": "This view uses current evidence; no historical memory was available."}
                self.assertEqual(runtime.execute("submit_conclusion", args)["status"], "completed")


if __name__ == "__main__":
    unittest.main()
