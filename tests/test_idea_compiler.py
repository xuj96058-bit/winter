import unittest
from unittest.mock import patch

from winter_agents.strategy_rules import draft_strategy, validate_spec


class IdeaCompilerTests(unittest.TestCase):
    def setUp(self):
        self.cache = patch("winter_agents.strategy_rules.available_symbols", return_value=["XLE", "NVDA", "SPY"])
        self.cache.start()
        self.addCleanup(self.cache.stop)

    def test_streaks_are_composed_from_consecutive_lagged_comparisons(self):
        result = draft_strategy("回測 XLE，連跌三天後買入，連續兩個交易日上漲賣出")
        self.assertEqual(result["status"], "ready", result["message"])
        self.assertEqual(result["spec"]["entry"]["expr"], "all_true(close < lag(close, 1), 3)")
        self.assertEqual(result["spec"]["exit"]["expr"], "all_true(close > lag(close, 1), 2)")
        self.assertIn(result["spec"]["entry"]["expr"], result["message"])

    def test_compound_volume_breakout_and_legacy_exit(self):
        spec = draft_strategy("回測 NVDA，收市價突破過去20個交易日最高收市價，並且成交量超過過去5日平均量的1.5倍才買入，收市價跌破10日均線就賣出")["spec"]
        self.assertEqual(spec["entry"]["expr"], "close > lag(highest(close, 20), 1) and volume > lag(sma(volume, 5), 1) * 1.5")
        self.assertEqual(spec["exit"], {"kind": "sma_cross", "fast":1, "slow":10, "direction":"below"})

    def test_general_formula_preserves_parentheses_and_inner_commas(self):
        result = draft_strategy("XLE, buy if (close - open) / lag(close, 1) > 0.03 and weekday == 3, "
                                "sell if close < sma(close, 7) or close < open")
        self.assertEqual(result["status"], "ready", result["message"])
        self.assertEqual(result["spec"]["entry"]["expr"], "(close - open) / lag(close, 1) > 0.03 and weekday == 3")
        self.assertEqual(result["spec"]["exit"]["expr"], "close < sma(close, 7) or close < open")
        spy = draft_strategy("XLE, buy if close / spy_close > lag(close / spy_close, 2), sell if close < open")
        self.assertEqual(spy["spec"]["symbol"], "XLE")
        self.assertIn("spy_close", spy["spec"]["entry"]["expr"])

    def test_boolean_precedence_and_relative_window_endpoints(self):
        r = draft_strategy("XLE，星期三且收市價高於開市價或者單日跌幅超過3%時買入，收市價低於前5日最低收市價賣出")
        self.assertEqual(r["status"], "ready", r["message"])
        self.assertEqual(r["spec"]["entry"]["expr"], "weekday == 3 and close > open or (1 - close / lag(close, 1)) * 100 > 3")
        self.assertEqual(r["spec"]["exit"]["expr"], "close < lag(lowest(close, 5), 1)")
        nested = draft_strategy("XLE，每週三且（收市價高於開市價或成交量高於5日均量）買入，星期五賣出")
        self.assertEqual(nested["spec"]["entry"]["expr"], "weekday == 3 and (close > open or volume > sma(volume, 5))")
        pct = draft_strategy("XLE，近10日回報低於-5%買入，近3日回報超過2%賣出")
        self.assertEqual(pct["spec"]["entry"]["expr"], "(close / lag(close, 10) - 1) * 100 < -5")

    def test_clarification_answers_preserve_exit_and_remaining_fragments(self):
        initial = draft_strategy("回測 XLE，收市價創近期新高且放量買入，連漲兩日賣出")
        self.assertEqual(initial["open_questions"][0]["slot"], "lookback")
        refined = draft_strategy("20個交易日", previous=initial)
        self.assertEqual(refined["open_questions"][0]["slot"], "volume")
        further = draft_strategy("前五日", previous=refined)
        self.assertEqual(further["status"], "clarify")
        self.assertIn("之前 5 個交易日", further["message"])
        final = draft_strategy("1.5倍", previous=further)
        self.assertEqual(final["status"], "ready", final["message"])
        self.assertEqual(final["spec"]["entry"]["expr"], "close > lag(highest(close, 20), 1) and volume > lag(sma(volume, 5), 1) * 1.5")
        self.assertEqual(final["spec"]["exit"], initial["partial"]["exit"])
        self.assertEqual(draft_strategy("1.5", previous=further)["spec"], final["spec"])
        unknown = draft_strategy("不確定", previous=refined)
        self.assertEqual(draft_strategy("過去五日平均量的一點五倍", previous=unknown)["spec"], final["spec"])

    def test_unknown_filter_needs_an_explicit_observable_replacement(self):
        previous = draft_strategy("NVDA，收市價高於20日均線且新聞樂觀時買入，連跌3日賣出")
        self.assertEqual(previous["status"], "clarify")
        self.assertIn("新聞樂觀", previous["message"])
        self.assertEqual(previous["open_questions"][0]["slot"], "unavailable_data")
        self.assertIn("日線之外", previous["message"])
        self.assertIsNone(draft_strategy("倉位30%", previous=previous)["spec"])
        changed = draft_strategy("單日漲幅超過1%", previous=previous)
        self.assertEqual(changed["status"], "ready", changed["message"])
        self.assertIn("and", changed["spec"]["entry"]["expr"])
        self.assertIn("sma(close, 20)", changed["spec"]["entry"]["expr"])
        self.assertEqual(changed["spec"]["exit"], previous["partial"]["exit"])

    def test_invalid_formula_blocks_confirmation(self):
        good = draft_strategy("NVDA，連跌3天買入，連漲2日賣出")["spec"]
        for text in ("close > lag(close,-1)", "foo(close) > 4", "__import__('os')"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                validate_spec(dict(good, entry={"kind":"expression", "expr":text}))
            self.assertIsNone(draft_strategy(f"NVDA, buy if {text}, sell if close < open")["spec"])


if __name__ == "__main__":
    unittest.main()
