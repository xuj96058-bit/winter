"""Source values, accounting bases, and resolved doubts survive the loop."""
from copy import deepcopy
import json
import unittest

from early_winter.investment_research_notes import (
    ResearchNoteError, ResearchNotes, research_notes_definition,
)


def source(identifier, tool, data):
    return {"id": identifier, "tool": tool, "data": data,
            "available_at": "2026-11-16T13:37:46+00:00",
            "content_scope": "current_provider_snapshot"}


def evidence():
    return {
        "E7": source("E7", "get_estimates", {"symbol": "NVT", "earnings_estimate": [
            {"period": "0q", "avg": 1.33921, "currency": "USD", "methodology": "normalized"},
            {"period": "+1y", "avg": 7.03176, "currency": "USD", "methodology": "normalized"}]}),
        "E11": source("E11", "get_financials", {"symbol": "NVT", "freq": "quarterly",
            "statement": "income", "rows": [{"item": "Diluted EPS", "2026-09-30": 1.23}]}),
        "E14": source("E14", "get_calendar", {"symbol": "NVT", "calendar": {
            "Earnings Date": ["2026-10-30"], "Earnings Average": 1.33921}}),
        "E15": source("E15", "get_earnings", {"symbol": "NVT", "earnings_dates": [
            {"earnings_date": "2027-02-05T08:00:00-05:00", "EPS Estimate": 1.34, "Reported EPS": None}],
            "earnings_history": [{"quarter": "2026-09-30T00:00:00", "epsActual": 1.52,
                                  "methodology": "normalized"}]}),
    }


def byte_size(value):
    return len(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"))


class ResearchNotesTests(unittest.TestCase):
    def setUp(self):
        self.sources = evidence()
        self.notes = ResearchNotes(self.sources)

    def test_reported_and_normalized_eps_remain_distinct_source_records(self):
        reported = self.notes.record_fact("E11", "/rows/0/2026-09-30", basis="reported EPS", currency="USD")
        normalized = self.notes.record_fact("E15", "/earnings_history/0/epsActual")
        self.assertNotEqual(reported["id"], normalized["id"])
        self.assertEqual((reported["value"], normalized["value"]), (1.23, 1.52))
        self.assertEqual(reported["source_labels"]["period"], {
            "value": "2026-09-30", "pointer": "/rows/0/2026-09-30", "location": "key"})
        self.assertEqual(reported["source_labels"]["metric"]["value"], "Diluted EPS")
        self.assertNotIn("basis", reported["source_labels"])
        self.assertEqual(reported["agent_annotations"]["basis"], "reported EPS")
        self.assertEqual(normalized["source_labels"]["basis"], {
            "value": "normalized", "pointer": "/earnings_history/0/methodology", "location": "value"})
        self.assertEqual(normalized["source_tool"], "get_earnings")
        self.assertEqual(normalized["available_at"], self.sources["E15"]["available_at"])

    def test_agent_annotations_cannot_replace_source_period_or_basis(self):
        fact = self.notes.record_fact("E7", "/earnings_estimate/1/avg",
            period="2027 fiscal year (assumed)", basis="GAAP (assumed)", currency="HKD")
        self.assertEqual(fact["value"], 7.03176)
        self.assertEqual(fact["source_labels"]["period"]["value"], "+1y")
        self.assertEqual(fact["source_labels"]["basis"]["value"], "normalized")
        self.assertEqual(fact["source_labels"]["currency"]["value"], "USD")
        self.assertEqual(fact["agent_annotations"]["currency"], "HKD")
        with self.assertRaisesRegex(ResearchNoteError, "research_note_invalid_arguments"):
            self.notes.record(facts=[{"evidence_id": "E7", "pointer": "/earnings_estimate/1/avg", "value": 99}], notes=[])

    def test_new_earnings_date_resolves_old_calendar_gap_with_lineage(self):
        old_date = self.notes.record_fact("E14", "/calendar/Earnings Date/0")
        gap = self.notes.record_note("gap", "Calendar pairs a past date with the current estimate.",
            fact_ids=[old_date["id"]], instruments=["NVT"], impact="timing")
        upcoming = self.notes.record_fact("E15", "/earnings_dates/0/earnings_date")
        resolution = self.notes.record_note("resolution",
            "The earnings endpoint places the 1.34 estimate at the next earnings date; the calendar date is stale.",
            fact_ids=[upcoming["id"]], evidence_ids=["E7"], instruments=["NVT"],
            impact="timing", status="resolved", decision="verify", supersedes=[gap["id"]])
        rows = {row["id"]: row for row in self.notes.context()["notes"]}
        self.assertEqual(rows[gap["id"]]["status"], "resolved")
        self.assertEqual(rows[gap["id"]]["resolved_by"], [resolution["id"]])
        self.assertEqual(rows[resolution["id"]]["supersedes"], [gap["id"]])
        self.assertEqual(rows[resolution["id"]]["origin"], "agent_annotation")
        self.assertEqual(rows[resolution["id"]]["evidence_ids"], ["E7", "E15"])
        self.assertEqual(self.notes.checkpoint()["open_note_count"], 0)
        # Retrying the original note must not reopen an already handled doubt.
        retried = self.notes.record_note("gap", "Calendar pairs a past date with the current estimate.",
            fact_ids=[old_date["id"]], instruments=["NVT"], impact="timing")
        self.assertEqual(retried["id"], gap["id"])
        self.assertEqual(retried["status"], "resolved")

    def test_scope_decision_can_handle_a_gap_without_pretending_to_verify_it(self):
        gap = self.notes.record_note("gap", "VRT cash flow was not checked.", instruments=["VRT"], impact="valuation")
        handled = self.notes.record_note("resolution", "Limit the comparison to forward valuation; do not rank cash conversion.",
            instruments=["VRT", "NVT"], impact="valuation", status="resolved", decision="narrow_scope",
            supersedes=[gap["id"]])
        self.assertEqual(handled["origin"], "agent_annotation")
        self.assertEqual(handled["evidence_ids"], [])
        self.assertEqual(self.notes.context()["facts"], [])
        with self.assertRaisesRegex(ResearchNoteError, "research_note_verification_requires_source"):
            self.notes.record_note("resolution", "Assume it is verified.", status="resolved", decision="verify")

    def test_null_does_not_become_zero_and_pointers_are_exact(self):
        self.assertIsNone(self.notes.record_fact("E15", "/earnings_dates/0/Reported EPS")["value"])
        self.sources["E16"] = source("E16", "get_financials", {"a/b": {"~x.y": 0}})
        self.assertEqual(self.notes.record_fact("E16", "/a~1b/~0x.y")["value"], 0)
        for pointer in ("earnings_estimate.0.avg", "/earnings_estimate/01/avg",
                        "/earnings_estimate/-1/avg", "/earnings_estimate/9/avg", "/missing-secret-value"):
            with self.subTest(pointer=pointer), self.assertRaises(ResearchNoteError) as caught:
                self.notes.record_fact("E7", pointer)
            self.assertEqual(str(caught.exception), "research_fact_invalid_pointer")

    def test_invalid_sources_and_paths_are_atomic_and_do_not_leak_text(self):
        self.notes.record_note("assumption", "PRIVATE_SUMMARY_SENTINEL", decision="conditional")
        before = self.notes.context(), self.notes.checkpoint()
        cases = [
            ({"evidence_id": "E999_SECRET", "pointer": "/anything"}, "research_note_unknown_evidence"),
            ({"evidence_id": "E7", "pointer": "/SECRET_BAD_PATH"}, "research_fact_invalid_pointer"),
            ({"evidence_id": "E7", "pointer": "/earnings_estimate"}, "research_fact_requires_scalar"),
        ]
        for invalid, code in cases:
            with self.subTest(invalid=invalid), self.assertRaises(ResearchNoteError) as caught:
                self.notes.record(facts=[{"evidence_id": "E7", "pointer": "/earnings_estimate/0/avg"}, invalid], notes=[])
            self.assertEqual(str(caught.exception), code)
            self.assertEqual((self.notes.context(), self.notes.checkpoint()), before)
        with self.assertRaisesRegex(ResearchNoteError, "research_note_unknown_predecessor"):
            self.notes.record(facts=[{"evidence_id": "E7", "pointer": "/earnings_estimate/0/avg"}],
                notes=[{"kind": "resolution", "text": "bad reference", "status": "resolved",
                        "evidence_ids": ["E7"], "supersedes": ["N999"]}])
        self.assertEqual((self.notes.context(), self.notes.checkpoint()), before)

    def test_repeated_batch_is_idempotent_and_new_evidence_changes_fingerprint(self):
        batch = {"facts": [{"evidence_id": "E7", "pointer": "/earnings_estimate/1/avg"}],
                 "notes": [{"kind": "inference", "text": "Compare normalized estimates on the same relative period.",
                            "evidence_ids": ["E7"], "impact": "valuation"}]}
        first = self.notes.record(**batch)
        stamp = self.notes.fingerprint()
        second = self.notes.record(**batch)
        self.assertEqual((first["status"], second["status"]), ("recorded", "unchanged"))
        self.assertEqual(first["facts"], second["facts"])
        self.assertEqual(stamp, self.notes.fingerprint())
        self.notes.record_fact("E15", "/earnings_dates/0/earnings_date")
        self.assertNotEqual(stamp, self.notes.fingerprint())

    def test_invalid_later_note_rolls_back_earlier_resolution(self):
        gap = self.notes.record_note("gap", "Calendar date is stale.", evidence_ids=["E14"], impact="timing")
        before = self.notes.context(), self.notes.fingerprint()
        with self.assertRaisesRegex(ResearchNoteError, "research_note_unknown_fact"):
            self.notes.record(facts=[], notes=[
                {"kind": "resolution", "text": "The new endpoint supplies the upcoming date.",
                 "evidence_ids": ["E15"], "status": "resolved", "supersedes": [gap["id"]]},
                {"kind": "inference", "text": "This references an absent source anchor.", "fact_ids": ["F999"]},
            ])
        self.assertEqual((self.notes.context(), self.notes.fingerprint()), before)
        self.assertEqual(self.notes.context()["notes"][0]["resolved_by"], [])

    def test_agent_note_cannot_be_upgraded_to_verified_fact_or_numeric_confidence(self):
        for extra in ({"kind": "verified_fact"}, {"status": "verified"}, {"confidence": 0.99}):
            note = {"kind": "assumption", "text": "Assume an explicit fiscal year.", **extra}
            with self.subTest(extra=extra), self.assertRaises(ResearchNoteError):
                self.notes.record(facts=[], notes=[note])
        self.assertEqual(self.notes.checkpoint()["note_count"], 0)

    def test_checkpoint_contains_no_note_text_or_source_values(self):
        self.notes.record_fact("E7", "/earnings_estimate/1/avg")
        self.notes.record_note("assumption", "PRIVATE_SUMMARY_SENTINEL", decision="conditional")
        saved = self.notes.checkpoint()
        self.assertEqual(set(saved), {"version", "fact_count", "note_count", "open_note_count",
                                      "resolved_note_count", "fingerprint"})
        self.assertNotIn("PRIVATE_SUMMARY_SENTINEL", json.dumps(saved))
        self.assertNotIn("7.03176", json.dumps(saved))
        self.assertEqual(len(saved["fingerprint"]), 64)

    def test_context_and_returned_values_do_not_mutate_saved_source_or_notes(self):
        sources_before = deepcopy(self.sources)
        fact = self.notes.record_fact("E7", "/earnings_estimate/1/avg", instruments=["NVT"])
        fingerprint = self.notes.fingerprint()
        fact["agent_annotations"]["basis"] = "invented"
        context = self.notes.context()
        context["facts"][0]["instruments"].append("OTHER")
        context["facts"][0]["source_labels"]["basis"]["value"] = "invented"
        self.assertEqual(self.notes.fingerprint(), fingerprint)
        self.assertEqual(self.sources, sources_before)

    def test_no_aggregate_note_or_reference_count_quota(self):
        for number in range(65):
            self.sources[f"EX{number}"] = source(f"EX{number}", "get_quote", {"price": number})
        result = self.notes.record(facts=[], notes=[{
            "kind": "gap", "text": f"Question {number}", "evidence_ids": list(self.sources),
            "instruments": [f"SYM{x}" for x in range(30)]} for number in range(65)])
        self.assertEqual(len(result["notes"]), 65)
        self.assertEqual(self.notes.checkpoint()["note_count"], 65)

        def assert_unbounded_arrays(node):
            if isinstance(node, dict):
                if node.get("type") == "array":
                    self.assertNotIn("maxItems", node)
                for value in node.values():
                    assert_unbounded_arrays(value)
            elif isinstance(node, list):
                for value in node:
                    assert_unbounded_arrays(value)
        assert_unbounded_arrays(research_notes_definition())

    def test_byte_bounded_context_preserves_warning_and_resolution_lineage(self):
        old = self.notes.record_note("gap", "Old calendar needs reconciliation.", evidence_ids=["E14"], impact="timing")
        resolution = self.notes.record_note("resolution", "The earnings endpoint resolves the stale date.",
            evidence_ids=["E15"], status="resolved", impact="timing", supersedes=[old["id"]])
        warning = self.notes.record_note("gap", "NVT organic growth has not been established by these provider values.",
            evidence_ids=["E11"], impact="valuation", instruments=["NVT"])
        assumption = self.notes.record_note("assumption", "The +1y comparison is conditional on aligned fiscal periods.",
            evidence_ids=["E7"], impact="valuation", decision="conditional")
        for number in range(15):
            self.notes.record_note("inference", f"Older comparison {number}: " + "context " * 110, evidence_ids=["E7"])
        self.sources["ELONG"] = source("ELONG", "get_company_info", {"description": "原始來源" * 600})
        fact = self.notes.record_fact("ELONG", "/description")
        before = self.notes.context(), self.notes.fingerprint()
        self.assertGreater(byte_size(before[0]), 15000)
        bounded = self.notes.context(max_bytes=3000)
        self.assertLessEqual(byte_size(bounded), 3000)
        selected = {row["id"]: row for row in bounded["notes"]}
        self.assertEqual(selected[warning["id"]], warning)
        self.assertEqual(selected[assumption["id"]], assumption)
        self.assertEqual(selected[resolution["id"]], resolution)
        self.assertEqual(selected[old["id"]]["status"], "resolved")
        self.assertEqual(selected[old["id"]]["resolved_by"], [resolution["id"]])
        self.assertTrue(selected[old["id"]]["compact"])
        self.assertEqual(bounded["deferred"]["open_warning_count"], 0)
        self.assertGreater(bounded["deferred"]["fact_count"], 0)
        self.assertEqual(self.notes.read([fact["id"]])["records"], [fact])
        self.assertEqual((self.notes.context(), self.notes.fingerprint()), before)

    def test_tiny_context_counts_omitted_ids_and_read_index_can_find_all(self):
        for number in range(65):
            self.notes.record_note("gap", f"Unresolved issue {number}: " + "detail " * 80,
                evidence_ids=["E7"], impact="valuation")
        context = self.notes.context(max_bytes=512)
        self.assertLessEqual(byte_size(context), 512)
        self.assertEqual(context["deferred"]["open_warning_count"], 65)
        self.assertEqual(context["deferred"]["note_count"], 65)
        self.assertFalse(context["deferred"]["ids_complete"])
        self.assertIn("not new gaps", context["notice"])
        indexed, offset = [], 0
        while offset is not None:
            page = self.notes.read([], max_bytes=512, offset=offset)
            self.assertLessEqual(byte_size(page), 512)
            self.assertFalse(page["larger_budget_required"])
            indexed.extend(row["id"] for row in page["records"])
            offset = page["next_offset"]
        self.assertEqual(indexed, [row["id"] for row in self.notes.context()["notes"]])
        self.assertEqual(self.notes.checkpoint()["open_note_count"], 65)

    def test_bounded_read_defers_whole_values_and_can_retrieve_them_unchanged(self):
        fact = self.notes.record_fact("E7", "/earnings_estimate/1/avg", period="Explicitly assumed fiscal period")
        note = self.notes.record_note("assumption", "假設須核對。" * 160, evidence_ids=["E7"], decision="conditional")
        fingerprint = self.notes.fingerprint()
        small = self.notes.read([note["id"]], max_bytes=512)
        self.assertLessEqual(byte_size(small), 512)
        self.assertEqual(small["records"], [])
        self.assertEqual(small["deferred_count"], 1)
        self.assertTrue(small["larger_budget_required"])
        full = self.notes.read([note["id"], fact["id"]], max_bytes=10000)
        self.assertEqual(full["records"], [note, fact])
        self.assertEqual(full["deferred_count"], 0)
        self.assertEqual(self.notes.fingerprint(), fingerprint)
        full["records"][0]["text"] = "changed externally"
        self.assertEqual(self.notes.read([note["id"]])["records"][0], note)

    def test_read_rejects_unknown_ids_and_invalid_capacity_without_mutation(self):
        note = self.notes.record_note("gap", "Check the annual basis.")
        before = self.notes.fingerprint()
        with self.assertRaisesRegex(ResearchNoteError, "research_note_unknown_record"):
            self.notes.read([note["id"], "PRIVATE_MISSING_ID"])
        for budget in (False, 0, 511, "512"):
            with self.subTest(budget=budget), self.assertRaisesRegex(ResearchNoteError, "research_notes_invalid_capacity"):
                self.notes.context(max_bytes=budget)
        with self.assertRaisesRegex(ResearchNoteError, "research_notes_invalid_offset"):
            self.notes.read([], offset=2)
        self.assertEqual(self.notes.fingerprint(), before)

    def test_explicit_read_priority_retains_archived_text_and_exact_fact(self):
        old = self.notes.record_note("gap", "Archived exact detail " + "original " * 45,
            evidence_ids=["E14"], impact="timing")
        resolution = self.notes.record_note("resolution", "New earnings date resolves the original date question.",
            evidence_ids=["E15"], status="resolved", supersedes=[old["id"]], impact="timing")
        fact = self.notes.record_fact("E7", "/earnings_estimate/1/avg")
        for number in range(10):
            self.notes.record_note("gap", f"Current concern {number} " + "warning " * 55, evidence_ids=["E7"])
        original = self.notes.read([old["id"]])["records"][0]
        bounded = self.notes.context(max_bytes=2400, preferred_ids=[old["id"], fact["id"]])
        self.assertLessEqual(byte_size(bounded), 2400)
        self.assertEqual(next(row for row in bounded["notes"] if row["id"] == old["id"]), original)
        self.assertEqual(next(row for row in bounded["facts"] if row["id"] == fact["id"]), fact)
        self.assertEqual(bounded["deferred"]["preferred_count"], 0)
        self.assertEqual(original["resolved_by"], [resolution["id"]])
        too_small = self.notes.context(max_bytes=512, preferred_ids=[old["id"], fact["id"]])
        self.assertLessEqual(byte_size(too_small), 512)
        self.assertEqual(too_small["deferred"]["preferred_count"], 2)


if __name__ == "__main__":
    unittest.main()
