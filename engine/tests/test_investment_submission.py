"""Safe citation repair and non-blocking method diagnostics for real layouts."""
from copy import deepcopy
import json
import unittest

from early_winter.investment_submission import (
    SubmissionValidationError, method_warnings, reference_diagnostics,
    safe_submission_audit, validate_submission_references,
)
from early_winter.investment_agent_validation import validate_entry


TOOLS = {"get_sector": "industry-map", "get_news": "market-news-analyst",
         "get_financials": "company-valuation", "get_company_info": "company-valuation",
         "get_estimates": "estimate-analysis"}
CATALOG = {"industry-map", "market-news-analyst", "company-valuation", "estimate-analysis",
           "compare", "scenario-analyzer", "catalyst-calendar", "thesis-tracker"}


def sources():
    return {"E1": {"tool": "get_sector"}, "E2": {"tool": "get_news"},
            "E3": {"tool": "get_quote"}, "E4": {"tool": "get_company_info"},
            "E5": {"tool": "get_estimates"}}


def submission():
    return {"summary": "PRIVATE_DRAFT_PROSE", "evidence_ids": ["E1", "E2", "E3", "E4", "E5"],
            "recommendations": [{"key_evidence": ["E3", "E4", "E5"], "reason": "PRIVATE_REASON"}],
            "applied_skills": [
                {"skill_id": "compare", "evidence_ids": ["E3", "E4", "E5"], "finding": "PRIVATE_FINDING"},
                {"skill_id": "company-valuation", "evidence_ids": ["E4"]},
                {"skill_id": "estimate-analysis", "evidence_ids": ["E5"]}],
            "memory_application": {"memory_ids": ["Kprivate"], "finding": "PRIVATE_MEMORY_PROSE"}}


class InvestmentSubmissionTests(unittest.TestCase):
    def test_mixed_scope_background_citations_do_not_require_every_mapped_skill(self):
        draft = submission()
        before = deepcopy(draft)
        self.assertTrue(validate_submission_references(draft, sources())["valid"])
        warnings = method_warnings(draft, sources(), tool_skills=TOOLS,
            known_skill_ids=CATALOG, loaded_skill_ids={"compare", "company-valuation", "estimate-analysis"})
        self.assertEqual(warnings, [{"code": "applicable_methods_not_recorded",
            "skill_ids": ["industry-map", "market-news-analyst"], "evidence_ids": ["E1", "E2"]}])
        # The broad sector/news references were the prior preparation/validator
        # mismatch. They now generate information, not a failed submission gate.
        self.assertEqual(draft, before)

    def test_all_reference_fields_are_reported_together_and_can_be_repaired(self):
        draft = submission()
        draft["evidence_ids"].append("E90")
        draft["recommendations"][0]["key_evidence"].append("E91")
        draft["applied_skills"][1]["evidence_ids"].append("E92")
        with self.assertRaises(SubmissionValidationError) as failed:
            validate_submission_references(draft, sources())
        result = failed.exception.to_tool_result()
        self.assertEqual(result["code"], "unknown_market_evidence")
        self.assertEqual({row["field"] for row in result["issues"]},
            {"evidence_ids", "recommendations[0].key_evidence", "applied_skills[1].evidence_ids"})
        self.assertEqual(result["unknown_ids"], ["E90", "E91", "E92"])
        self.assertEqual(result["known_ids"], ["E1", "E2", "E3", "E4", "E5"])
        draft["evidence_ids"].remove("E90")
        draft["recommendations"][0]["key_evidence"].remove("E91")
        draft["applied_skills"][1]["evidence_ids"].remove("E92")
        self.assertTrue(validate_submission_references(draft, sources())["valid"])

    def test_malformed_reference_values_never_echo_private_content(self):
        secret = "PRIVATE_SOURCE_TEXT sk-secret-value"
        draft = submission()
        draft["evidence_ids"] += [secret, {"private": secret}, None, "E１２", "E" + "9" * 50]
        evidence = sources() | {secret: {"tool": "get_news"}}
        with self.assertRaises(SubmissionValidationError) as failed:
            validate_submission_references(draft, evidence)
        rendered = json.dumps(failed.exception.to_tool_result(), ensure_ascii=False)
        self.assertNotIn(secret, rendered)
        self.assertNotIn("E１２", rendered)
        self.assertEqual(failed.exception.safe_details["invalid_id_count"], 5)
        self.assertEqual(str(failed.exception), "unknown_market_evidence")
        self.assertEqual(failed.exception.safe_details["unknown_ids"], [])

    def test_direct_error_construction_still_allowlists_fields_and_ids(self):
        error = SubmissionValidationError({"known_ids": ["E1", "PRIVATE_KNOWN"], "issues": [
            {"field": "PRIVATE_FIELD", "unknown_ids": ["E2", "PRIVATE_UNKNOWN"], "invalid_id_count": 1},
            {"field": "recommendations[1].key_evidence", "unknown_ids": ["E3", "PRIVATE_UNKNOWN"],
             "invalid_id_count": 2}], "private": "PRIVATE_EXTRA"})
        output = error.to_tool_result()
        self.assertNotIn("PRIVATE", json.dumps(output))
        self.assertEqual(output["known_ids"], ["E1"])
        self.assertEqual(output["unknown_ids"], ["E3"])
        self.assertEqual(output["field"], "recommendations[1].key_evidence")
        copy = error.safe_details
        copy["known_ids"].append("E99")
        self.assertNotIn("E99", error.safe_details["known_ids"])

    def test_method_names_and_missing_bookkeeping_are_only_warnings(self):
        draft = submission()
        draft["applied_skills"] = [
            {"skill_id": "compare", "evidence_ids": []},
            {"skill_id": "PRIVATE_INVENTED_METHOD", "evidence_ids": ["E1"]}]
        warnings = method_warnings(draft, sources(), tool_skills=TOOLS,
            known_skill_ids=CATALOG, loaded_skill_ids=[])
        codes = {row["code"] for row in warnings}
        self.assertIn("unrecognized_method_id", codes)
        self.assertIn("method_application_not_in_loaded_context", codes)
        self.assertIn("method_application_without_evidence", codes)
        self.assertNotIn("PRIVATE_INVENTED_METHOD", json.dumps(warnings))
        self.assertTrue(validate_submission_references(draft, sources())["valid"])

    def test_valid_method_ids_have_no_fixed_count_quota(self):
        draft = submission()
        draft["applied_skills"] = [{"skill_id": identifier, "evidence_ids": ["E1"]}
                                   for identifier in sorted(CATALOG)]
        self.assertEqual(method_warnings(draft, sources(), tool_skills=TOOLS,
            known_skill_ids=CATALOG, loaded_skill_ids=CATALOG), [])

    def test_safe_audit_preserves_failed_reference_locations_but_no_draft_prose(self):
        draft = submission()
        draft["recommendations"][0]["key_evidence"] = ["E3", "E99", "PRIVATE_MALFORMED_ID"]
        original = deepcopy(draft)
        audit = safe_submission_audit(draft, sources())
        self.assertNotIn("PRIVATE", json.dumps(audit))
        self.assertEqual(len(audit["submission_sha256"]), 64)
        self.assertFalse(audit["references_valid"])
        self.assertEqual(audit["reference_issues"], [{"field": "recommendations[0].key_evidence",
            "unknown_ids": ["E99"], "invalid_id_count": 1}])
        self.assertEqual(audit["recommendation_count"], 1)
        self.assertEqual(audit["method_application_count"], 3)
        self.assertEqual(draft, original)
        draft["summary"] = "A changed private draft."
        self.assertNotEqual(audit["submission_sha256"], safe_submission_audit(draft, sources())["submission_sha256"])

    def test_valid_reference_ids_do_not_bypass_required_entry_evidence(self):
        draft = submission()
        evidence = sources()
        self.assertTrue(validate_submission_references(draft, evidence)["valid"])
        with self.assertRaisesRegex(ValueError, "entry_requires_current_numeric_instrument_quote"):
            validate_entry({"action": "enter", "instrument": "NVT", "key_evidence": ["E3", "E4"]}, evidence,
                           as_of="2026-11-16T12:00:00+00:00")

    def test_diagnostics_do_not_silently_normalize_invalid_ids(self):
        draft = submission()
        draft["evidence_ids"] = [" E1", "e1", "E1\n", "E2"]
        diagnostics = reference_diagnostics(draft, sources())
        self.assertFalse(diagnostics["valid"])
        self.assertEqual(diagnostics["invalid_id_count"], 3)
        self.assertEqual(diagnostics["fields"][0]["ids"], ["E2"])


if __name__ == "__main__":
    unittest.main()
