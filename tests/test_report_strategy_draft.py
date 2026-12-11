import unittest
from unittest.mock import Mock, patch

from winter_agents.strategy_drafts import prepare
from winter_agents.strategy_model import assist_draft


CONVERT = "把這個投資想法變成一個可以回測的策略"
SOURCE = {"job_id": "report-job", "report_id": "A1-edition", "revision_id": "f" * 64, "as_of": "2025-11-15",
          "symbol": "NVDA", "title": "NVDA 季績", "thesis": "營收增長，但毛利率回落。",
          "evidence": [{"id": "Q1", "title": "季度盈利公告"}]}


class ReportDraftTests(unittest.TestCase):
    def setUp(self):
        patcher = patch("winter_agents.strategy_rules.available_symbols", return_value=["NVDA", "SPY", "XLE"])
        patcher.start()
        self.addCleanup(patcher.stop)

    def draft(self, text, previous=None, *, source=SOURCE, language="zh-Hant", **kwargs):
        routing = {"revision": 1 if not previous else previous["revision"] + 1}
        job = {"id": "draft", "question": text, "as_of": SOURCE["as_of"], "options": {"output_language": language},
               "routing": routing, "report_context": source}
        return prepare(job, previous, **kwargs)

    def test_pointer_only_and_intentional_proxy_selection(self):
        provider = Mock(side_effect=AssertionError("Local question should be sufficient"))
        for phrase in (CONVERT, "依這份研報擬定一個策略", "請把上面的分析轉成交易規則",
                       "Turn this investment idea into a backtestable strategy", "Turn it into a strategy"):
            with self.subTest(phrase=phrase):
                draft = self.draft(phrase, strategy_assistant=provider, api_key="test")
                self.assertEqual((draft["status"], draft["report_basis"]), ("clarify", "pending"))
                self.assertEqual(draft["partial"]["symbol"], "NVDA")
                self.assertIn(SOURCE["thesis"], draft["message"])
                self.assertIn("營收", draft["open_questions"][-1]["prompt"])
                self.assertIsNone(draft["spec"])
        reply = self.draft("use the price proxy", draft, language="en")
        self.assertEqual(reply["open_questions"][-1]["slot"], "report_period")
        bad = self.draft("299", reply)
        self.assertIsNone(bad["spec"])
        review = self.draft("20", bad)
        self.assertEqual(review["report_context"], SOURCE)
        self.assertEqual(review["report_basis"], "price_trend")
        self.assertEqual(review["spec"]["entry"], {"kind": "sma_cross", "fast": 1, "slow": 20, "direction": "above"})
        self.assertEqual(review["spec"]["exit"]["direction"], "below")
        provider.assert_not_called()

    def test_independent_reader_rules_and_incremental_clarification(self):
        entry = "收市價高於前5日最高收市價買入"
        first = self.draft(CONVERT + "，" + entry)
        self.assertEqual(first["status"], "clarify")
        self.assertIn("entry", first["partial"])
        self.assertIsNone(first["spec"])
        review = self.draft("收市價低於前5日最低收市價賣出", first)
        self.assertEqual(review["report_basis"], "reader_rules")
        self.assertEqual(review["spec"]["entry"]["expr"], "close > lag(highest(close, 5), 1)")
        self.assertEqual(review["spec"]["exit"]["expr"], "close < lag(lowest(close, 5), 1)")
        pending = self.draft("只在季報公告後入場", review)
        self.assertIsNone(pending["spec"])
        unchanged = self.draft("倉位 30%", pending)
        self.assertIsNone(unchanged["spec"])
        replaced = self.draft("選價格代理，用30日均線", pending)
        self.assertEqual(replaced["spec"]["entry"]["slow"], 30)

    def test_unavailable_ticker_never_implicitly_substituted(self):
        source = dict(SOURCE, symbol="COST", title="COST 每月銷售", thesis="觀察每月銷售及其估值。")
        first = self.draft(CONVERT, source=source)
        self.assertIn("本機沒有 COST", first["message"])
        self.assertIn("銷售", first["message"])
        second = self.draft("選價格代理，用20日均線", first, source=source)
        self.assertIsNone(second["spec"])
        self.assertEqual(second["partial"]["symbol"], "COST")
        blocked = self.draft("NVDA 收市價上穿20日均線買入，收市價下穿20日均線賣出", second, source=source)
        self.assertIsNone(blocked["spec"])
        self.assertEqual(blocked["partial"]["symbol"], "COST")
        changed = self.draft("改用 NVDA，選價格代理，用20日均線", blocked, source=source)
        self.assertEqual(changed["spec"]["symbol"], "NVDA")
        self.assertEqual(changed["report_context"]["symbol"], "COST")

    def test_signed_report_price_hypothesis_is_reviewable(self):
        source = dict(SOURCE, symbol="XLE", hypothesis={"method": "sector_relative_strength_v1", "symbol": "XLE",
                                                        "lookback_sessions": 10, "benchmark": "SPY"})
        draft = self.draft(CONVERT, source=source)
        self.assertEqual((draft["status"], draft["report_basis"]), ("ready", "report_price"))
        self.assertEqual(draft["spec"]["frequency"], "weekly")
        self.assertEqual(draft["spec"]["entry"]["op"], "gt")
        self.assertEqual(draft["spec"]["exit"]["op"], "lte")

    def test_native_exact_conditions_and_no_partially_applied_fundamental_trigger(self):
        for entry, exit_rule in [("收市價上穿20日均線參與", "下穿就失效"),
                                 ("Buy when the close crosses above its 20-day simple moving average",
                                  "Sell when the close crosses below its 20-day simple moving average")]:
            with self.subTest(entry=entry):
                source = dict(SOURCE, trade_conditions={"entry": entry, "exit": exit_rule})
                draft = self.draft(CONVERT, source=source)
                self.assertEqual((draft["status"], draft["report_basis"]), ("ready", "report_price"))
                self.assertEqual(draft["spec"]["entry"]["slow"], 20)
                self.assertEqual(draft["spec"]["exit"]["direction"], "below")
        partial = dict(SOURCE, trade_conditions={"entry": "收市價上穿20日均線參與", "exit": "收市價下穿20日均線或盈利轉差"})
        held = self.draft(CONVERT, source=partial)
        self.assertIsNone(held["spec"])
        self.assertEqual(held["report_missing_conditions"], ["exit"])
        self.assertIn("或盈利轉差", held["message"])
        self.assertNotIn("exit", held["partial"])
        unchanged = self.draft("倉位 30%", held, source=partial)
        self.assertIsNone(unchanged["spec"])
        changed = self.draft("改為連跌兩天賣出", unchanged, source=partial)
        self.assertEqual(changed["spec"]["entry"]["slow"], 20)
        self.assertEqual(changed["spec"]["target_pct"], 30)

    def test_select_an_idea_without_combining_recommendations(self):
        ideas = [{"instrument": "Nvidia", "symbol": "NVDA", "action": "avoid", "long_compatible": False,
                  "entry": "Wait for margin recovery", "exit": "Material margin decline"},
                 {"instrument": "Energy ETF", "symbol": "XLE", "action": "enter", "long_compatible": True,
                  "entry": "收市價上穿30日均線參與", "exit": "下穿就失效"}]
        source = dict(SOURCE, symbol="", ideas=ideas)
        ask = self.draft(CONVERT, source=source)
        self.assertIsNone(ask["spec"])
        self.assertIn("Energy ETF", ask["message"])
        avoid = self.draft("選第1項", ask, source=source)
        self.assertEqual(avoid["open_questions"][-1]["slot"], "report_direction")
        self.assertIn("Material margin decline", avoid["message"])
        ready = self.draft("選第2項", avoid, source=source)
        self.assertEqual((ready["report_idea"], ready["spec"]["symbol"], ready["spec"]["entry"]["slow"]), (2, "XLE", 30))
        proxy = self.draft("選價格代理，用20日均線", avoid, source=source)
        self.assertEqual((proxy["report_idea"], proxy["report_basis"], proxy["spec"]["symbol"]), (1, "price_trend", "NVDA"))

    def test_bounded_model_context_keeps_reader_and_report_separate(self):
        draft = self.draft(CONVERT)
        question = "選價格代理，用當日高低價區間的位置判斷買賣"
        answer = {"status": "clarify", "question": "收市價須落在當日區間的哪部分才買入和賣出？",
                  "entry": "", "exit": "", "coverage": []}
        with patch("winter_agents.strategy_model._request", return_value=(answer, {})) as provider:
            result = self.draft(question, dict(draft, source_turns=[CONVERT]), api_key="test", strategy_assistant=assist_draft)
        context = provider.call_args.args[0]
        self.assertEqual(context["reader_turns"], [CONVERT, question])
        self.assertEqual(context["source_report"], SOURCE)
        self.assertIsNone(result["spec"])
        self.assertIn(answer["question"], result["message"])

    def test_native_position_size_needs_a_reader_choice(self):
        source = dict(SOURCE, ideas=[{"symbol": "NVDA", "instrument": "Nvidia", "long_compatible": True,
                                      "action": "enter_probe", "size_instruction": "Open only a small probe.",
                                      "entry": "收市價上穿20日均線參與", "exit": "下穿就失效"}])
        ask = self.draft(CONVERT, source=source)
        self.assertIsNone(ask["spec"])
        self.assertIn("small probe", ask["message"])
        answer = self.draft("3.5%", ask, source=source)
        self.assertEqual(answer["spec"]["target_pct"], 3.5)
        self.assertEqual(answer["report_allocation_pct"], 3.5)
