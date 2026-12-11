import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from winter_agents.department_ui import restore_strategy_page


class StrategyNavigationTests(unittest.TestCase):
    def test_version_opens_its_source_report_and_exact_repeated_run(self):
        from winter_agents import chat_ui

        item = dict(id="XLE-v1", strategy_id="XLE", number=1, symbol="XLE", target_pct=20, state="selected",
                    method="sector_relative_strength_v1", holdout_return_pct=2, worst_drawdown_pct=4, round_count=1,
                    job_id="test-one", backtest_jobs=["test-one", "test-two"], report_id="report", report_revision_id="rev")
        records = {"test-one": {"report_job_id": "owner", "conversation_id": "first"},
                   "owner": {"result": {"a1": {"id": "report", "revision_id": "rev", "markdown": "Original research."}}},
                   "test-two": {"conversation_id": "second"}}
        with patch.object(chat_ui, "_api", side_effect=lambda path: records[path.split("/")[-1]]):
            app = AppTest.from_string("from winter_agents.department_ui import _strategy\n" + f"_strategy([{item!r}])").run()
            self.assertFalse(app.exception)
            self.assertTrue(any("SPY" in m.value for m in app.markdown))
            app.button(key="strategy-report-XLE-v1").click().run()
            self.assertTrue(any(m.value == "Original research." for m in app.markdown))
            app.selectbox(key="strategy-runs-XLE-v1").set_value("test-two").run()
            app.button(key="department_backtest_source").click().run()
            self.assertFalse(app.exception)
            self.assertEqual(app.query_params["conversation"], "second")

    def test_old_selections_migrate_once_without_losing_handoff(self):
        for mode, target in {"paper": "模擬策略提案", "scenarios": "Qlib 分段與成本比較",
                             "daily": "策略待辦", "factors": "Vibe 因子研究"}.items():
            state = dict(workspace="策略版本", qlib_department_mode=mode, vp_target_report="VF-selected",
                         vibe_daily_requested_id="brief-selected", zoo_history_id="factor-selected")
            restore_strategy_page(state)
            self.assertEqual(state["workspace"], target)
            self.assertNotIn("qlib_department_mode", state)
            self.assertEqual(state["vp_target_report"], "VF-selected")
            self.assertEqual(state["vibe_daily_requested_id"], "brief-selected")
            self.assertEqual(state["zoo_history_id"], "factor-selected")
            state["workspace"] = "策略版本"
            restore_strategy_page(state)
            self.assertEqual(state["workspace"], "策略版本")

    def test_saved_links_reach_their_department_tool(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {
            "EARLY_WINTER_WORKBENCH_DB": str(folder / "workbench.sqlite3"),
            "EARLY_WINTER_KNOWLEDGE_DB": str(folder / "knowledge.sqlite3"),
        }))
        self.enterContext(patch("winter_agents.vibe_decay_watch_ui.watch_tick"))
        self.enterContext(patch("early_winter.workbench.settings.connection_values", return_value=("", "", "", False, False)))
        start = Path(__file__).resolve().parents[1] / "engine" / "winter_app.py"
        for query, old_state, target, render in (
                ({"view": "qlib-scenarios", "comparison": "QC-selected"}, {}, "Qlib 分段與成本比較", "qlib_scenario_ui.show_scenarios"),
                ({"view": "paper-strategy"}, {"vp_target_report": "VF-selected"}, "模擬策略提案", "vibe_paper_ui.show_desk"),
                ({"view": "vibe-trading"}, {"vibe_mode": "web"}, "Vibe 因子研究", "vibe_ui.show_native_catalog"),
                ({}, {"workspace": "策略版本", "qlib_department_mode": "daily", "vibe_daily_requested_id": "brief-selected"},
                 "策略待辦", "vibe_daily_ui.show_daily")):
            with self.subTest(target=target), patch("winter_agents." + render) as tool:
                app = AppTest.from_file(str(start), default_timeout=30)
                app.query_params.update(query)
                for key, value in old_state.items():
                    app.session_state[key] = value
                app.run()
                self.assertFalse(app.exception)
                self.assertEqual(app.session_state["workspace"], target)
                self.assertEqual(app.radio(key="ew_main_section").value, "策略開發部")
                tool.assert_called_once()
                if "comparison" in query:
                    self.assertEqual(app.query_params["comparison"], query["comparison"])
                if "vp_target_report" in old_state:
                    self.assertEqual(app.session_state["vp_target_report"], "VF-selected")
                if "vibe_daily_requested_id" in old_state:
                    self.assertEqual(app.session_state["vibe_daily_requested_id"], "brief-selected")
