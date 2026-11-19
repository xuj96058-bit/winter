import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from winter_agents import chat_ui


class RoutingDisplayTests(unittest.TestCase):
    def test_titles_distinguish_pending_routes_legacy_replies_and_clarification(self):
        cases = [
            ({"route": "chat", "status": "completed"}, "A5 直接回覆 · 已完成"),
            ({"route": "chat", "status": "running", "routing": {"source": "classifying"}},
             "A5 正在判斷派工"),
            ({"route": "a1", "status": "failed", "routing": {"source": "classifying"}},
             "A5 派工未完成"),
            ({"route": "a3", "status": "failed", "routing": {"intent": "backtest"}},
             "A5 → A3 回測 · 未完成"),
            ({"route": "chat", "status": "completed", "routing": {"intent": "clarify"}},
             "A5 釐清問題 · 等待你補充"),
        ]
        for job, title in cases:
            with self.subTest(job=job):
                self.assertEqual(chat_ui._activity_title(job), title)

    def test_activity_exposes_selection_reason_and_routing_cost(self):
        job = {
            "id": "j", "route": "a1", "status": "completed",
            "routing": {"source": "model", "intent": "research", "reason": "你想比較兩種配置",
                        "cost_usd": 0.004, "cap_usd": 3},
        }
        with patch.object(chat_ui, "_api", return_value=[]):
            app = AppTest.from_string(
                f"from winter_agents.chat_ui import _activity\n_activity({job!r})",
            ).run()
        self.assertFalse(app.exception)
        self.assertEqual(app.expander[0].label, "任務紀錄 · A5 → A1 研究 · 已完成")
        self.assertIn("你想比較兩種配置", app.text[0].value)
        self.assertIn("US$0.0040", app.caption[0].value)
        self.assertIn("本輪總上限 US$3", app.caption[0].value)
