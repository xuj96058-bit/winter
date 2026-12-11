"""No-network strategy navigation and source-aware rendering regression tests."""
import importlib.util
from copy import deepcopy
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))
HAS_UI = all(importlib.util.find_spec(name) is not None for name in ("streamlit", "plotly", "dotenv"))
if HAS_UI:
    import streamlit as st
    from streamlit.testing.v1 import AppTest


def fixture_run(status="completed"):
    return {"run_id": "test-book-candles", "source_id": "source-1", "source_title": "測試匯入筆記",
            "status": status, "created_at": "2026-01-01", "protocol": {"symbol": "US.QQQ"},
            "learning": [{"memory_id": 1, "summary": "反轉形態需要前置趨勢與確認。", "limitations": "仍需測試。",
                          "source_quote": "先確認前置趨勢"}],
            "strategies": [{"id": "candle-1", "name": "測試錘子線", "hypothesis": "研究確認是否改善形態訊號。",
                "strategy": {"pattern": {"name": "hammer", "body_max_ratio": .35, "lower_shadow_min_body": 2,
                              "upper_shadow_max_body": .5}, "trend": {"lookback": 10, "max_return": 0., "required": True},
                    "confirmation": "next_close_above_high", "filters": {"volume_ratio_min": 0., "atr_pct_max": 0.},
                    "exit": {"max_holding_sessions": 10, "stop_loss_pct": .05, "take_profit_pct": .1,
                             "bearish_engulfing": True}, "position_fraction": .5},
                "knowledge_links": [{"memory_id": 1, "claim": "形態需放在前置趨勢中理解。", "application": "採用 10 日前置趨勢與下一收盤確認。"}],
                "evaluation": {"metrics": {"total_return": .1, "max_drawdown": -.05, "sharpe": .6, "closed_trades": 8},
                               "baselines": {"buy_and_hold": {"metrics": {"total_return": .2, "max_drawdown": -.15, "sharpe": .8}}},
                               "diagnostics": {"pattern_count": 50, "eligible_pattern_count": 20,
                                               "entry_signal_count": 12, "executed_entry_count": 8}}}]}


@unittest.skipUnless(HAS_UI, "Optional workbench dependencies are not installed")
class StrategyUITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="strategy-ui-", dir=ROOT / "tests")
        self.addCleanup(self.temp.cleanup)
        self.start_patch(patch.dict(os.environ, {"EARLY_WINTER_WORKBENCH_DB": str(Path(self.temp.name) / "workbench.db"),
            "EARLY_WINTER_KNOWLEDGE_DB": str(Path(self.temp.name) / "knowledge.db"), "OPENAI_API_KEY": "",
            "DEEPSEEK_API_KEY": "", "XAI_API_KEY": "", "ANTHROPIC_API_KEY": "", "GEMINI_API_KEY": "",
            "OPENROUTER_API_KEY": "", "LLM_PROVIDER": "deepseek"}))
        self.start_patch(patch("dotenv.load_dotenv", return_value=False))
        self.network = self.start_patch(patch("early_winter.workbench.chat._post_json", side_effect=AssertionError("No API calls from strategy browsing")))
        self.runs = self.start_patch(patch("early_winter.workbench.strategies_data.book_runs", return_value=[]))
        st.cache_data.clear()
        st.cache_resource.clear()

    def start_patch(self, patcher):
        result = patcher.start()
        self.addCleanup(patcher.stop)
        return result

    def app(self):
        app = AppTest.from_file(str(ROOT / "workbench_app.py"), default_timeout=30)
        app.session_state["workspace"] = "實驗整理"
        app.session_state["library_view"] = "策略"
        app.run()
        self.clean(app)
        return app

    def clean(self, app):
        self.assertFalse(app.exception, [item.message for item in app.exception])
        self.assertFalse(app.error, [item.value for item in app.error])
        self.network.assert_not_called()

    def rendered(self, app):
        return "\n".join(str(row.value) for group in (app.markdown, app.text, app.caption, app.info, app.subheader, app.warning) for row in group)

    def test_v4_gallery_opens_framework_factors_actual_results(self):
        app = self.app()
        self.assertIn("4 個策略", self.rendered(app))
        app.button(key="strategy-open-legacy-v4").click().run()
        self.clean(app)
        text = self.rendered(app)
        for term in ("策略框架", "原策略近期收益", "每段真正使用的候選", "不是直接選股"):
            self.assertIn(term, text)
        self.assertEqual({item.label: item.value for item in app.metric}["累計收益"], "53.25%")
        self.assertTrue(any("候選" in table.value.columns for table in app.dataframe))
        app.button(key="strategy-experiment-runs/stage4-diagnosed-20261025").click().run()
        self.clean(app)
        self.assertEqual(app.session_state["workspace"], "總覽與圖表")

    def test_book_strategy_shows_source_rule_mapping_and_evaluation(self):
        self.runs.return_value = [fixture_run()]
        app = self.app()
        app.button(key="strategy-open-book-test-book-candles-candle-1").click().run()
        self.clean(app)
        text = self.rendered(app)
        for term in ("錘子線", "因子與規則如何使用", "Agent 從書籍學到什麼", "採用 10 日", "從形態到交易"):
            self.assertIn(term, text)
        self.assertEqual({item.label: item.value for item in app.metric}["累計收益"], "10.00%")
        self.assertTrue(any(button.label == "查看整本書的記憶" for button in app.button))

    def test_deleted_source_does_not_render_old_title_claim_or_framework(self):
        self.runs.return_value = [fixture_run(status="deleted")]
        app = self.app()
        self.assertNotIn("測試匯入筆記", self.rendered(app))
        app.button(key="strategy-open-book-test-book-candles-candle-1").click().run()
        self.clean(app)
        text = self.rendered(app)
        self.assertNotIn("測試錘子線", text)
        self.assertNotIn("採用 10 日", text)
        self.assertNotIn("策略框架", text)
        self.assertIn("歷史數值", text)
        self.assertEqual({item.label: item.value for item in app.metric}["累計收益"], "10.00%")

    def test_book_result_button_opens_actual_strategy_detail(self):
        from memory_training.knowledge_store import KnowledgeStore
        store = KnowledgeStore(Path(self.temp.name) / "knowledge.db")
        source = store.import_source("book.txt", "前置下降趨勢中，形態仍需要確認。".encode("utf-8"), "合成研究來源")
        run = fixture_run()
        run["source_id"] = source["id"]
        self.runs.return_value = [run]
        self.start_patch(patch("memory_training.book_research.list_runs", return_value=[run]))
        app = AppTest.from_file(str(ROOT / "workbench_app.py"), default_timeout=30)
        app.session_state["workspace"] = "記憶追溯"
        app.session_state["ew_memory_book_id"] = source["id"]
        app.run()
        self.clean(app)
        app.button(key="ew_book_result_test-book-candles").click().run()
        self.clean(app)
        self.assertEqual(app.session_state["library_view"], "策略")
        self.assertEqual(app.session_state["workspace"], "實驗整理")
        self.assertIn("測試錘子線", self.rendered(app))
        self.assertIn("策略框架", self.rendered(app))

    def test_run_usage_and_actual_cross_round_changes_are_readable(self):
        run = fixture_run()
        run["api_summary"] = {"provider": "openai", "model": "test-model", "calls_completed": 11, "max_calls": 12,
                              "usage": {"prompt_tokens": 56941, "completion_tokens": 17787, "total_tokens": 74728},
                              "observed_cost_usd": None, "reserved_usd": 1.35, "max_estimated_cost_usd": 2.}
        first = run["strategies"][0]
        first.update(round=1, feedback_note_id=130, feedback={"development": {"entry_count": 0, "closed_trades": 0,
                      "total_return": 0., "max_drawdown": 0.}})
        first["strategy"]["trend"]["max_return"] = -.03
        second = deepcopy(first)
        second.update(id="candle-2", name="修訂錘子線", round=2, previous_feedback_ids=[130], feedback_note_id=132,
                      feedback={"development": {"entry_count": 1, "closed_trades": 1, "total_return": -.0067, "max_drawdown": -.01}})
        second["strategy"]["trend"]["max_return"] = -.01
        run["strategies"].append(second)
        self.runs.return_value = [run]
        app = self.app()
        app.button(key="strategy-open-book-test-book-candles-candle-2").click().run()
        self.clean(app)
        text = self.rendered(app)
        for expected in ("OpenAI · test-model", "74,728 tokens", "實際帳單費用：尚未取得", "0 次變成 1 次", "這一輪讀了哪些結果、改了什麼"):
            self.assertIn(expected, text)
        changes = next(table.value for table in app.dataframe if "修改項目" in table.value.columns)
        self.assertEqual(changes.iloc[0]["原規則"], "-3.00%")
        self.assertEqual(changes.iloc[0]["本輪規則"], "-1.00%")
        app.button(key="strategy-prior-test-book-candles-candle-2-candle-1").click().run()
        self.clean(app)
        self.assertEqual(app.session_state["ew_strategy_id"], "book-test-book-candles-candle-1")


if __name__ == "__main__":
    unittest.main()
