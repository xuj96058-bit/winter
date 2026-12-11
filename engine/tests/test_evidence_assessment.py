"""Production-shaped, independent fixtures for advisory evidence constraints."""
from copy import deepcopy
from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]
from early_winter.workbench.evidence_assessment import (
    assess_evidence, assessment_is_current, validate_answer_citations, verify_exact_quote)


def memory(text, ident=1, *, kind="source_excerpt", **extra):
    return {"memory_id": ident, "revision": 1, "source_ids": ["source-a"], "kind": kind,
            "title": "Independent synthetic passage", "text": text, "understanding": {},
            "learning_status": "pending", "truncated": False, **extra}


def context(*rows, **extra):
    return {"kind": "book_knowledge", "books": [{"source_id": "source-a", "status": "ready"}],
            "memories": list(rows), "relations": [],
            "snapshot": {"sources": [{"id": "source-a"}],
                         "memories": [{"id": row["memory_id"], "revision": row["revision"]} for row in rows]},
            "coverage": {"available_count": len(rows), "partial": True},
            "retrieval_diagnostics": {"candidate_count": len(rows)}, **extra}


class EvidenceAssessmentTests(unittest.TestCase):
    def test_cross_language_concepts_do_not_require_literal_words(self):
        packet = context(memory("經營現金流應與同期間的盈利比較；不能把淨利直接當成已收現金。"))
        assessment = assess_evidence("How should operating cash flow be compared with earnings?", packet)
        self.assertEqual(assessment["status"], "supported")
        self.assertEqual(assessment["label"], "找到相關證據，仍需核對結論")
        self.assertFalse(assessment["entailment_checked"])
        self.assertEqual(assessment["original_memory_ids"], [1])

    def test_unsupported_paraphrase_is_uncertain_not_automatic_refusal(self):
        packet = context(memory("Rack deployment waits for cooling acceptance and utility inspection.",
                                retrieval_match={"semantic_score": .99}))
        result = assess_evidence("機房何時才能真正投入使用？", packet)
        self.assertEqual(result["status"], "uncertain")
        self.assertEqual(result["candidate_state"], "weak")

    def test_no_candidates_and_budget_omission_are_different(self):
        empty = assess_evidence("How does cash flow work?", context())
        omitted = assess_evidence("How does cash flow work?", context(
            retrieval_diagnostics={"candidate_count": 12}, coverage={"available_count": 12}))
        self.assertEqual(empty["candidate_state"], "no_candidates")
        self.assertEqual(omitted["candidate_state"], "no_delivered_evidence")
        self.assertEqual(empty["status"], "insufficient")

    def test_unknown_entity_is_not_replaced_by_a_similar_company(self):
        packet = context(memory("ACME reported 2024 operating cash flow of 80 units."))
        result = assess_evidence("What was ORBITAL's 2024 operating cash flow?", packet)
        self.assertEqual(result["status"], "insufficient")
        self.assertEqual(result["supporting_memory_ids"], [])
        self.assertIn("request_scope_mismatch", [gap["code"] for gap in result["gaps"]])

    def test_entity_in_book_title_does_not_establish_passage_subject(self):
        packet = context(memory("BETA reported operating cash flow of 80 units.", title="ACME research book"))
        result = assess_evidence("What was ACME operating cash flow?", packet)
        self.assertEqual(result["status"], "insufficient")

    def test_explicit_aliases_allow_cross_language_names_without_guessing(self):
        packet = context(memory("甲星公司 2024 年經營現金流為 80 單位。"))
        result = assess_evidence("ACME 2024 operating cash flow?", packet, entity_aliases={"ACME": ["甲星公司"]})
        self.assertEqual(result["status"], "supported")
        self.assertEqual(result["claims"][0]["source_ids"], ["source-a"])

    def test_natural_chinese_company_and_year_are_checked(self):
        packet = context(memory("甲星科技2023年經營現金流為80單位。"))
        result = assess_evidence("甲星科技2024年的經營現金流是多少？", packet)
        self.assertIn("甲星科技", result["requirements"]["entities"])
        self.assertEqual(result["status"], "insufficient")

    def test_same_subject_wrong_year_is_not_support(self):
        packet = context(memory("ACME reported 2023 operating cash flow of 80 units."))
        result = assess_evidence("ACME 2024 operating cash flow?", packet)
        self.assertEqual(result["status"], "insufficient")
        self.assertEqual(result["original_memory_ids"], [])

    def test_separate_sources_can_answer_a_same_period_company_comparison(self):
        packet = context(memory("ACME 2024 operating cash flow was 80 units."),
                         memory("BETA 2024 operating cash flow was 70 units.", 2))
        result = assess_evidence("Compare ACME and BETA operating cash flow in 2024.", packet)
        self.assertEqual(result["status"], "supported")
        self.assertEqual(result["original_memory_ids"], [1, 2])

    def test_a_missing_company_in_comparison_is_partial(self):
        packet = context(memory("ACME 2024 operating cash flow was 80 units."))
        result = assess_evidence("Compare ACME and BETA operating cash flow in 2024.", packet)
        self.assertEqual(result["status"], "partial")
        self.assertIn("missing_entities", [gap["code"] for gap in result["gaps"]])

    def test_company_name_in_unrelated_passage_cannot_fill_comparison_gap(self):
        packet = context(memory("ACME 2024 gross margin was 20 percent."),
                         memory("BETA 2024 operating cash flow was 70 units.", 2))
        result = assess_evidence("Compare ACME and BETA operating cash flow in 2024.", packet)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["supporting_memory_ids"], [2])

    def test_year_match_cannot_override_wrong_quarter(self):
        packet = context(memory("ACME Q2 2024 operating cash flow was 70 units."))
        result = assess_evidence("ACME Q1 2024 operating cash flow?", packet)
        self.assertEqual(result["status"], "insufficient")

    def test_known_future_availability_excludes_text(self):
        packet = context(memory("Cash flow is compared with earnings.", available_at="2025-03-01T00:00:00Z"))
        result = assess_evidence("As of 2025-02-01, compare cash flow and earnings.", packet)
        self.assertEqual(result["status"], "insufficient")
        self.assertIn("after_requested_cutoff", result["evidence"][0]["excluded_reasons"])

    def test_missing_cutoff_metadata_stays_uncertain(self):
        packet = context(memory("Cash flow should be compared with earnings."))
        result = assess_evidence("As of 2025-02-01, compare cash flow and earnings.", packet)
        self.assertEqual(result["status"], "uncertain")
        self.assertIn("requested_cutoff_unverified", [gap["code"] for gap in result["gaps"]])

    def test_unparseable_time_does_not_bypass_cutoff_check(self):
        packet = context(memory("Cash flow should be compared with earnings.", available_at="sometime"))
        result = assess_evidence("As of 2025-02-01, compare cash flow and earnings.", packet)
        self.assertEqual(result["status"], "uncertain")

    def test_upstream_validated_cutoff_can_supply_time_scope(self):
        packet = context(memory("Cash flow should be compared with earnings."), as_of="2025-01-01T00:00:00Z")
        result = assess_evidence("As of 2025-02-01, compare cash flow and earnings.", packet)
        self.assertEqual(result["status"], "supported")

    def test_partial_topic_support_is_disclosed(self):
        packet = context(memory("Cash flow describes actual cash received and paid."))
        result = assess_evidence("Compare cash flow and dilution.", packet)
        self.assertNotEqual(result["status"], "insufficient")
        # Use two defined concepts to make the missing requirement inspectable.
        result = assess_evidence("Compare cash flow and credit spreads.", packet)
        self.assertEqual(result["status"], "partial")

    def test_derived_and_saved_understanding_are_not_original(self):
        derived = context(memory("Cash flow should be compared with earnings.", kind="hypothesis"))
        result = assess_evidence("Quote the cash flow and earnings rule verbatim.", derived)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["original_memory_ids"], [])
        self.assertIn("original_quote_unavailable", [gap["code"] for gap in result["gaps"]])
        learned = context(memory("The original passage describes a building.", learning_status="ready",
                                 understanding={"summary": "Cash flow should be compared with earnings."}))
        result = assess_evidence("Compare cash flow and earnings.", learned)
        self.assertNotEqual(result["status"], "supported")
        self.assertEqual(result["original_memory_ids"], [])

    def test_inactive_source_or_memory_and_mixed_ownership_are_excluded(self):
        base = context(memory("Cash flow should be compared with earnings."))
        for change in ("source", "memory", "membership", "revision"):
            with self.subTest(change=change):
                packet = deepcopy(base)
                if change == "source":
                    packet["books"][0]["status"] = "deleted"
                elif change == "memory":
                    packet["memories"][0]["status"] = "inactive"
                elif change == "membership":
                    packet["memories"][0]["source_ids"].append("unselected-private-source")
                else:
                    packet["memories"][0]["revision"] = 2
                result = assess_evidence("Compare cash flow and earnings.", packet)
                self.assertEqual(result["status"], "insufficient")
                self.assertFalse(verify_exact_quote("Cash flow", packet, memory_id=1)["valid"])

    def test_explicit_absence_cannot_become_an_answer(self):
        packet = context(memory("ACME 2024 operating cash flow was not disclosed."))
        result = assess_evidence("ACME 2024 operating cash flow?", packet)
        self.assertEqual(result["status"], "insufficient")
        self.assertIn("explicit_information_gap", [gap["code"] for gap in result["gaps"]])

    def test_missing_data_is_itself_an_answer_to_disclosure_question(self):
        packet = context(memory("ACME 2024 operating cash flow was not disclosed."))
        result = assess_evidence("Did ACME disclose operating cash flow for 2024?", packet)
        self.assertEqual(result["status"], "supported")

    def test_absence_for_one_topic_does_not_erase_other_supplied_facts(self):
        packet = context(memory("ACME 2024 cash flow was not disclosed. ACME 2024 earnings were 70 units."))
        result = assess_evidence("Compare ACME 2024 cash flow and earnings.", packet)
        self.assertEqual(result["status"], "partial")
        earnings_only = assess_evidence("ACME 2024 earnings?", packet)
        self.assertEqual(earnings_only["status"], "supported")

    def test_missing_company_value_cannot_borrow_another_company_evidence(self):
        packet = context(memory("ACME 2024 operating cash flow was not disclosed."),
                         memory("BETA 2024 operating cash flow was 80 units.", 2))
        result = assess_evidence("Compare ACME and BETA operating cash flow in 2024.", packet)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["supporting_memory_ids"], [2])
        self.assertIn("missing_entities", [gap["code"] for gap in result["gaps"]])
        acme = next(claim for claim in result["claims"] if claim["requirement"] == "entities" and claim["value"] == "ACME")
        beta = next(claim for claim in result["claims"] if claim["requirement"] == "entities" and claim["value"] == "BETA")
        self.assertEqual(acme["state"], "missing")
        self.assertEqual(acme["memory_ids"], [])
        self.assertEqual(beta["state"], "matched")
        self.assertEqual(beta["memory_ids"], [2])

    def test_topic_claim_does_not_treat_an_absence_mention_as_support(self):
        packet = context(memory("ACME 2024 cash flow was not disclosed. ACME 2024 earnings were 70 units."))
        result = assess_evidence("Compare ACME 2024 cash flow and earnings.", packet)
        cash = next(claim for claim in result["claims"] if claim["requirement"] == "topics" and claim["value"] == "cash_flow")
        earnings = next(claim for claim in result["claims"] if claim["requirement"] == "topics" and claim["value"] == "earnings")
        self.assertEqual(cash["state"], "missing")
        self.assertEqual(earnings["state"], "matched")

    def test_unknown_metadata_is_uncertain_rather_than_asserted_revocation(self):
        packet = context(memory("Cash flow should be compared with earnings."))
        packet["snapshot"] = {}
        result = assess_evidence("Compare cash flow and earnings.", packet)
        self.assertEqual(result["status"], "uncertain")
        self.assertEqual(result["eligible_memory_ids"], [])

    def test_duplicate_memory_id_cannot_choose_the_convenient_copy(self):
        packet = context(memory("Cash flow rose."), memory("Cash flow fell."))
        result = assess_evidence("What happened to cash flow?", packet)
        self.assertEqual(result["status"], "insufficient")
        self.assertFalse(verify_exact_quote("Cash flow rose.", packet, memory_id=1)["valid"])

    def test_conflicting_relation_prevents_unqualified_supported_label(self):
        packet = context(memory("Cash flow rose."), memory("Cash flow fell.", 2),
                         relations=[{"from_id": 1, "to_id": 2, "kind": "contradicts"}])
        result = assess_evidence("What happened to cash flow?", packet)
        self.assertEqual(result["status"], "uncertain")

    def test_scores_do_not_change_assessment_and_inputs_are_untouched(self):
        packet = context(memory("Cash flow should be compared with earnings.", retrieval_match={"semantic_score": .01}))
        original = deepcopy(packet)
        a = assess_evidence("Compare cash flow and earnings.", packet)
        self.assertEqual(packet, original)
        packet["memories"][0]["retrieval_match"]["semantic_score"] = .99
        b = assess_evidence("Compare cash flow and earnings.", packet)
        self.assertEqual(a["status"], b["status"])
        self.assertEqual(a["claims"], b["claims"])
        self.assertNotIn("confidence", a)

    def test_receipt_binds_query_context_and_own_contents_without_prose_copy(self):
        query = "Compare cash flow and earnings."
        text = "PRIVATE PASSAGE: Cash flow should be compared with earnings."
        packet = context(memory(text))
        result = assess_evidence(query, packet)
        self.assertTrue(assessment_is_current(result, query, packet))
        packet["evidence_assessment"] = result
        self.assertTrue(assessment_is_current(result, query, packet))
        self.assertFalse(assessment_is_current(result, query + " Now", packet))
        altered = deepcopy(result)
        altered["status"] = "insufficient"
        self.assertFalse(assessment_is_current(altered, query, packet))
        self.assertNotIn(text, json.dumps(result))
        self.assertNotIn(query, json.dumps(result))
        packet["memories"][0]["revision"] = 2
        self.assertFalse(assessment_is_current(result, query, packet))

    def test_exact_quote_uses_original_slice_without_normalization(self):
        packet = context(memory("原文：Ｃａｓｈ flow must be checked.\nDo not infer profit."))
        good = verify_exact_quote("Ｃａｓｈ flow must be checked.", packet, memory_id=1)
        self.assertTrue(good["valid"])
        self.assertEqual(packet["memories"][0]["text"][good["start"]:good["end"]], "Ｃａｓｈ flow must be checked.")
        for bad in ("Cash flow must be checked.", "Ｃａｓｈ flow … profit."):
            self.assertFalse(verify_exact_quote(bad, packet, memory_id=1)["valid"])
        self.assertFalse(verify_exact_quote("Ｃａｓｈ flow", packet, memory_id=1, source_id="other")["valid"])

    def test_answer_quote_and_citation_checks_do_not_claim_entailment(self):
        packet = context(memory("Cash flow must be checked."))
        good = validate_answer_citations("原文：「Cash flow must be checked.」[記憶 #1]", packet)
        self.assertTrue(good["valid"])
        self.assertFalse(good["entailment_checked"])
        wrong = validate_answer_citations("原文：「Cash flow always proves profit.」[記憶 #1]", packet)
        self.assertFalse(wrong["valid"])
        hallucinated = validate_answer_citations("Profit is guaranteed. [記憶 #999]", packet)
        self.assertFalse(hallucinated["valid"])
        # Known citation + unsupported prose passes formatting, not entailment.
        merely_formatted = validate_answer_citations("Profit is guaranteed. [記憶 #1]", packet)
        self.assertTrue(merely_formatted["valid"])
        self.assertFalse(merely_formatted["entailment_checked"])

    def test_ordinary_quoted_terms_are_not_misclassified_as_verbatim_claims(self):
        packet = context(memory("Operating cash flow describes cash generated by operations."))
        result = validate_answer_citations('這是「內生現金」的概念 [記憶 #1]。也可稱為 "operating cash" [記憶 #1]。', packet)
        self.assertTrue(result["valid"])
        self.assertEqual(result["quote_checks"], [])

    def test_markdown_wrapped_source_labels_still_audit_exact_quotes(self):
        packet = context(memory("Cash flow must be checked."))
        labels = ("**source says:** ", "**原文：**", "__作者說：__", "*exact quote:* ", "`原文`：")
        for label in labels:
            with self.subTest(label=label):
                wrong = validate_answer_citations(label + '"Cash flow is always profit." [memory #1]', packet)
                self.assertFalse(wrong["valid"])
                self.assertIn("invalid_exact_quote", [issue["code"] for issue in wrong["issues"]])
                good = validate_answer_citations(label + "「Cash flow must be checked.」 [記憶 #1]", packet)
                self.assertTrue(good["valid"])
                self.assertEqual(len(good["quote_checks"]), 1)
        ordinary = validate_answer_citations('**相關術語：** "operating cash" [memory #1]', packet)
        self.assertTrue(ordinary["valid"])
        self.assertEqual(ordinary["quote_checks"], [])

    def test_requested_verbatim_and_markdown_quotes_need_exact_cited_text(self):
        packet = context(memory("Cash flow must be checked."))
        required = validate_answer_citations("Cash flow should be reviewed. [記憶 #1]", packet, exact_quote_required=True)
        self.assertFalse(required["valid"])
        quoted = validate_answer_citations("> Cash flow must be checked. [記憶 #1]", packet)
        self.assertTrue(quoted["valid"])
        self.assertEqual(len(quoted["quote_checks"]), 1)
        paraphrased = validate_answer_citations("> Cash flow guarantees profit. [記憶 #1]", packet)
        self.assertFalse(paraphrased["valid"])

    def test_real_delivered_context_schema_works_without_vector_or_network(self):
        from memory_training.knowledge_store import KnowledgeStore
        from early_winter.workbench.knowledge_chat import build_knowledge_context
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as folder:
            store = KnowledgeStore(Path(folder) / "knowledge.db")
            source = store.import_source("independent.txt", "經營現金流應與同期間盈利比較。".encode(), "Synthetic source")
            with patch("early_winter.workbench.knowledge_vectors.vector_search", side_effect=AssertionError("No vector I/O")):
                packet = build_knowledge_context(store, [source["id"]], "Compare operating cash flow and earnings.", retrieval_mode="bm25")
            result = assess_evidence("Compare operating cash flow and earnings.", packet)
            self.assertEqual(result["status"], "supported")
            self.assertTrue(verify_exact_quote("經營現金流應與同期間盈利比較。", packet,
                memory_id=packet["memories"][0]["memory_id"])["valid"])


if __name__ == "__main__":
    unittest.main()
