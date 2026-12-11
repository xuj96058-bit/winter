"""Offline analyst-method retrieval, without model calls or private fixtures."""
import json
from contextlib import closing
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from memory_training.knowledge_store import KnowledgeStore
from early_winter.workbench.knowledge_chat import build_knowledge_context, validate_source_snapshot
from early_winter.workbench.knowledge_retrieval import ALGORITHM, concepts, normalize, phrase_pattern
from early_winter.workbench.knowledge_hierarchy import publish_hierarchy

EARLY = "2025-01-01T00:00:00+00:00"
CUTOFF = "2025-02-01T00:00:00+00:00"
LATER = "2025-03-01T00:00:00+00:00"


class AnalystMethodRetrievalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.addCleanup(self.temp.cleanup)
        self.store = KnowledgeStore(Path(self.temp.name) / "knowledge.db")

    def source(self, text, title="Methods", at=EARLY):
        with patch("memory_training.memory_agent.utc_now", return_value=at):
            source = self.store.import_source(title + ".txt", text.encode("utf-8"), title=title)
        return source, self.store.source_detail(source["id"])["memories"]

    @staticmethod
    def ids(context):
        return [row["memory_id"] for row in context["memories"]]

    def test_chinese_question_recalls_english_method_with_original_conditions(self):
        original = ("Earnings quality compares reported profit with operating cash flow. "
                    "The comparison requires consistent periods; one seasonal quarter is insufficient.")
        source, notes = self.source(original + "\n\nA river delta forms where sediment accumulates.")
        context = build_knowledge_context(self.store, [source["id"]], "盈利質量如何透過現金流判斷？", max_memories=1)
        self.assertEqual(self.ids(context), [notes[0]["id"]])
        self.assertEqual(context["memories"][0]["text"], original)
        diagnostics = context["retrieval_diagnostics"]
        self.assertEqual(diagnostics["algorithm"], ALGORITHM)
        self.assertTrue({"earnings_quality", "cash_flow"}.issubset(diagnostics["matched_concepts"]))
        self.assertEqual(diagnostics["memory_ids"], self.ids(context))
        self.assertEqual(context["snapshot"]["version"], 2)
        self.assertTrue(validate_source_snapshot(self.store, context["snapshot"]))

    def test_english_and_simplified_questions_recall_traditional_financial_terms(self):
        source, notes = self.source("應收帳款周轉放慢時，先核對收款條款與季節性，再評估信用風險。\n\n觀察庫存商品是否過時。")
        for query in ("How should receivables be assessed?", "应收账款与收款条款如何比较？"):
            with self.subTest(query=query):
                context = build_knowledge_context(self.store, [source["id"]], query, max_memories=1)
                self.assertEqual(self.ids(context), [notes[0]["id"]])
                self.assertIn("receivables", context["retrieval_diagnostics"]["matched_concepts"])
        self.assertEqual(normalize("财务报表与资产负债"), normalize("財務報表與資產負債"))
        self.assertEqual(concepts("库存、护城河、营运资本"), concepts("庫存、護城河、營運資本"))

    def test_concepts_require_words_not_substrings_and_do_not_invent_relevance(self):
        self.assertNotIn("free_cash_flow", concepts("xfcfy"))
        self.assertNotIn("valuation", concepts("revaluationary"))
        self.assertIn("discounted_cash_flow", concepts("Discounted-cash-flow"))
        source, _ = self.source("Cash flow should be reconciled to the cash balance.")
        context = build_knowledge_context(self.store, [source["id"]], "How would you analyze an obsidian sundial?")
        self.assertEqual(context["memories"], [])
        self.assertEqual(context["retrieval_diagnostics"]["matched_concepts"], [])

    def test_english_funding_question_recalls_chinese_manufacturing_evidence(self):
        source, notes = self.source("設備更新增加資本開支；營運現金流不足時，分開核對外部融資和資金來源。\n\n工廠用電量較大，應核對單位耗能。")
        context = build_knowledge_context(self.store, [source["id"]],
            "Capital spending is rising. How should external funding and cash from operations be compared?", max_memories=1)
        self.assertEqual(self.ids(context), [notes[0]["id"]])
        self.assertTrue({"capital_expenditure", "financing", "operating_cash_flow"}.issubset(
            context["memories"][0]["retrieval_match"]["matched_concepts"]))

    def test_chinese_credit_question_recalls_line_wrapped_english_evidence(self):
        source, notes = self.source("Corporate credit\nspreads reflect compensation for default and liquidity risk. Compare credit spreads with equities over consistent dates.\n\nElectricity use rose during summer.")
        context = build_knowledge_context(self.store, [source["id"]], "信用利差與股票表現應如何核對？", max_memories=1)
        self.assertEqual(self.ids(context), [notes[0]["id"]])
        self.assertIn("credit_spreads", context["retrieval_diagnostics"]["matched_concepts"])

    def test_inflation_measures_and_policy_actions_cross_languages(self):
        source, notes = self.source("CPI figures should be read together with the central bank's rate hikes and the timing of equities' response.\n\nCompany inventories can be seasonal.")
        context = build_knowledge_context(self.store, [source["id"]], "通脹公布、加息與股市反應的順序", max_memories=1)
        self.assertEqual(self.ids(context), [notes[0]["id"]])
        self.assertTrue({"inflation", "interest_rates", "equity_market"}.issubset(
            context["memories"][0]["retrieval_match"]["matched_concepts"]))

    def test_multi_concept_alignment_outweighs_one_repetitive_topic(self):
        source, notes = self.source("通脹與股市同時變化並不證明因果；需要檢查同期事件與其他因素。\n\n" +
            "Inflation inflation inflation. Compare inflation readings with past inflation. " * 16)
        context = build_knowledge_context(self.store, [source["id"]],
            "Inflation and stock market attribution: what about concurrent events?", max_memories=1)
        self.assertEqual(self.ids(context), [notes[0]["id"]])
        self.assertEqual(context["memories"][0]["retrieval_match"]["concept_coverage"], 1.0)

    def test_ambiguous_words_do_not_alone_activate_finance_or_override_other_subject(self):
        for word in ("bank", "capital", "credit", "spread", "rate", "lead"):
            self.assertEqual(concepts(word), set())
        source, _ = self.source("A bank provides credit subject to repayment conditions.")
        context = build_knowledge_context(self.store, [source["id"]], "How is a river bank shaped by flowing water?")
        self.assertEqual(context["memories"], [])
        # Keep lexical search useful for a single name or an uncovered topic.
        named, notes = self.source("Zerinth manufactures pressure vessels.\n\nDuration and convexity describe different bond sensitivities.", "Other")
        for question, expected in [("Zerinth", notes[0]["id"]), ("duration convexity", notes[1]["id"])]:
            self.assertEqual(self.ids(build_knowledge_context(self.store, [named["id"]], question, max_memories=1)), [expected])

    def test_phrase_matching_agrees_with_aliases_for_hyphens_and_wrapped_words(self):
        for original in ("cash-flow", "cash\u2011flow", "cash\n  flow", "cash\u2014flow"):
            with self.subTest(original=original):
                self.assertIn("cash_flow", concepts(original))
                self.assertIsNotNone(phrase_pattern("cash flow").search(normalize(original)))
        self.assertIsNone(phrase_pattern("credit spread").search(normalize("credit spreadable")))
        self.assertIsNone(phrase_pattern("").search("anything"))

    def test_exact_uncovered_phrase_ranks_above_scattered_words(self):
        source, notes = self.source("Reverse factoring can alter reported payment terms.\n\nFactoring involves invoices. Reverse the order of the chart labels.")
        context = build_knowledge_context(self.store, [source["id"]], "reverse factoring", max_memories=1)
        self.assertEqual(self.ids(context), [notes[0]["id"]])
        self.assertIn("reverse factoring", context["memories"][0]["retrieval_match"]["matched_phrases"])

    def test_term_repetition_does_not_bury_a_complete_method(self):
        method = "Receivables turnover compares credit sales to average accounts receivable; align reporting periods."
        source, notes = self.source(method + "\n\n" + "receivables " * 180)
        context = build_knowledge_context(self.store, [source["id"]], "receivables turnover", max_memories=1)
        self.assertEqual(self.ids(context), [notes[0]["id"]])

    def test_source_title_and_generic_task_words_cannot_create_relevance(self):
        source, notes = self.source("請根據資料分析方法，說明相關問題。\n\n應收帳款的收款期限延長時需核對信用政策。", "Cash flow methods")
        for question in ("cash flow", "請根據這些資料說明如何縫製窗簾的方法。", "How do these methods explain making curtains?"):
            with self.subTest(question=question):
                context = build_knowledge_context(self.store, [source["id"]], question)
                self.assertEqual(context["memories"], [])

    def test_hierarchy_supplements_instead_of_displacing_relevant_originals(self):
        source, notes = self.source("Receivables turnover requires consistent credit sales and balances.\n\nInventory turnover requires compatible cost measures.")
        method = self.store.add_derived_memory("General research method: analyze questions using supplied information.",
            parent_memory_ids=[notes[0]["id"]], kind="summary")
        case = self.store.add_derived_memory("An illustrative case about a refinery, unrelated to customer collections.",
            parent_memory_ids=[notes[1]["id"]], kind="summary")
        entries = []
        for index, (ident, role) in enumerate([(notes[0]["id"], "evidence"), (notes[1]["id"], "evidence"),
                                              (method["id"], "method"), (case["id"], "case")]):
            ticket = self.store.begin_memory_learning(ident)
            self.store.complete_memory_learning(ticket, {"summary": "Read material.", "conditions": "Check sources.",
                "limitations": "Unverified.", "research_use": "Research.", "source_quote": ticket["text"]})
            entries.append(dict(note_id=ident, role=role, key=f"fixture-{ident}", position=index))
        with closing(self.store._open()) as db, db:
            publish_hierarchy(db, entries, [dict(method_id=method["id"], case_id=case["id"], reason="Illustration.", position=0)])
        context = build_knowledge_context(self.store, [source["id"]], "receivables turnover", max_memories=2)
        self.assertEqual(self.ids(context)[0], notes[0]["id"])
        self.assertNotIn(method["id"], self.ids(context))
        self.assertNotIn(case["id"], self.ids(context))
        unrelated = build_knowledge_context(self.store, [source["id"]], "How do these methods explain making curtains?")
        self.assertEqual(unrelated["memories"], [])

    def test_diverse_originals_keep_relevant_conditions_ahead_of_duplicate_examples(self):
        method = "Inventory turnover measures how quickly goods are sold. Compare inventory turnover across periods."
        caveat = ("Inventory turnover must be compared within the same industry. "
                  "A seasonal build before a holiday does not by itself imply impaired demand.")
        source, notes = self.source(method + "\n\n" + method + " Example A.\n\n" + method + " Example B.\n\n" + caveat)
        context = build_knowledge_context(self.store, [source["id"]], "inventory turnover", max_memories=2)
        self.assertIn(notes[0]["id"], self.ids(context))
        self.assertIn(notes[3]["id"], self.ids(context))
        self.assertIn("seasonal", context["memories"][1]["text"])

    def test_expansion_cannot_bypass_source_selection_mixed_provenance_or_cutoff(self):
        selected, notes = self.source("現金流須核對應收帳款與報表期間。", "Selected")
        hidden, hidden_notes = self.source("Cash flow SECRET_UNSELECTED.", "Hidden")
        with patch("memory_training.memory_agent.utc_now", return_value=EARLY):
            mixed = self.store.add_derived_memory("Cash flow SECRET_MIXED", parent_memory_ids=[notes[0]["id"], hidden_notes[0]["id"]])
        late, late_notes = self.source("Cash flow SECRET_FUTURE.", "Future", at=LATER)
        context = build_knowledge_context(self.store, [selected["id"], late["id"]], "cash flow", as_of=CUTOFF)
        self.assertEqual(self.ids(context), [notes[0]["id"]])
        self.assertNotIn(mixed["id"], self.ids(context))
        self.assertNotIn(late_notes[0]["id"], self.ids(context))
        self.assertNotIn("SECRET_", json.dumps(context))
        self.assertEqual(context["retrieval_diagnostics"]["candidate_count"], 1)
        self.assertTrue(validate_source_snapshot(self.store, context["snapshot"]))

    def test_stale_learned_alias_does_not_recall_revised_original(self):
        source, notes = self.source("A generic observation about a ceramic bowl.")
        ticket = self.store.begin_memory_learning(notes[0]["id"])
        self.store.complete_memory_learning(ticket, {"summary": "Discounted cash flow", "conditions": "Use consistent periods",
            "limitations": "A hypothesis", "research_use": "Valuation", "source_quote": "A generic observation"})
        before = build_knowledge_context(self.store, [source["id"]], "現金流折現")
        self.assertEqual(self.ids(before), [notes[0]["id"]])
        self.store.update_memory(notes[0]["id"], "A revised observation about a ceramic bowl.")
        after = build_knowledge_context(self.store, [source["id"]], "現金流折現")
        self.assertEqual(after["memories"], [])
        self.assertFalse(validate_source_snapshot(self.store, before["snapshot"]))

    def test_late_understanding_match_survives_query_centered_packing(self):
        source, notes = self.source("A source paragraph describing valuation assumptions.")
        ticket = self.store.begin_memory_learning(notes[0]["id"])
        condition = "General background and reporting context. " * 12 + "Discounted cash flow requires consistent currency and discount rates."
        self.store.complete_memory_learning(ticket, {"summary": "A financial analysis procedure.",
            "conditions": condition, "limitations": "The assumptions remain uncertain.",
            "research_use": "Evaluate the inputs.", "source_quote": "A source paragraph"})
        context = build_knowledge_context(self.store, [source["id"]], "現金流折現", max_memories=1)
        self.assertEqual(self.ids(context), [notes[0]["id"]])
        excerpt = context["memories"][0]["understanding"]["conditions"]
        self.assertIn("Discounted cash flow", excerpt)
        self.assertIn("consistent currency", excerpt)
        self.assertLessEqual(len(excerpt), 380)
        self.assertIn(excerpt, condition)
        self.assertTrue(context["memories"][0]["truncated"])
        self.assertTrue(validate_source_snapshot(self.store, context["snapshot"]))

    def test_bounded_diagnostics_describe_only_final_delivered_records(self):
        source, _ = self.source("現金流" + "核對期間與原始憑證。" * 250 + "\n\n現金流存在季節性，需查看多個期間。")
        context = build_knowledge_context(self.store, [source["id"]], "cash flow", max_chars=2400)
        encoded = json.dumps(context, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        self.assertLessEqual(len(encoded), 2400)
        self.assertTrue(context["memories"])
        self.assertEqual(context["retrieval_diagnostics"]["memory_ids"], self.ids(context))
        self.assertEqual({row["id"] for row in context["snapshot"]["memories"]}, set(self.ids(context)))
        self.assertTrue(validate_source_snapshot(self.store, context["snapshot"]))


if __name__ == "__main__":
    unittest.main()
