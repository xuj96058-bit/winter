import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from winter_agents import chat_ui


class RoutingDisplayTests(unittest.TestCase):
    def test_research_event_shows_only_recorded_news_handoffs(self):
        dispatch = {"stage": "dispatched", "department": "research"}
        self.assertNotIn("新聞收集部", chat_ui._event_line(dispatch))
        for count, message in [(2, "收到新聞收集部提供的 2 份待核對來源"), (0, "新聞收集部未找到相符的本機來源")]:
            with self.subTest(count=count):
                event = dict(dispatch, details={"news_job_id": "job-1", "news_source_count": count})
                self.assertIn(message, chat_ui._event_line(event))

    def test_titles_distinguish_pending_routes_legacy_replies_and_clarification(self):
        cases = [
            ({"route": "chat", "status": "completed"}, "助手直接回覆 · 已完成"),
            ({"route": "chat", "status": "running", "routing": {"source": "classifying"}},
             "助手正在判斷派工"),
            ({"route": "a1", "status": "failed", "routing": {"source": "classifying"}},
             "助手派工未完成"),
            ({"route": "a3", "status": "failed", "routing": {"intent": "backtest"}},
             "助手 → 策略開發部 → 策略開發經理 · 未完成"),
            ({"route": "chat", "status": "completed", "routing": {"intent": "clarify"}},
             "助手釐清問題 · 等待你補充"),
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
        self.assertEqual(app.expander[0].label, "任務紀錄 · 助手 → 投資分析部 → 投資分析經理 · 已完成")
        self.assertIn("你想比較兩種配置", app.text[0].value)
        self.assertIn("US$0.0040", app.caption[0].value)
        self.assertIn("本輪總上限 US$3", app.caption[0].value)

    def test_news_route_and_bilingual_persona_events(self):
        for language, expected_news, expected_agent in [
            ("繁體中文", "助手 → 新聞收集部 → 新聞收集經理", "投資分析經理 → Peter Lynch 風格分析師"),
            ("English", "Assistant → News collection → News collection manager", "Investment analysis manager → Peter Lynch persona"),
        ]:
            app = AppTest.from_string(
                "import streamlit as st\nfrom winter_agents.chat_ui import _activity_title, _event_line, _role_text\n"
                + f"st.session_state.lang = {language!r}\n"
                + "st.write(_activity_title({'route':'news','status':'completed'}))\n"
                + "st.write(_event_line({'stage':'analyst_dispatched','details':{'analyst_name':'Peter Lynch'}}))\n"
                + "st.write(_role_text('A1 · A1-cde45'))"
            ).run()
            self.assertFalse(app.exception)
            self.assertIn(expected_news, app.markdown[0].value)
            self.assertIn(expected_agent, app.markdown[1].value)
            self.assertIn("A1-cde45", app.markdown[2].value)
