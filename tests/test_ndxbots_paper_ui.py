"""Exercise paper-order consent and the running account's normal Streamlit entry."""
from copy import deepcopy
from datetime import datetime
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from winter_agents import ndxbots_agent_ui as ui, ndxbots_paper_desk as native


KEY = "PA-example"
SCRIPT = "from winter_agents.ndxbots_agent_ui import show_agent\nshow_agent('PA-example')"


def account():
    return dict(id=KEY, state="active", revision=3, account=dict(
        nav=20000., cash=20000., initial_cash=20000., positions={}, marks={},
        marked_at="2026-12-07T10:00:00-05:00"), journal=[], pending=None)


def app():
    page = AppTest.from_string(SCRIPT, default_timeout=30)
    page.session_state["lang"] = "English"
    page.run()
    assert not page.exception
    return page


class NativePaperUITests(unittest.TestCase):
    def test_initial_render_and_start_authorize_only_account(self):
        fixture = account()
        fixture.update(state="configured", account=None)
        with (patch.object(ui.desk, "get", return_value=fixture),
              patch.object(ui.previews, "latest_scan", return_value=None),
              patch.object(native, "start") as start,
              patch.object(native, "confirm_order") as confirm):
            page = app()
            start.assert_not_called()
            page.button(key="sim_ndx_start_" + KEY).click().run()
            assert not page.exception
            start.assert_called_once_with(KEY, 3, confirmed=True)
            confirm.assert_not_called()


    def test_renders_active_terms_and_confirms_only_selected_order(self):
        fixture = account()
        order = dict(id="order-a", account_id=KEY, code="US.MSTR", side="SELL", action="entry", phase="initial",
                     quantity=9, order_type="LIMIT", limit_price=99.25, sizing_price=100., status="awaiting_confirmation",
                     price_condition="僅限指定價格 / Limit price applies", expires_at="2026-12-07T15:55:00-05:00")
        expired = {**order, "id": "order-expired", "expires_at": "2026-12-07T09:45:00-05:00"}
        other = {**order, "id": "order-b", "code": "US.TSN", "side": "BUY", "quantity": 5}
        fixture["pending"] = {"orders": [order, expired, other]}
        fixture["account"].update(positions={"US.ABC": -5}, marks={"US.ABC": 109.25})
        fixture["journal"] = [dict(order_id="older", code="US.ABC", side="SELL", quantity=5,
                                  price=109.25, fee=0.50, filled_at="2026-12-04T14:00:00-05:00")]
        now = datetime.fromisoformat("2026-12-07T10:01:00-05:00")
        with (patch.object(ui.desk, "get", side_effect=lambda _: deepcopy(fixture)),
              patch.object(ui.desk, "_now", return_value=now),
              patch.object(ui.previews, "latest_scan", return_value=None),
              patch.object(ui.forward_monitor, "status", return_value={"last_success_at": now.isoformat()}),
              patch.object(native, "confirm_order") as confirm):
            page = app()
            assert "20,000.00" == page.metric[0].value
            assert any("US.MSTR" in row.value and "Sell to open short" in row.value for row in page.markdown)
            assert any("US$99.25" in row.value and "Limit price applies" in row.value for row in page.markdown)
            assert sum(item.key.startswith("sim_ndx_confirm_") for item in page.button) == 2
            confirm.assert_not_called()
            page.button(key=f"sim_ndx_confirm_{KEY}_order-a_3").click().run()
            assert not page.exception
            confirm.assert_called_once_with(KEY, 3, "order-a", confirmed=True)
