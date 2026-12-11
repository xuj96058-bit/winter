"""Synthetic exact-quote and cross-language excerpt tests; no database or API."""
import itertools
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from early_winter.workbench.knowledge_excerpt import select_excerpt
from early_winter.workbench.knowledge_retrieval import rank_documents


class KnowledgeExcerptTests(unittest.TestCase):
    def assert_exact(self, text, terms, limit, expected):
        excerpt, truncated = select_excerpt(text, terms, limit)
        self.assertEqual(truncated, len(text) > limit)
        self.assertLessEqual(len(excerpt), limit)
        self.assertIn(excerpt, text)
        self.assertIn(expected, excerpt)
        return excerpt

    def test_short_text_and_no_match_preserve_original(self):
        self.assertEqual(select_excerpt("原文 ﬃ", ["ffi"], 30), ("原文 ﬃ", False))
        self.assertEqual(select_excerpt("", [], 1), ("", False))
        text = "原文不可改寫。" * 100
        self.assertEqual(select_excerpt(text, ["unrelated"], 37), (text[:37], True))
        self.assertEqual(select_excerpt(text, [], 37), (text[:37], True))

    def test_invalid_character_limits_fail(self):
        for limit in (0, -1, True, 1.5):
            with self.subTest(limit=limit), self.assertRaises(ValueError):
                select_excerpt("original", ["original"], limit)

    def test_cross_language_profile_locates_hyphenated_english_evidence(self):
        text = "背景段落。" * 700 + "Cash‑flow checks require comparable reporting periods." + "尾段。" * 700
        matches, profile = rank_documents("現金流", {1: ("", text, "")})
        self.assertGreater(matches[1]["score"], 0)
        self.assert_exact(text, profile["excerpt_terms"], 180,
                          "Cash‑flow checks require comparable reporting periods.")

    def test_phrase_separators_share_retrieval_matching(self):
        for separator in ("-", "‑", "–", "—", "\n", "\t  "):
            with self.subTest(separator=separator):
                phrase = "credit" + separator + "spreads"
                text = "背景。" * 400 + phrase + " require same-period comparison." + "後段。" * 400
                self.assert_exact(text, ["credit spreads"], 160,
                                  phrase + " require same-period comparison.")

    def test_expanding_and_composing_prefixes_do_not_shift_quote_offsets(self):
        for prefix in ("ﬃ" * 800, "ß" * 800, "e\u0301" * 800, "\u1100\u1161" * 800):
            with self.subTest(prefix=prefix[:4]):
                phrase = "Credit‑spreads require the same reporting period."
                text = prefix + " " + phrase + " 尾段。" * 800
                self.assert_exact(text, ["credit spreads"], 180, phrase)

    def test_normalization_inside_match_preserves_original_spelling(self):
        for phrase, query in (("ＣＲＥＤＩＴ ﬂｏｗ", "credit flow"), ("Straße", "strasse"),
                              ("Cafe\u0301", "café"), ("ｶﾞ", "ガ"), ("\u1100\u1161", "가")):
            with self.subTest(phrase=phrase):
                text = "背景。" * 200 + " " + phrase + " " + "尾段。" * 200
                self.assert_exact(text, [query], 120, phrase)

    def test_dense_late_method_beats_early_generic_mention(self):
        phrase = "Earnings quality compares earnings with cash flow and receivables."
        text = "Earnings were discussed. " + "背景。" * 600 + phrase + "尾段。" * 500
        self.assert_exact(text, ["earnings", "earnings quality", "cash flow", "receivables"], 200, phrase)

    def test_boundary_windows_keep_adjacent_qualifiers(self):
        sentence = "Credit spreads require cycle-by-cycle verification."
        text = "背景。" * 700 + sentence
        excerpt = self.assert_exact(text, ["credit spreads"], 140, sentence)
        self.assertTrue(excerpt.endswith(sentence))
        opening = "Only compare the same cycle: credit spreads need careful verification."
        text = opening + "背景。" * 700
        excerpt = self.assert_exact(text, ["credit spreads"], 140, opening)
        self.assertTrue(excerpt.startswith(opening))

    def test_repeating_one_term_does_not_outvote_distinct_method_terms(self):
        phrase = "Cash flow must be compared with earnings."
        text = "cash " * 500 + "背景。" * 100 + phrase + "尾段。" * 500
        self.assert_exact(text, ["cash", "cash flow", "earnings"], 160, phrase)

    def test_long_phrase_has_more_weight_than_single_generic_word(self):
        phrase = "credit spread decomposition"
        text = "risk " * 100 + "背景。" * 300 + phrase + "尾段。" * 300
        self.assert_exact(text, ["risk", phrase], 120, phrase)

    def test_acronym_boundaries_and_minimal_original_character_limit(self):
        text = "xfcfy " * 300 + " FCF requires reinvestment assumptions. " + "tail " * 300
        self.assert_exact(text, ["fcf"], 100, "FCF requires reinvestment assumptions.")
        self.assertEqual(select_excerpt("before ﬃ after", ["ffi"], 1), ("ﬃ", True))

    def test_terms_are_bounded_even_for_an_unending_iterable(self):
        text = "背景。" * 100 + " credit spreads " + "尾段。" * 100
        self.assert_exact(text, itertools.repeat("credit spreads"), 80, "credit spreads")

    def test_many_repeated_hits_still_find_late_distinct_passage(self):
        phrase = "cash flow earnings receivables"
        text = "cash " * 6000 + phrase + "tail " * 1000
        self.assert_exact(text, ["cash", "cash flow", "earnings", "receivables"], 120, phrase)


if __name__ == "__main__":
    unittest.main()
