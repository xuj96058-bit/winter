import unittest
from copy import deepcopy
from unittest.mock import patch

from winter_agents.strategy_rules import (
    describe_condition, draft_strategy, looks_like_custom_strategy, validate_spec,
)


MA = "回測 XLE，5 日均綫上穿 20 日均綫買入，5 日均綫下穿 20 日均綫賣出"
MACD = "回測 NVDA，MACD 底背離買入，MACD 頂背離賣出"
REL = "回測 XLE，每週比較十日回報，跑贏 SPY 超過 5 個百分點買入，否則賣出"


class StrategyRulesTests(unittest.TestCase):
    def setUp(self):
        symbols = patch("winter_agents.strategy_rules.available_symbols", return_value=["SPY", "XLE", "NVDA"])
        symbols.start()
        self.addCleanup(symbols.stop)

    def ready(self, text, **kwargs):
        result = draft_strategy(text, **kwargs)
        self.assertEqual(result["status"], "ready", result["message"])
        return result

    def test_chinese_cross_and_confirmation_content(self):
        result = self.ready(MA)
        spec = result["spec"]
        self.assertEqual(spec["entry"], dict(kind="sma_cross", fast=5, slow=20, direction="above"))
        self.assertEqual(spec["exit"], dict(kind="sma_cross", fast=5, slow=20, direction="below"))
        for phrase in ("XLE", "SMA(5) 上穿 SMA(20)", "SMA(5) 下穿 SMA(20)", "下一交易日開市",
                       "5 基點", "20%", "最早可用日", "確認"):
            self.assertIn(phrase, result["message"])

    def test_common_shorthand_and_reversed_comparison(self):
        for request in ("XLE，雙均綫(5,20)，金叉買入，死叉賣出",
                        "XLE，5/20日雙均線，黃金交叉時買入，死亡交叉時賣出",
                        "XLE，20日均線下穿5日均線買入，20日均線上穿5日均線賣出"):
            with self.subTest(request=request):
                result = self.ready(request)
                self.assertEqual(result["spec"], self.ready(MA)["spec"])

    def test_english_and_price_cross(self):
        result = self.ready("Backtest XLE. Buy when the close crosses above the 20-day SMA "
                            "and sell when it crosses below the 20-day SMA.", output_language="en")
        self.assertEqual(result["spec"]["entry"]["fast"], 1)
        self.assertIn("close crosses above SMA(20)", result["message"])
        self.assertIn("next session open", result["message"])
        self.assertIn("per side", result["message"])
        sample = self.ready("Backtest XLE. Buy when the 5-day SMA crosses above the 20-day SMA "
                            "and sell when it crosses below.", output_language="en")
        self.assertEqual(sample["spec"], self.ready(MA)["spec"])

    def test_macd_and_mixed_families(self):
        for text in (MACD, "NVDA, buy on bullish MACD divergence, sell on bearish MACD divergence"):
            result = self.ready(text)
            self.assertEqual(result["spec"]["entry"], dict(kind="macd_divergence", fast=12, slow=26,
                                                           signal=9, pivot=2, direction="bullish"))
            self.assertIn("柱狀圖", result["message"])
            self.assertIn("左右各 2", result["message"])
        mixed = self.ready("NVDA，MACD(8,21,5) 底背離進場，收市價跌穿20日均線離場，轉折左右各3日")
        self.assertEqual(mixed["spec"]["entry"]["pivot"], 3)
        self.assertEqual(mixed["spec"]["entry"]["slow"], 21)
        self.assertEqual(mixed["spec"]["exit"]["fast"], 1)
        self.assertIn("SMA(20)", describe_condition(mixed["spec"]["exit"], "en"))

    def test_percentage_point_threshold_and_complement(self):
        spec = self.ready(REL)["spec"]
        self.assertEqual(spec["frequency"], "weekly")
        self.assertEqual(spec["entry"], dict(kind="relative_return", benchmark="SPY", lookback=10,
                                             op="gt", threshold_pp=5))
        self.assertEqual(spec["exit"], {**spec["entry"], "op": "lte"})
        inclusive = self.ready(REL.replace("超過", "至少"))["spec"]
        self.assertEqual((inclusive["entry"]["op"], inclusive["exit"]["op"]), ("gte", "lt"))
        negative = self.ready(REL.replace("跑贏", "跑輸"))["spec"]
        self.assertEqual((negative["entry"]["op"], negative["entry"]["threshold_pp"]), ("lt", -5))
        self.assertEqual(draft_strategy(REL.replace("5 個百分點", "5%"))["status"], "clarify")
        self.assertEqual(draft_strategy(REL.replace("超過", ""))["status"], "clarify")
        natural = self.ready("回測 XLE，每週末比較近10個交易日回報率，較 SPY 高出至少5個百分點，才買入，否則賣出")
        self.assertEqual(natural["spec"], inclusive)

    def test_exact_period_allocation_costs(self):
        result = self.ready(MA + "，倉位 37%，佣金 0.04%，滑價 1.5 bps，回測區間 2020-01-01 至 2022-12-31")
        spec = result["spec"]
        self.assertEqual((spec["target_pct"], spec["commission_bps"], spec["slippage_bps"]), (37, 4, 1.5))
        self.assertEqual((spec["start_date"], spec["end_date"]), ("2020-01-01", "2022-12-31"))
        self.assertIn("2020-01-01 至 2022-12-31", result["message"])

    def test_unsupported_constraints_never_ready(self):
        for req in (MA + "，但只在星期三入場", MA.replace("買入", "而且成交量翻倍才買入"),
                    MA.replace("買入", "連續三天買入"), MA + "，另加5%止蝕", MA + "，或基於 RSI 進場",
                    MA + "，MACD(8,21,5)", MA + "，每週三", MA + "，雙均線(11,21)", MA.replace("XLE", "QQQ"),
                    MA.replace("5 日均綫下穿 20 日均綫", "否則"), "NVDA，MACD背離時買入，MACD背離時賣出",
                    MA + "，只用收盤價成交", REL.replace("十日", ""), REL.replace("SPY", "QQQ")):
            with self.subTest(req=req):
                result = draft_strategy(req)
                self.assertEqual(result["status"], "clarify")
                self.assertIsNone(result["spec"])
        invalid = draft_strategy(MA + "，星期三才交易")
        followup = draft_strategy("倉位30%", previous=invalid)
        self.assertIsNone(followup["spec"])
        corrected = self.ready(MA, previous=followup)
        self.assertEqual(corrected["spec"]["target_pct"], 30)

    def test_missing_parts_and_exact_amendments(self):
        incomplete = draft_strategy("5日均線上穿20日均線買入")
        self.assertEqual(incomplete["missing"], ["symbol", "exit"])
        with_symbol = draft_strategy("XLE", previous=incomplete)
        self.assertEqual(with_symbol["missing"], ["exit"])
        baseline = self.ready("下穿20日均線時賣出", previous=with_symbol)
        for request in ("把目標倉位改為 15%。", "請把我的倉位調低到15%。"):
            adjusted = self.ready(request, previous=baseline)
            self.assertEqual(adjusted["spec"], {**baseline["spec"], "target_pct": 15})
        exit_only = self.ready("請把賣出條件改為收市價下穿20日線", previous=baseline)
        self.assertEqual(exit_only["spec"]["exit"]["fast"], 1)
        self.assertEqual(exit_only["spec"]["entry"], baseline["spec"]["entry"])
        correction = self.ready("改成 9/23 日", previous=baseline)
        self.assertEqual(correction["spec"]["entry"]["fast"], 9)
        self.assertEqual(correction["spec"]["exit"]["slow"], 23)
        new_exit = self.ready("賣出條件改成 MACD 頂背離", previous=correction)
        self.assertEqual(new_exit["spec"]["entry"], correction["spec"]["entry"])
        self.assertEqual(new_exit["spec"]["exit"]["kind"], "macd_divergence")
        self.assertEqual(baseline["spec"]["entry"]["fast"], 5)
        unmatched = draft_strategy("買入條件改成收市價上穿30日線，轉折左右各9日", previous=new_exit)
        self.assertIsNone(unmatched["spec"])
        rel_edit = self.ready("比較20日回報", previous=self.ready(REL))
        self.assertEqual(rel_edit["spec"]["exit"]["lookback"], 20)
        entry_only = self.ready("買入條件改成近30日回報跑贏SPY超過3個百分點", previous=rel_edit)
        self.assertEqual(entry_only["spec"]["entry"]["lookback"], 30)
        self.assertEqual(entry_only["spec"]["exit"], rel_edit["spec"]["exit"])
        invalid_size = draft_strategy("倉位 150%", previous=baseline)
        self.assertEqual(invalid_size["status"], "clarify")
        self.assertEqual(self.ready("倉位 15%", previous=invalid_size)["spec"]["target_pct"], 15)

    def test_validator_rejects_noncanonical_or_inapplicable_values(self):
        spec = self.ready(MA)["spec"]
        with self.assertRaises(ValueError):
            validate_spec({**spec, "sell_if_wednesday": True})
        for key, value in (("target_pct", True), ("commission_bps", float("nan")), ("symbol", "QQQ"),
                           ("start_date", "2026-02-31"), ("frequency", "monthly")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_spec({**spec, key: value})
        mutated = deepcopy(spec)
        mutated["entry"]["slow"] = 4
        with self.assertRaises(ValueError):
            validate_spec(mutated)
        with self.assertRaises(ValueError):
            validate_spec({**self.ready(REL)["spec"], "symbol": "SPY"})

    def test_custom_intent(self):
        for phrase in (MA, MACD, REL, "如果 RSI 低於30就買入", "下跌5%才買進"):
            self.assertTrue(looks_like_custom_strategy(phrase), phrase)
        self.assertFalse(looks_like_custom_strategy("風控部有哪些職責？"))
        self.assertFalse(looks_like_custom_strategy("解釋一下 MACD 策略為什麼在震盪市容易失效"))


if __name__ == "__main__":
    unittest.main()
