"""Working library membership, custom formulas and department controls in isolated storage."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd
from streamlit.testing.v1 import AppTest

from winter_agents import a1, factor_idea_drafts as drafts, strategy_library as library, vibe_factors as factors
from winter_agents import strategy_department_page as page, vibe_dialog


class DepartmentStrategyLibraryTests(unittest.TestCase):
    def setUp(self):
        private = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(a1, "PRIVATE", Path(private)))
        self.enterContext(patch.object(factors, "_catalog", return_value=[]))

    def test_custom_formulas_and_causal_selection(self):
        days = pd.date_range("2020-01-01", periods=6)
        close = pd.DataFrame({"A":[10., 12., 15., 20., 16., 17.]}, index=days)
        base = close.A
        expected = {"momentum":base / base.shift(2) - 1, "mean_gap":base / base.rolling(2).mean() - 1,
                    "volatility":base.pct_change().rolling(2).std()}
        for op, values in expected.items():
            code = library.add_factor("user_" + op, op, op, 2)
            actual = factors.compute(code, {"close":close}, signal_dates=[days[0],days[2],days[3]])
            np.testing.assert_allclose(actual.A, values.iloc[[0,2,3]], equal_nan=True)
        self.assertEqual(len(factors.active_catalog()), 3)
        with self.assertRaises(ValueError):
            library.add_factor("user_momentum", "changed", "momentum", 20)
        with self.assertRaises(ValueError):
            library.add_factor("user_unsafe", "unsafe", "arbitrary", 5)

    def test_removal_and_restoration_across_research_and_assistant(self):
        code = library.add_factor("user_return10", "十日升幅", "momentum", 10)
        idea = "user_return10，選前三隻，每週調倉"
        first = drafts.propose(idea)
        self.assertEqual(first["state"], "draft", first["questions"])
        self.assertEqual(first["spec"]["factors"][0]["id"], code)
        self.assertIn("十日升幅", vibe_dialog.reply(code, "zh-Hant")["summary"])
        library.set_available("factor", code, False)
        self.assertFalse(factors.active_catalog())
        self.assertEqual(factors.catalog()[0]["id"], code)
        self.assertEqual(drafts.load(first["id"]), first)
        self.assertEqual(drafts.propose(idea)["state"], "needs_clarification")
        library.set_available("factor", code, True)
        self.assertEqual(drafts.propose(idea), first)
        library.set_available("strategy", first["id"], False)
        with self.assertRaisesRegex(ValueError, "策略庫"):
            drafts.confirm(first["id"], acknowledged=True)
        self.assertTrue(any(r["id"] == first["id"] for r in drafts.history()))

    def test_factor_library_groups_filters_and_restores_existing_factors(self):
        code = library.add_factor("user_momentum15", "十五日動能", "momentum", 15)
        sample = dict(library.custom_catalog()[0], id="builtin_sample", nickname="Price and volume",
                      name_zh="價量研究", zoo="alpha101", theme=["momentum", "volume"])
        self.enterContext(patch.object(factors, "_catalog", return_value=[sample]))
        app = AppTest.from_string("""
import streamlit as st
from winter_agents.strategy_department_page import show_strategy_department
st.session_state.setdefault('department-strategy-section', 'factors')
show_strategy_department()
""").run()
        self.assertFalse(app.exception)
        self.assertFalse(app.get("form"))
        self.assertNotIn("dept-factor-id", [box.key for box in app.selectbox])
        app.text_input(key="dept-factor-search").set_value("十五日").run()
        self.assertEqual(app.selectbox(key="dept-factor-id").value, code)
        app.text_input(key="dept-factor-search").set_value("").run()
        app.pills(key="dept-factor-theme").set_value("volume").run()
        self.assertEqual(app.selectbox(key="dept-factor-id").value, "builtin_sample")
        app.pills(key="dept-factor-theme").set_value("momentum").run()
        self.assertEqual(len(app.selectbox(key="dept-factor-id").options), 2)
        app.selectbox(key="dept-factor-series").set_value("custom").run()
        self.assertEqual(app.selectbox(key="dept-factor-id").value, code)
        app.button(key="dept-factor-membership-" + code).click().run()
        self.assertNotIn(code, [entry["id"] for entry in factors.active_catalog()])
        app.segmented_control(key="strategydept-scope-factor").set_value("removed").run()
        app.button(key="dept-factor-membership-" + code).click().run()
        self.assertEqual(len(factors.active_catalog()), 2)
        self.assertFalse(app.exception)

    def test_backtest_table_uses_saved_scenario_book_metrics(self):
        metrics = {"return_pct":1.35, "max_drawdown_pct":2.5, "trade_count":12}
        detail = {"periods":[{"start":"2024-01-01","end":"2024-01-31",
                               "scenarios":{"base":{"blend":metrics}}}]}
        rows = page._metric_rows(detail)
        self.assertEqual(len(rows), 1)
        self.assertIn(1.35, rows[0].values())
        self.assertIn(2.5, rows[0].values())
        self.assertIn(12, rows[0].values())
