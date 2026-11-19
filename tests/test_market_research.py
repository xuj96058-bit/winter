import unittest
from unittest.mock import patch

from winter_agents import a1, market_research as market


def observation(symbol, label, change, kind="sector"):
    return {"id": "W-" + symbol, "symbol": symbol, "label": label, "change": change, "change_unit": "%",
            "kind": "market", "asset_class": kind, "start_date": "2026-11-06", "end_date": "2026-11-13",
            "source_url": "https://example.org/" + symbol}


def update(symbol, delta, end="2026-11-18"):
    return {"id": "D-" + symbol, "title": symbol, "symbol": symbol, "change": delta,
            "start_date": "2026-11-13", "date": end, "unit": "%", "start": 100, "end": 100 + delta,
            "url": "https://example.org/" + symbol, "captured_at": "2026-11-19T00:00:00Z"}


class MarketResearchTests(unittest.TestCase):
    def setUp(self):
        self.week = {"id": "test-edition", "week_end": "2026-11-13", "title": "跨市場研究",
                     "summary": "股市與盈利覆核",
                     "evidence": [observation("SPY", "美股基準", 1, "equity"), observation("XLV", "醫療", 3),
                                  observation("XLF", "金融", -1), observation("^HSI", "恒生指數", .5, "equity")],
                     "opportunities": [{"symbol": "XLV", "benchmark": "SPY", "title": "測試醫療盈利",
                                        "thesis": "醫療盈利能否支撐折價", "pricing": "估值折讓",
                                        "catalyst": "等下一次盈利更新", "invalidation": "若盈利轉差撤回。",
                                        "evidence_ids": ["W-XLV", "W-SPY"]}]}

    def answer(self, question, recent, day="2026-11-19"):
        with patch.object(market, "_edition", return_value=self.week), patch.object(market, "_updates", return_value=recent):
            return a1.run_report({"question": question, "as_of": day}, lambda *_: None)

    def test_original_broad_question_checks_the_actual_candidate_against_its_benchmark(self):
        result = self.answer("你最近有什麼投資方向", {s: update(s, n) for s, n in [("XLV", -3), ("SPY", -1), ("XLF", 2)]})
        self.assertEqual(result["source_mode"], "market_outlook")
        self.assertIn("XLV", result["summary"])
        self.assertIn("落後 2.00 個百分點", result["summary"])
        self.assertIn("暫緩", result["summary"])
        self.assertIn("若盈利轉差撤回", result["markdown"])
        self.assertIn("D-XLV", result["evidence_ids"])
        self.assertIn("W-XLV", result["evidence_ids"])
        self.assertEqual(result["market_data_through"], "2026-11-18")

    def test_mismatched_or_missing_updates_cannot_confirm_a_thesis(self):
        mismatched = self.answer("market outlook", {"SPY": update("SPY", -1), "XLV": update("XLV", 3, "2026-11-17")})
        self.assertNotIn("領先 4.00", mismatched["summary"])
        frozen = self.answer("有哪些投资机会？", {}, "2026-11-18")
        self.assertIn("2026-11-13", frozen["summary"])
        self.assertEqual(frozen["market_data_through"], self.week["week_end"])
        self.assertFalse(any(k.startswith("D-") for k in frozen["evidence_ids"]))

    def test_regional_question_does_not_turn_an_american_sector_into_a_local_idea(self):
        result = self.answer("港股最近有什麼投資方向？", {"^HSI": update("^HSI", 1.25)})
        self.assertIn("+1.25%", result["summary"])
        self.assertNotIn("XLV", result["markdown"])
        self.assertNotIn("W-XLV", result["evidence_ids"])

    def test_named_week_is_processed_by_the_existing_archive_route(self):
        with patch.object(market, "run_market_research") as outlook, patch.object(a1, "list_editions", return_value=[]):
            with self.assertRaisesRegex(ValueError, "週報"):
                a1.run_report({"question": "用封存週報分析近期投資方向", "as_of": "2026-11-18"}, lambda *_: None)
            outlook.assert_not_called()

