"""The factor catalog can be browsed without running a job or touching active rules."""
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from winter_agents import vibe_tools_ui as ui
from winter_agents.qlib_ranking import DEFAULT


def _meta(factor_id, zoo, theme, fields, name_zh=""):
    return dict(id=factor_id, zoo=zoo, nickname=factor_id, name_zh=name_zh, theme=[theme],
                columns_required=fields, extras_required=[], requires_sector=False,
                universe=["equity_us"], formula_latex="close / max(close,252)",
                min_warmup_bars=252, notes="", source_sha256=factor_id)


CAT = [_meta(ui.HIGH52W, "academic", "momentum", ["close"], "52周高点"),
       _meta("qlib158_beta10", "qlib158", "momentum", ["close"], "动量"),
       _meta("fund_roe", "fundamental", "quality", ["fund:roe"], "股本回报率")]

ROW = dict(name="全期", start="2026-01-05", end="2026-11-13", commission_bps=5, slippage_bps=5)
SAVED = dict(id="QC-123", scenarios=[ROW])
SUMMARY = dict(id="QC-123", scenario_names=["全期"], created_at="2026-11-13T09:00:00Z")
RANK = dict(trade_date="2026-11-02", signal_date="2026-10-30", selected=["XLE"],
            ranking=[{"symbol": "XLE", "score": .123}])
BOOK = dict(metrics=dict(return_pct=4, max_drawdown_pct=3, total_cost=105, trade_count=12),
            rankings=[RANK], nav=[dict(date="2026-11-02", nav=101000), dict(date="2026-11-13", nav=104000)])
REPORT = dict(id="VF-123", start="2026-11-02", end="2026-11-13", sessions=10, skipped=14, factor_id=ui.HIGH52W,
              direction="strongest", strategy=DEFAULT, original=BOOK, factor=BOOK, equal_hold=BOOK,
              protocol=dict(capital=100000, commission_bps=5, slippage_bps=5), adjusted_warmup=True,
              warmup_start="2025-11-01", scenario=ROW["name"])


def _api(route):
    if route == ui.qlib_scenario_ui.API:
        return [SUMMARY]
    if route == ui.qlib_scenario_ui.API + "/" + SAVED["id"]:
        return SAVED
    raise ValueError(route)


SCRIPT = """
import streamlit as st
from winter_agents.vibe_tools_ui import show_tools
show_tools(initial_factor=st.session_state.pop("request", None))
"""


class FactorWorkbench(unittest.TestCase):
    def setUp(self):
        self.catalog = self.enterContext(patch.object(ui, "_catalog", return_value=CAT))
        self.api = self.enterContext(patch.object(ui.chat_ui, "_api", side_effect=_api))
        self.job = self.enterContext(patch.object(ui.vibe_compare, "compare", return_value=REPORT))

    def app(self):
        app = AppTest.from_string(SCRIPT, default_timeout=30)
        app.run()
        self.assertFalse(app.exception)
        return app

    def test_search_requirements_empty_english_and_chat_selection(self):
        app = self.app()
        self.assertEqual(app.selectbox(key="zoo_factor").value, ui.HIGH52W)
        app.text_input(key="zoo_query").set_value("股本回報").run()
        self.assertFalse(app.exception)
        self.assertEqual(app.selectbox(key="zoo_factor").value, "fund_roe")
        note = ui.guides()["fund_roe"]
        self.assertTrue(any(note.title in item.label for item in app.expander))
        self.assertTrue(any(note.reading in item.value for item in app.markdown))
        self.assertIn("fund:roe", app.info[-1].value)
        self.assertEqual([b.key for b in app.button], ["extra_inputs_fund_roe"])
        app.toggle(key="zoo_local").set_value(True).run()
        self.assertFalse(app.button)
        self.assertIn("找不到", app.info[0].value)
        app.session_state["request"] = "qlib158_beta10"
        app.session_state["lang"] = "English"
        app.run()
        self.assertFalse(app.exception)
        self.assertEqual(app.selectbox(key="zoo_factor").value, "qlib158_beta10")
        self.assertEqual(app.toggle(key="zoo_local").value, False)
        self.assertIn("Search factors", app.text_input(key="zoo_query").label)
        self.job.assert_not_called()

    def test_explicit_run_stale_output_and_saved_history(self):
        app = self.app()
        self.assertFalse(app.metric)
        self.job.assert_not_called()
        app.button(key="zoo_run").click().run()
        self.assertFalse(app.exception)
        self.job.assert_called_once_with(SAVED, ROW, ui.HIGH52W, direction="strongest")
        self.assertEqual(app.metric[0].value, "+4.00%")
        self.assertEqual(len(app.download_button), 1)
        self.assertIn("14", app.warning[0].value)
        self.assertTrue(any("拆股" in c.value for c in app.caption))
        app.segmented_control(key="zoo_direction_" + ui.HIGH52W).set_value("weakest").run()
        self.assertFalse(app.metric)
        self.job.assert_called_once()
        self.job.side_effect = ValueError("insufficient scores")
        app.button(key="zoo_run").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.error[0].value, "insufficient scores")
        self.assertFalse(app.metric)
        with patch.object(ui.vibe_compare, "history", return_value=[REPORT]), patch.object(
                ui.vibe_compare, "load", return_value=REPORT) as load:
            self.api.side_effect = AssertionError("history should not use the gateway")
            app.segmented_control(key="zoo_view").set_value("history").run()
            self.assertFalse(app.exception)
            self.assertEqual(app.metric[0].value, "+4.00%")
            load.assert_called_once_with("VF-123")

    def test_no_saved_source_and_unavailable_gateway_leave_catalog(self):
        self.api.side_effect = lambda route: []
        app = self.app()
        self.assertTrue(app.info)
        self.assertEqual([b.key for b in app.button], ["long_factor_handoff"])
        app.button(key="long_factor_handoff").click().run()
        self.assertEqual(app.session_state["long_factor_staged"],ui.HIGH52W)
        self.api.side_effect = OSError("gateway is offline")
        app.run()
        self.assertFalse(app.exception)
        self.assertTrue(app.selectbox(key="zoo_factor"))
        self.assertIn("gateway", app.error[0].value)
        self.job.assert_not_called()

