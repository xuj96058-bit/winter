"""The department replay view writes only on explicit submission."""
from datetime import date
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from winter_agents import news_signal_replay_ui as ui


class ReplayView(unittest.TestCase):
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
