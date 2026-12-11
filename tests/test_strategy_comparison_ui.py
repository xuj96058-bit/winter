"""The comparison page can be inspected and navigated without accessing a trading desk."""
from pathlib import Path
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from winter_agents import strategy_comparison_ui as ui


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = "from winter_agents.strategy_comparison_ui import show_comparison\nshow_comparison()"


def study(key, n, start):
    last = "2025-12-19"
    report = dict(id=key, label="archive", sessions=n, start=start, end=last,
                  requested_start=start, requested_end=last, warmup_start="2023-12-01", first_signal="2025-01-02",
                  protocol=dict(initial_cash=100000, policy_version="v1"),
                  source=dict(label="archived prices", start="2023-12-01", end=last, sha256="c" * 64), scenarios={})
    for case, fee in (("base", 5), ("double", 10)):
        record = dict(commission_bps=fee, slippage_bps=fee, books={})
        for i, book in enumerate(ui.BOOKS):
            dates = [start] if book == "equal_hold" else [start, last]
            selected = ["XLK", "XLV", "XLE"] if i == 0 else ["XLB", "XLI", "XLE"]
            record["books"][book] = dict(
                metrics=dict(return_pct=12 - fee / 5 + i, total_cost=fee * 10,
                             max_drawdown_pct=10 + i, trade_count=len(dates), rebalance_count=len(dates)),
                rebalances=[dict(date=day, signal_date="2025-01-02", selected=selected) for day in dates],
                nav=[dict(date=start, nav=100050, drawdown_pct=0), dict(date=last, nav=101000, drawdown_pct=10+i)],
                fills=[dict(date=day, side="buy", symbol=selected[0], shares=.12, price=130,
                            commission=fee / 100, slippage=.1) for day in dates])
        report["scenarios"][case] = record
    return report


class ComparisonWorkbenchTests(unittest.TestCase):
    def setUp(self):
        self.reports = {r["id"]: r for r in [study("SC-short", 20, "2025-11-24"),
                                              study("SC-long", 230, "2025-01-06")]}
        self.history = self.enterContext(patch.object(ui, "_history", side_effect=lambda: list(self.reports.values())))
        self.load = self.enterContext(patch.object(ui, "_load", side_effect=self.reports.__getitem__))
        # A read-only comparison must never request network data through the gateway.
        self.gateway = self.enterContext(patch("winter_agents.chat_ui._api", side_effect=AssertionError("gateway call")))

    def test_side_by_side_drilldown_language_and_sample(self):
        app = AppTest.from_string(SCRIPT, default_timeout=20).run()
        self.assertFalse(app.exception)
        self.assertFalse(app.error)
        self.assertEqual(app.selectbox(key="winter_compare_study").value, "SC-long")
        summary = app.dataframe[0].value
        self.assertEqual(len(summary), 6)
        self.assertEqual(summary.iloc[0]["扣費回報"], "+11.00%")
        self.assertEqual(summary.iloc[1]["扣費回報"], "+10.00%")
        self.assertTrue(any("超過 10%" in w.value for w in app.warning))
        self.assertEqual(len(app.dataframe[2].value), 2)
        dates = app.selectbox(key="winter_compare_day_SC-long")
        dates.select("2025-01-06").run()
        self.assertEqual(len(app.dataframe[2].value), 3)
        app.segmented_control(key="winter_compare_case").set_value("double").run()
        self.assertAlmostEqual(app.dataframe[2].value.iloc[0]["佣金（美元）"], .1)
        app.selectbox(key="winter_compare_study").select("SC-short").run()
        self.assertEqual(app.selectbox(key="winter_compare_day_SC-short").value, "2025-12-19")
        app.session_state["lang"] = "English"
        app.run()
        self.assertFalse(app.exception)
        self.assertFalse(app.error)
        self.assertTrue(any("historical research" in c.value for c in app.caption))
        self.assertIn("Max drawdown", app.dataframe[0].value)
        self.assertEqual([b.key for b in app.button], ["long_risk_handoff"])
        app.button(key="long_risk_handoff").click().run()
        self.assertEqual(app.session_state["workspace"], "長期風控複核")
        self.assertEqual(app.session_state["long_risk_source"], "SC-short")
        self.gateway.assert_not_called()

    def test_empty_and_mismatch(self):
        self.history.side_effect = lambda: []
        app = AppTest.from_string(SCRIPT).run()
        self.assertFalse(app.exception)
        self.assertTrue(app.info)
        self.assertFalse(app.selectbox)
        self.load.assert_not_called()
        self.history.side_effect = lambda: list(self.reports.values())
        self.load.side_effect = ValueError("SHA-256 mismatch")
        app.run()
        self.assertFalse(app.exception)
        self.assertTrue(app.error)
        self.assertIn("SHA-256 mismatch", [c.value for c in app.caption])
        self.assertFalse(app.dataframe)

    def test_workbench_deep_link_and_department_navigation(self):
        app = AppTest.from_file(str(ROOT / "engine" / "winter_app.py"), default_timeout=45)
        app.query_params["view"] = "strategy-comparison"
        app.run()
        self.assertFalse(app.exception)
        self.assertFalse(app.error)
        self.assertEqual(app.session_state["workspace"], "策略比較")
        self.assertEqual(app.radio(key="ew_main_section").value, "策略開發部")
        self.assertEqual(app.selectbox(key="ew_leaf").value, "策略比較")
        self.assertEqual(len(app.dataframe[0].value), 6)
        self.gateway.assert_not_called()
