"""On-demand relevance filtering with actual UTF-8 capacity, not fixed quotas."""
from copy import deepcopy
import json
import unittest

from early_winter.investment_context_filter import (
    CONCLUSION_CORE, select_active_memories, select_active_skills,
)
from early_winter.investment_skills import CORE_SKILLS, OPTIONAL_SKILLS


def memory(identifier, text, *, role="methods", **extra):
    return {"id": identifier, "title": "Research memory " + identifier, "text": text,
            "role": role, "revision": 3, "source_ids": ["source-a"], **extra}


def byte_size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8"))


class SkillFilterTests(unittest.TestCase):
    def test_analysis_prioritizes_explicit_and_relevant_without_four_skill_cap(self):
        selected = select_active_skills(["etf-analysis", "stock-liquidity"], stage="discover",
            evidence_tools=["get_sector", "get_estimates", "get_financials"],
            current=["idea-generation", "market-news-analyst", "industry-map"])
        self.assertEqual(selected[:4], ["etf-analysis", "stock-liquidity", "company-valuation", "estimate-analysis"])
        self.assertGreater(len(selected), 4)
        self.assertIn("industry-map", selected)
        self.assertIn("idea-generation", selected)

    def test_final_uses_candidate_tools_not_entire_analysis_history(self):
        selected = select_active_skills(["stock-correlation"], stage="compare",
            current=["stock-liquidity", "company-valuation"],
            evidence_tools=["get_financials", "get_estimates"], candidate_tools=["get_fund_data"])
        self.assertEqual(selected, [*CONCLUSION_CORE, "etf-analysis", "stock-correlation"])
        self.assertNotIn("company-valuation", selected)
        self.assertNotIn("estimate-analysis", selected)
        self.assertNotIn("stock-liquidity", selected)
        with self.assertRaisesRegex(ValueError, "investment_filter_unknown_skill"):
            select_active_skills([], stage="compare", current=["buffett-investment-framework"])

    def test_final_has_no_twelve_skill_cap(self):
        requested = list(CORE_SKILLS + OPTIONAL_SKILLS)
        selected = select_active_skills(requested, stage="compare",
            candidate_tools=["get_news", "get_estimates", "get_company_info", "get_fund_data", "get_industry"])
        self.assertEqual(set(selected), set(requested))
        self.assertGreater(len(selected), 12)
        self.assertEqual(selected[:4], list(CONCLUSION_CORE))
        self.assertEqual(len(selected), len(set(selected)))

    def test_unknown_skills_and_stage_are_rejected(self):
        for kwargs in ({"requested": ["invented"], "stage": "discover"},
                       {"requested": [], "stage": "unknown"},
                       {"requested": [], "stage": "compare", "current": ["invented"]}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                select_active_skills(**kwargs)

    def test_inputs_are_not_mutated(self):
        requested, current = ["estimate-analysis"], ["idea-generation"]
        select_active_skills(requested, stage="discover", current=current)
        self.assertEqual(requested, ["estimate-analysis"])
        self.assertEqual(current, ["idea-generation"])


class MemoryFilterTests(unittest.TestCase):
    def test_bilingual_query_excludes_clearly_unrelated_text(self):
        rows = [memory("K1", "Inventory accounting and warehouse logistics."),
                memory("K2", "Cash flow must be checked against earnings and reinvestment."),
                memory("K3", "Technical chart shapes and intraday volume.")]
        selected = select_active_memories("現金流與盈利", rows)
        self.assertEqual([r["id"] for r in selected], ["K2"])

    def test_useful_passages_can_exceed_three_records_and_eight_hundred_chars(self):
        text = " ".join(f"Earnings expectations in scenario {i} require separate evidence." for i in range(35))
        rows = [memory("K" + str(i), text) for i in range(8)]
        original = deepcopy(rows)
        selected = select_active_memories("earnings expectations", rows)
        self.assertEqual(len(selected), 8)
        self.assertTrue(all(len(r["text"]) > 800 and not r["excerpt_truncated"] for r in selected))
        self.assertTrue(all(r["revision"] == 3 and r["source_ids"] == ["source-a"] for r in selected))
        selected[0]["source_ids"].append("changed-copy")
        self.assertEqual(rows, original)

    def test_automatic_passage_does_not_fill_spare_capacity_with_unrelated_tail(self):
        claim = "Earnings expectations require corroborating evidence."
        caveat = "However, the relationship does not establish causation."
        text = "Unrelated warehouse background. " * 150 + claim + " " + caveat + "\n\n" + "Garden design details. " * 300
        row = memory("K1", text)
        for budget in (None, 100000):
            with self.subTest(budget=budget):
                selected = select_active_memories("earnings expectations", [row], max_bytes=budget)[0]
                self.assertEqual(selected["text"], claim + " " + caveat)
                self.assertEqual(selected["offset"], text.index(claim))
                self.assertEqual(selected["total_chars"], len(text))
                self.assertTrue(selected["excerpt_truncated"])
        self.assertEqual(row["text"], text)

    def test_explicit_detail_can_retain_long_full_source_without_fixed_cap(self):
        text = "Earnings expectations require corroborating evidence. " + "Detailed source analysis. " * 200
        row = memory("K1", text)
        selected = select_active_memories("earnings expectations", [row], preferred_ids=["K1"])[0]
        self.assertEqual(selected["text"], text)
        self.assertEqual(selected["offset"], 0)
        self.assertFalse(selected["excerpt_truncated"])

    def test_ranked_semantic_passage_survives_literal_keyword_competitor(self):
        semantic = memory("K1", "Higher orders fail to translate into durable owner returns.",
            offset=2300, total_chars=9000, excerpt_truncated=True, retrieval_rank=1,
            retrieval_match={"semantic_score": .91, "bm25_score": 0})
        literal = memory("K2", "Earnings cash flow earnings cash flow earnings cash flow.",
            retrieval_rank=2, retrieval_match={"semantic_score": .3, "bm25_score": 10})
        selected = select_active_memories("earnings cash flow", [literal, semantic])
        self.assertEqual([r["id"] for r in selected], ["K1", "K2"])
        self.assertEqual(selected[0]["text"], semantic["text"])
        self.assertEqual(selected[0]["offset"], 2300)
        self.assertEqual(selected[0]["total_chars"], 9000)

    def test_semantic_passage_without_literal_anchor_is_not_replaced_by_prefix(self):
        text = "A historical episode. " + "Orders increased while the supplier's margins fell. " * 12
        row = memory("K1", text, retrieval_rank=1, retrieval_match={"semantic_score": .91},
            offset=2300, total_chars=9000, excerpt_truncated=True)
        selected = select_active_memories("zzzz_novel_question", [row], max_bytes=500)
        self.assertEqual(selected, [])
        full = select_active_memories("zzzz_novel_question", [row])[0]
        self.assertEqual(full["text"], text)
        self.assertEqual(full["offset"], 2300)

    def test_qualification_is_not_silently_dropped_to_fit_a_claim(self):
        claim = "Earnings expectations require evidence."
        caveat = "However, this does not apply when the producer cannot capture the additional demand."
        row = memory("K1", claim + " " + caveat + " Unrelated garden details." * 100)
        useful = select_active_memories("earnings expectations", [row])[0]
        self.assertIn(caveat, useful["text"])
        self.assertEqual(select_active_memories("earnings expectations", [row],
            max_bytes=byte_size([useful]) - 10), [])

    def test_repeated_relevant_sentences_are_not_all_auto_reinjected(self):
        sentence = "Earnings expectations require corroborating evidence."
        selected = select_active_memories("earnings expectations", [memory("K1", (sentence + " ") * 100)])[0]
        self.assertEqual(selected["text"], sentence)
        self.assertTrue(selected["excerpt_truncated"])

    def test_applicability_condition_before_relevant_claim_is_preserved(self):
        condition = "Only when margins and industry structure are stable."
        claim = "Earnings expectations can justify additional capacity."
        text = "Unrelated garden background. " * 40 + condition + " " + claim + " Unrelated boilerplate." * 50
        selected = select_active_memories("earnings expectations", [memory("K1", text)])[0]
        self.assertEqual(selected["text"], condition + " " + claim)

    def test_full_text_is_retained_when_exact_byte_budget_fits(self):
        rows = [memory("K1", "信用利差需要核對週期。" * 100), memory("K2", "Credit spreads can reverse." * 70)]
        full = select_active_memories("信用利差", rows)
        selected = select_active_memories("信用利差", rows, max_bytes=byte_size(full))
        self.assertEqual(selected, full)

    def test_unicode_and_escaping_respect_serialized_byte_budget(self):
        rows = [memory("K" + str(i), ('現金流與盈利："核對"\\路徑\n' * 200)) for i in range(5)]
        for budget in (0, 1, 100, 700, 1400, 3500, 10000):
            with self.subTest(budget=budget):
                selected = select_active_memories("現金流 盈利", rows, max_bytes=budget)
                if budget >= 2:
                    self.assertLessEqual(byte_size(selected), budget)
                else:
                    self.assertEqual(selected, [])
                for record in selected:
                    original = next(r for r in rows if r["id"] == record["id"])
                    self.assertIn(record["text"], original["text"])
                    self.assertEqual(record["total_chars"], len(original["text"]))

    def test_relevant_counterexample_is_early_and_survives_capacity_pressure(self):
        rows = [memory("K1", "Cash flow earnings working capital and cash conversion. " * 90),
                memory("K2", "Cash flow earnings cash conversion and reinvestment. " * 90),
                memory("K3", "Cash flow can be misleading when receivables are sold. " * 90, role="counterexamples"),
                memory("K4", "Candle patterns failed.", role="counterexamples")]
        selected = select_active_memories("cash flow earnings", rows, max_bytes=1000)
        self.assertIn("K3", {r["id"] for r in selected})
        self.assertNotIn("K4", {r["id"] for r in selected})
        self.assertLessEqual([r["id"] for r in selected].index("K3"), 1)
        self.assertGreater(len(selected[0]["text"]), 1)
        self.assertLessEqual(byte_size(selected), 1000)

    def test_explicit_preference_is_first_without_dropping_relevant_counterexample(self):
        rows = [memory("K1", "Cash flow earnings matter. " * 80),
                memory("K2", "A selected historical episode. " * 80),
                memory("K3", "Cash flow may temporarily improve by selling assets. " * 80, role="counterexamples")]
        selected = select_active_memories("cash flow", rows, preferred_ids=["K2"], max_bytes=1000)
        self.assertEqual(selected[0]["id"], "K2")
        self.assertIn("K3", {r["id"] for r in selected})

    def test_query_relevant_tail_and_adjacent_caveat_survive_pressure(self):
        caveat = "Credit spreads require same-cycle verification; this correlation does not establish causation."
        original = "Unrelated background. " * 150 + caveat
        rows = [memory("K1", original)]
        selected = select_active_memories("信用利差", rows, max_bytes=550)
        self.assertIn(caveat, selected[0]["text"])
        self.assertIn(selected[0]["text"], original)
        self.assertTrue(selected[0]["excerpt_truncated"])
        self.assertEqual(selected[0]["total_chars"], len(original))
        self.assertEqual(rows[0]["text"], original)

    def test_explicit_page_retains_whole_length_and_offset_when_reexcerpted(self):
        page = "Background. " * 40 + "Credit spreads require comparable cycles." + " Tail." * 40
        row = memory("K1", page, offset=1400, total_chars=9000, excerpt_truncated=True)
        full = select_active_memories("credit spreads", [row], preferred_ids=["K1"])[0]
        self.assertEqual(full["offset"], 1400)
        self.assertEqual(full["total_chars"], 9000)
        self.assertEqual(full["text"], page)
        selected = select_active_memories("credit spreads", [row], preferred_ids=["K1"], max_bytes=500)[0]
        self.assertEqual(selected["offset"], 1400 + page.find(selected["text"]))
        self.assertEqual(selected["total_chars"], 9000)
        self.assertTrue(selected["excerpt_truncated"])
        self.assertIn("Credit spreads require comparable cycles.", selected["text"])

    def test_no_lexical_hits_preserves_upstream_order_for_semantic_results(self):
        rows = [memory("K9", "A distinctive archived experience."), memory("K2", "An alternative archived experience.")]
        selected = select_active_memories("zzzz_novel_question", rows)
        self.assertEqual([r["id"] for r in selected], ["K9", "K2"])

    def test_valid_upstream_rank_and_semantic_score_are_respected(self):
        rows = [memory("K1", "Unrelated literal vocabulary.", retrieval_rank=2),
                memory("K2", "Different literal vocabulary.", retrieval_rank=1)]
        self.assertEqual(select_active_memories("zzzz_novel_question", rows)[0]["id"], "K2")
        rows = [memory("K1", "Unrelated literal vocabulary.", retrieval_match={"semantic_score": .2}),
                memory("K2", "Different literal vocabulary.", retrieval_match={"semantic_score": .8}),
                memory("K3", "No supplied similarity.")]
        selected = select_active_memories("zzzz_novel_question", rows)
        self.assertEqual([r["id"] for r in selected], ["K2", "K1"])

    def test_blank_and_duplicate_records_do_not_consume_context(self):
        rows = [memory("K1", ""), memory("K2", "Earnings checks."), memory("K2", "Duplicate copy.")]
        self.assertEqual([r["id"] for r in select_active_memories("earnings", rows)], ["K2"])
        self.assertEqual(select_active_memories("query", []), [])

    def test_invalid_budgets_records_and_preferences_are_rejected(self):
        for budget in (-1, True, 1.5):
            with self.subTest(budget=budget), self.assertRaises(ValueError):
                select_active_memories("query", [], max_bytes=budget)
        with self.assertRaises(ValueError):
            select_active_memories("query", [{"text": None}])
        with self.assertRaises(ValueError):
            select_active_memories("query", [memory("K1", "text")], preferred_ids=["missing"])

    def test_tight_capacity_defers_lower_ranked_records_instead_of_tiny_fragments(self):
        sentence = "Earnings guidance requires corroborating evidence."
        rows = [memory("K" + str(i), sentence + " Background discussion." * 100) for i in range(15)]
        original = deepcopy(rows)
        selected = select_active_memories("earnings guidance evidence", rows, max_bytes=1100)
        self.assertGreater(len(selected), 0)
        self.assertLess(len(selected), len(rows))
        self.assertLessEqual(byte_size(selected), 1100)
        for row in selected:
            self.assertIn(sentence, row["text"])
            self.assertGreaterEqual(len(row["text"]), len(sentence))
            source = next(item for item in rows if item["id"] == row["id"])
            self.assertEqual(source["text"][row["offset"]:row["offset"] + len(row["text"])], row["text"])
        self.assertEqual(rows, original)

    def test_unpunctuated_unit_that_cannot_fit_is_deferred_for_explicit_page_read(self):
        original = memory("K1", "earnings evidence " + "無標點長段落" * 1000)
        self.assertEqual(select_active_memories("earnings evidence", [original], max_bytes=500), [])
        page = {**original, "text": original["text"][50:130], "offset": 50,
                "total_chars": len(original["text"]), "excerpt_truncated": True}
        selected = select_active_memories("earnings evidence", [page], preferred_ids=["K1"], max_bytes=600)
        self.assertEqual(selected[0]["text"], page["text"])
        self.assertEqual(selected[0]["offset"], 50)
        self.assertEqual(selected[0]["total_chars"], len(original["text"]))


if __name__ == "__main__":
    unittest.main()
