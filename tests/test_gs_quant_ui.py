import unittest
from unittest.mock import Mock, patch

from streamlit.testing.v1 import AppTest

import winter_agents


DATES = ["2026-01-09", "2026-11-06"]
PICKS = ["XLK", "XLY", "XLF"]
PREPARED = {"symbols": PICKS + ["XLU"],
            "decisions": [{"signal_date": signal, "selected": PICKS} for signal in DATES]}


def report(prepared, signal, window, add_symbol=None):
    if signal == DATES[0] and window == 60:
        raise ValueError("行情不足 / Insufficient history")
    symbols = prepared["decisions"][0]["selected"] + ([add_symbol] if add_symbol else [])
    return {"start": "2025-12-10", "signal_date": signal, "trade_date": "2026-11-09",
            "window": window, "selected": symbols, "version": "test",
            "vol_pct": 11 if add_symbol else 12, "universe_vol_pct": 10,
            "mean_corr": 0.3 if len(symbols) > 1 else None, "all_down_days": 7,
            "assets": [{"symbol": s, "vol_pct": 19, "risk_share_pct": 100 / len(symbols)} for s in symbols],
            "correlations": [[1 if s == t else 0.3 for t in symbols] for s in symbols]}


class RiskPanelTests(unittest.TestCase):
    def setUp(self):
        self.backend = Mock(prepare=Mock(return_value=PREPARED), analyze=Mock(side_effect=report))
        fake = patch.object(winter_agents, "gs_quant_risk", self.backend, create=True)
        fake.start()
        self.addCleanup(fake.stop)
        self.book = {"metrics": {"return_pct": 1, "ending_nav": 101000, "max_drawdown_pct": 2,
                                 "total_cost": 100, "trade_count": 3},
                     "nav": [{"date": "2026-11-09", "nav": 101000}], "fills": []}
        self.books = dict.fromkeys(("ranked_top3", "equal_hold", "equal_weekly"), self.book)

    def test_comparison_opt_in_latest_then_insufficient_history(self):
        row = dict(name="Test", start_date="2026-01-12", end_date="2026-11-13", start="2026-01-12",
                   end="2026-11-13", commission_bps=5, slippage_bps=5, sessions=213, decisions=44,
                   spread_vs_hold_pp=0, strategies=self.books)
        result = {"id": "test", "scenarios": [row, dict(row, name="Other")]}
        app = AppTest.from_string(f"from winter_agents.qlib_scenario_ui import _results\n_results({result!r})",
                                  default_timeout=15).run()
        key = "gs-comparison-test-0"
        self.backend.prepare.assert_not_called()
        app.toggle(key=key + "-show").set_value(True).run()
        self.assertFalse(app.exception)
        self.backend.prepare.assert_called_once_with(result, row)
        self.backend.analyze.assert_called_once_with(PREPARED, DATES[-1], 60)
        self.assertEqual(app.metric[0].value, "12.00%")
        app.selectbox(key=key + "-date").select(DATES[0]).run()
        self.assertFalse(app.exception)
        self.assertIn("行情不足", app.warning[0].value)
        self.assertFalse(app.metric)
        self.backend.analyze.assert_called_with(PREPARED, DATES[0], 60)
        app.segmented_control(key=key + "-window").set_value(20).run()
        self.assertFalse(app.exception)
        self.assertFalse(app.warning)
        self.backend.analyze.assert_called_with(PREPARED, DATES[0], 20)
        self.backend.prepare.reset_mock()
        app.selectbox(key="qlib_cmp_detail").select("Other").run()
        self.assertFalse(app.toggle(key="gs-comparison-test-1-show").value)
        self.backend.prepare.assert_not_called()

    def test_classic_chat_optional_addition_in_english(self):
        ranking = dict(signal_date=DATES[-1], trade_date="2026-11-09", selected=PICKS,
                       ranking=[{"symbol": s, "score": 0.01} for s in PICKS])
        artifact = {"strategies": self.books, "rankings": [ranking]}
        app = AppTest.from_string(f"from winter_agents.chat_ui import _portfolio_audit\n_portfolio_audit({artifact!r}, 7)",
                                  default_timeout=15)
        app.session_state["lang"] = "English"
        app.run()
        app.toggle(key="gs-chat-7-show").set_value(True).run()
        self.assertFalse(app.exception)
        self.backend.prepare.assert_called_once_with(artifact, None)
        extra = app.selectbox(key="gs-chat-7-extra-" + DATES[-1])
        self.assertEqual(extra.options, ["XLU"])
        self.assertIsNone(extra.value)
        extra.select("XLU").run()
        self.assertFalse(app.exception)
        self.backend.analyze.assert_called_with(PREPARED, DATES[-1], 60, add_symbol="XLU")
        self.assertTrue(any("-1.00 percentage points" in m.value for m in app.markdown))
        self.assertTrue(any("No strategy is changed" in c.value for c in app.caption))
        self.assertEqual(app.metric[0].value, "12.00%")

    def test_one_etf_and_no_remaining_symbols(self):
        self.backend.prepare.return_value = {"symbols": ["XLK"],
                                             "decisions": [{"signal_date": DATES[-1], "selected": ["XLK"]}]}
        app = AppTest.from_string("from winter_agents.gs_quant_ui import show_risk\nshow_risk({}, key='one')").run()
        app.toggle(key="one-show").set_value(True).run()
        self.assertFalse(app.exception)
        self.assertTrue(any("只有一隻" in c.value for c in app.caption))
        self.assertEqual(len(app.selectbox), 1)


if __name__ == "__main__":
    unittest.main()
