"""No external data, provider calls, or broker access."""
from copy import deepcopy
import unittest
from unittest.mock import patch

from winter_agents.rule_expression import canonical_expression, evaluate_expression, required_fields
from winter_agents.strategy_instructions import compile_request, extract_settings, wants_compiler
from winter_agents.strategy_rules import draft_strategy


MA = "回測 XLE，5 日均線上穿 20 日均線買入，5 日均線下穿 20 日均線賣出"
RSI = "回測 AAPL，RSI(14) 低於 30 買入，高於 70 賣出，基準 QQQ"
DOCUMENT = """XLE
Buy when the 5-day SMA crosses above the 20-day SMA
Sell when the 5-day SMA crosses below the 20-day SMA
Stop loss 5%
Take profit 10%
Allocation 60%"""


class InstructionTests(unittest.TestCase):
    def setUp(self):
        tickers = patch("winter_agents.strategy_rules.available_symbols", return_value=["SPY", "QQQ", "AAPL", "XLE"])
        tickers.start()
        self.addCleanup(tickers.stop)

    def ready(self, text, **kwargs):
        result = compile_request(text, **kwargs)
        self.assertEqual(result["status"], "ready", result["message"])
        self.assertIsNotNone(result["spec"])
        return result

    def paused(self, text, **kwargs):
        result = compile_request(text, **kwargs)
        self.assertIsNone(result["spec"], text)
        self.assertEqual(result["status"], "clarify", text)
        self.assertTrue(result["message"])
        return result

    def test_legacy_and_requested_parameter_example(self):
        self.assertEqual(self.ready(MA)["spec"], draft_strategy(MA)["spec"])
        draft = self.ready(MA + "，倉位 50%，佣金 0.04%，滑價 2 bps，回測區間 2026-02-02 至 2026-10-30，"
                           "初始資金 50,000 美元，止蝕 5%，止盈 12%")
        self.assertEqual(draft["spec"], dict(draft_strategy(MA)["spec"], target_pct=50, commission_bps=4,
                         slippage_bps=2, start_date="2026-02-02", end_date="2026-10-30", initial_cash=50000,
                         stop_loss_pct=5, take_profit_pct=12))
        for expected in ("50,000", "止蝕 5%", "止盈 12%", "2026-10-30"):
            self.assertIn(expected, draft["message"])

    def test_rsi_elliptical_exit_benchmark_and_revision(self):
        result = self.ready(RSI)
        spec = result["spec"]
        self.assertEqual(spec["symbol"], "AAPL")
        self.assertEqual(spec["benchmark"], "QQQ")
        self.assertEqual(spec["entry"]["expr"], "rsi(close, 14) < 30")
        self.assertEqual(spec["exit"]["expr"], "rsi(close, 14) > 70")
        untouched = deepcopy(result)
        amended = self.ready("止蝕改為 3%，倉位改為 60%", previous=result)
        self.assertEqual(amended["spec"], dict(spec, stop_loss_pct=3, target_pct=60))
        self.assertEqual(result, untouched)
        amended = self.ready("初始資金 10 萬美元，止盈 13%，追蹤止損 5%，最多持有 12 個交易日，"
                             "2020 至 2025，樣本外從 2024-01-01 開始", previous=amended)
        self.assertEqual(amended["spec"], dict(spec, stop_loss_pct=3, target_pct=60, initial_cash=100000,
                         take_profit_pct=13, trailing_stop_pct=5, max_holding_days=12, start_date="2020-01-01",
                         end_date="2025-12-31", split_date="2024-01-01"))

    def test_document_defaults_and_overrides(self):
        draft = self.ready("請根據這份 PDF 生成策略並回測，基準 QQQ，倉位 35%，止蝕 3%，初始資金 US$20,000",
                           source_text=DOCUMENT)
        self.assertEqual(draft["spec"], dict(draft_strategy(MA)["spec"], benchmark="QQQ", target_pct=35,
                         stop_loss_pct=3, take_profit_pct=10, initial_cash=20000))
        changed = self.ready("止蝕改成 2%，佣金 0.04%", source_text=DOCUMENT, previous=draft)
        self.assertEqual(changed["spec"], dict(draft["spec"], stop_loss_pct=2, commission_bps=4))
        zh = "XLE\n買入 RSI(7) 低於 20\n止蝕 5%\n賣出 RSI(7) 高於 80\n止盈 10%"
        draft = self.ready("Please build a strategy and backtest the attached PDF, allocation 50%",
                           source_text=zh, output_language="en")
        self.assertIn("Wilder RSI", draft["message"])
        self.assertEqual(draft["spec"]["exit"]["expr"], "rsi(close, 7) > 80")
        self.assertEqual(draft["spec"]["target_pct"], 50)

    def test_unresolved_document_rules_cannot_be_dropped_by_plain_run_or_followup(self):
        for condition in ("只在星期五入場", "若公司未發佈財報則不開倉", "止損 7%",
                          "Buy only if earnings improve", "Use 30-minute bars", "Buy if RSI(7) < 25"):
            with self.subTest(condition=condition):
                blocked = self.paused("請根據這份 PDF 生成策略並回測", source_text=DOCUMENT + "\n" + condition)
                self.paused("改用倉位 30%", previous=blocked)
        no_symbol = self.paused("幫我回測附件", source_text=DOCUMENT.removeprefix("XLE\n"))
        self.assertIn("symbol", no_symbol["missing"])
        self.assertEqual(self.ready("AAPL", previous=no_symbol)["spec"]["symbol"], "AAPL")

    def test_draft_only_directives_and_polite_prefixes_are_not_signals(self):
        for text in ("請幫我" + RSI, "幫我" + RSI, "幫我用" + RSI[3:], "只要草稿，" + RSI,
                     RSI + "，只要草案，不要回測", "請根據以下文字生成策略並回測：" + RSI):
            with self.subTest(text=text):
                self.assertEqual(self.ready(text)["spec"], self.ready(RSI)["spec"])
        for text in ("請幫我用這份 PDF 生成策略，只要草稿", "幫我回測 PDF 中的策略", "Only a draft from this PDF"):
            self.assertEqual(self.ready(text, source_text=DOCUMENT)["spec"]["symbol"], "XLE")

    def test_breakout_uses_prior_prices_only(self):
        first = self.ready("XLE，突破過去20日最高價且成交量高於前5日平均成交量的1.5倍買入，"
                           "收市價跌破10日均線賣出，止盈 3%")["spec"]
        self.assertEqual(first["entry"]["expr"], "close > lag(highest(high, 20), 1) and volume > lag(sma(volume, 5), 1) * 1.5")
        second = self.ready("XLE. Buy when the close breaks above the previous 20-day high. "
                            "Sell when the price breaks below the 10-day low.")["spec"]
        self.assertEqual(second["entry"]["expr"], "close > lag(highest(high, 20), 1)")
        self.assertEqual(second["exit"]["expr"], "close < lag(lowest(low, 10), 1)")

    def test_risk_only_exit_never_fabricates_an_indicator(self):
        draft = self.ready("XLE，突破20日新高買入，止蝕 5% 或止盈 12%，最多持有 20 日")["spec"]
        self.assertEqual(draft["exit"], {"kind": "risk_only"})
        self.assertEqual(draft["max_holding_days"], 20)
        self.paused("XLE，突破20日新高買入")
        self.paused("XLE，突破20日新高買入，既要止損 3% 且需財報悲觀才賣出")

    def test_english_ema_and_rsi_crossovers(self):
        draft = self.ready("Backtest XLE. Buy when the 5-day EMA crosses above the 20-day EMA and sell when "
                           "the 5-day EMA crosses below the 20-day EMA. Initial cash USD 50000, trailing stop 3%, "
                           "hold for 15 days, benchmark SPY, slippage 2 bps, commission 0.04%", output_language="en")
        self.assertEqual(draft["spec"]["entry"]["expr"], "cross_above(ema(close, 5), ema(close, 20))")
        self.assertEqual(draft["spec"]["exit"]["expr"], "cross_below(ema(close, 5), ema(close, 20))")
        self.assertIn("Trailing stop 3%", draft["message"])
        rsi = self.ready("Buy XLE when RSI(14) falls below 30 and sell when RSI(14) rises above 70")["spec"]
        self.assertEqual(rsi["entry"]["expr"], "cross_below(rsi(close, 14), 30)")
        self.assertEqual(rsi["exit"]["expr"], "cross_above(rsi(close, 14), 70)")

    def test_multiple_parameters_and_unavailable_data_never_ready(self):
        for extra in ("止損 5%，止蝕 10%", "基準 SPY，基準 QQQ", "滑價 1 bps，滑價 2 bps", "初始資金 5000 港元",
                      "止蝕 0%", "樣本外 2025-02-30", "只在週五入場", "收盤時立即成交", "最大持有 0 天",
                      "2023 至 2024，樣本外從 2026-01-01 起", "基準 XYZ", "成交量突然放大時才入場"):
            with self.subTest(extra=extra):
                self.paused(MA + "，" + extra)
        self.paused("XLE，RSI(300) 低於 30 買入，RSI(300) 高於 70 賣出")
        self.paused("XLE，RSI(14) 低於 30 且出現利好新聞買入，高於 70 賣出")

    def test_settings_leave_unlabelled_factor_weights_and_frequency(self):
        rest, fields, errors = extract_settings("20 日動能 60%、低波動 40%，每月調倉，倉位 65%，佣金 0.04%，滑價 2 bps，"
                                                "初始資金 50,000 美元，止盈 10%，止損 5%，基準 QQQ，樣本外從 2024-01-01 開始，"
                                                "2020-01-01 至 2025-12-31")
        self.assertFalse(errors)
        self.assertIn("20 日動能 60%、低波動 40%", rest)
        self.assertIn("每月調倉", rest)
        self.assertEqual(fields, dict(target_pct=65, commission_bps=4, slippage_bps=2, initial_cash=50000,
                         take_profit_pct=10, stop_loss_pct=5, benchmark="QQQ", split_date="2024-01-01",
                         start_date="2020-01-01", end_date="2025-12-31"))
        self.assertEqual(extract_settings("20 日動能 60%、低波動 40%")[1], {})
        self.assertTrue(extract_settings("止蝕 5%，止損 8%")[2])

    def test_selective_detection(self):
        for query in (MA, RSI, "止蝕改為 3%", "XLE，突破20日新高買入，跌破10日新低賣出",
                      "Buy AAPL if RSI(14) < 30, exit if RSI(14) > 70"):
            self.assertTrue(wants_compiler(query), query)
        for other in ("explain RSI", "請介紹均線策略", "今日天氣如何", "What is a stop loss?"):
            self.assertFalse(wants_compiler(other))

    def test_common_words_and_indicator_names_are_not_extra_instruments(self):
        names = "AAPL QQQ SPY A IT ON OR MA SMA RSI LOW HIGH CLOSE OPEN".split()
        with patch("winter_agents.strategy_rules.available_symbols", return_value=names):
            heading = "Backtest AAPL using a moving average crossover"
            unfinished = self.paused(heading)
            self.assertEqual(unfinished["partial"]["symbol"], "AAPL")
            self.assertEqual(unfinished["missing"], ["entry", "exit"])
            draft = self.ready(heading + ". Buy when the 5-day SMA crosses above the 20-day SMA "
                               "and sell when it crosses below the 20-day SMA.")
            self.assertEqual(draft["spec"]["symbol"], "AAPL")
            self.assertEqual(draft["spec"]["exit"]["slow"], 20)
            explicit = self.ready("US.MA，MA(5) 上穿 MA(20) 買入，MA(5) 下穿 MA(20) 賣出")
            self.assertEqual(explicit["spec"]["symbol"], "MA")
            self.assertEqual(self.ready("LOW，突破20日新高買入，跌破10日新低賣出")["spec"]["symbol"], "LOW")
            formula = self.ready("Backtest AAPL. Buy when close > high or close > open. "
                                 "Sell when close < lag(lowest(low, 20), 1).")
            self.assertIn("lowest(low, 20)", formula["spec"]["exit"]["expr"])
            self.paused("Backtest AAPL and QQQ, buy when RSI(14) < 30, sell when RSI(14) > 70")


class SmoothedIndicators(unittest.TestCase):
    def test_seed_wilder_recursion_and_prefix_invariance(self):
        days = [f"2026-02-{n:02}" for n in range(1, 8)]
        prices = [10, 12, 11, 13, 12, 14, 13]
        formula = "rsi(close, 3) >= 0 and ema(close, 3) > 0"
        warmup, hits = evaluate_expression(formula, days, {"close": prices})
        self.assertEqual(warmup, 3)
        self.assertEqual(list(hits), days[3:])
        self.assertEqual(hits[days[3]]["operands"]["rsi(close, 3)"], 80)
        self.assertAlmostEqual(hits[days[4]]["operands"]["rsi(close, 3)"], 100 * 8 / 13)
        self.assertEqual(hits[days[3]]["operands"]["ema(close, 3)"], 12)
        for n in range(len(days) + 1):
            _, early = evaluate_expression(formula, days[:n], {"close": prices[:n]})
            self.assertEqual(early, {d: hit for d, hit in hits.items() if d in days[:n]})

    def test_flat_positive_negative_edges_and_bounded_language(self):
        for prices, result in (([1, 1, 1], 50), ([3, 2, 1], 0), ([1, 2, 3], 100)):
            _, hits = evaluate_expression(f"rsi(close, 2) == {result}", ["a","b","c"], {"close": prices})
            self.assertEqual(list(hits), ["c"])
        self.assertEqual(required_fields("ema(high, 7) > rsi(low, 4)"), {"high", "low"})
        for text in ("rsi(close, 0) > 0", "rsi(close, 253) > 0", "ema(close, -1) > 0",
                     "rsi(close, 2.5) > 0", "ema(close > 1, 5) > 0", "rsi(close, 1, 2) > 0"):
            with self.assertRaises(ValueError):
                canonical_expression(text)
