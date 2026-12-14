"""The department replay view writes only on explicit submission."""
from datetime import date
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from winter_agents import news_signal_replay_ui as ui


class ReplayView(unittest.TestCase):
    def test_session_summary_keeps_observations_and_missing_calendar_separate(self):
        # The expiry can fall before the next open even when risk approved it.
        def record(symbol, session):
            return dict(event=dict(title=symbol, symbol=symbol), strategy=dict(action="buy"),
                        risk=dict(status="approved", quantity=1),
                        intent=dict(id=symbol, expires_at="2026-12-12T21:41:29Z"), market_session=session)
        records = [
            record("NVDA", dict(state="closed", valid_before_expiry=False,
                                next_open_at="2026-12-14T14:30:00Z")),
            record("COST", None),
            record("AAPL", dict(state="open", valid_before_expiry=True,
                                next_open_at="2026-12-14T14:30:00Z")),
            dict(event=dict(title="Fed"), strategy=dict(action="hold"), risk=dict(status="no_action")),
        ]
        page = AppTest.from_string(
            "from winter_agents.news_signal_replay_ui import _record_view\n"
            f"_record_view({records!r})"
        ).run()
        self.assertFalse(page.exception)
        table = page.dataframe[0].value
        self.assertEqual(list(table["擬單有效期"]), ["僅供觀察", "時段未能核實", "涵蓋正常時段", "—"])
        self.assertEqual(table["風控結果"].iloc[0], "通過")
        self.assertTrue(any("涵蓋正常時段 1" in x.value and "僅供觀察 1" in x.value
                            and "時段未能核實 1" in x.value for x in page.caption))
        self.assertTrue(any("僅供觀察" in x.value for x in page.warning))
        self.assertTrue(any("2026-12-13 05:41 HKT" in x.value for x in page.caption))
        self.assertTrue(any("2026-12-14 22:30 HKT" in x.value for x in page.caption))
        page.selectbox[0].select(1).run()
        self.assertFalse(page.exception)
        self.assertFalse(page.warning)
        self.assertTrue(any("未能核實交易所日曆" in x.value for x in page.caption))
        page.selectbox[0].select(2).run()
        self.assertFalse(page.exception)
        self.assertFalse(page.warning)
        self.assertFalse(any("未能核實交易所日曆" in x.value for x in page.caption))

    def test_unverified_window_cannot_be_counted_as_a_regular_session(self):
        for value in (None, {}, {"state": "closed"}, {"valid_before_expiry": "true"},
                      {"valid_before_expiry": 1}):
            self.assertEqual(ui._session_window({"intent": {"id": "x"}, "market_session": value}), "unknown")
        self.assertIsNone(ui._session_window({"intent": None, "market_session": {"valid_before_expiry": False}}))

    def test_read_submit_select_and_invalid_range(self):
        example = dict(id="run-1", start_date="2026-11-05", end_date="2026-11-05", created_at="2026-12-05T01:00:00Z",
                       capital=100000, reserved_cash=4920, remaining_cash=95080,
                       counts=dict(events=1, signals=1, intents=1, blocked=0, no_action=0),
                       records=[dict(event=dict(symbol="COST", title="October sales", evidence_id="proof-123",
                                                model_status="not_requested", observed_pct=11.1),
                                     strategy=dict(action="buy", reason="verified_monthly_net_sales_threshold"),
                                     risk=dict(quantity=5, entry_price=980, stop_loss=930, take_profit=1080,
                                               status="approved", reason="within_limits"),
                                     intent=dict(id="intent-1"),
                                     market_session=dict(state="closed", next_open_at="2026-11-09T14:30:00Z",
                                                         valid_before_expiry=False))])
        history = dict(runs=[], schedule=dict(enabled=False, daily_enabled=False, feed_enabled=False))
        def request(path, payload=None):
            if path == ui.API and payload is None:
                return history
            if path == ui.API:
                self.assertEqual(payload, dict(start_date="2026-11-05", end_date="2026-11-05", capital=100000,
                                               use_model=True, opening_symbol="NVDA", opening_shares=6, managed=True))
                history["runs"] = [example]
                return example
            if path == ui.API + "/run-1":
                return example
            if path == ui.API + "/schedule":
                self.assertEqual(payload, {"enabled": True})
                history["schedule"]["enabled"] = True
                return history["schedule"]
            raise AssertionError(path)
        with patch.object(ui.chat_ui, "_api", side_effect=request) as api:
            page = AppTest.from_string("from winter_agents.news_signal_replay_ui import show_replay\nshow_replay()").run()
            self.assertFalse(page.exception)
            self.assertEqual([call.args for call in api.call_args_list], [(ui.API,)])
            self.assertTrue(page.checkbox[0].value)
            page.selectbox[0].select("NVDA")
            page.number_input[1].set_value(6)
            page.button[0].click().run()
            self.assertFalse(page.exception)
            self.assertTrue(any("proof-123" in x.value for x in page.text))
            self.assertEqual(len(page.dataframe), 1)
            self.assertTrue(any("930" in str(row) for row in page.dataframe[0].value.values))
            page.date_input[0].set_value(date(2026, 11, 6))
            page.button[0].click().run()
            self.assertTrue(page.error)
            self.assertEqual(sum(c.args[0] == ui.API and len(c.args) == 2 for c in api.call_args_list), 1)
            page.toggle[-1].set_value(True)
            page.button[1].click().run()
            self.assertFalse(page.exception)
            self.assertTrue(history["schedule"]["enabled"])
            api.reset_mock()
            audit = AppTest.from_string(
                'import streamlit as st\nst.session_state["news_department_section"]="intents"\n'
                'from winter_agents.news_risk_department_pages import show_news_department\nshow_news_department()'
            ).run()
            self.assertFalse(audit.exception)
            self.assertEqual([call.args for call in api.call_args_list], [(ui.API,), (ui.API + "/run-1",)])
            self.assertTrue(any("intent-1" in x.value for x in audit.text))
            self.assertTrue(any("下一次正常開市前到期" in x.value for x in audit.warning))
            self.assertEqual(len(audit.button), 0)
