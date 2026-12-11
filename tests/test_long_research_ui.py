"""Read-only browsing, explicit research actions and cross-department handoffs."""
from pathlib import Path
from copy import deepcopy
import unittest
from unittest.mock import patch
from streamlit.testing.v1 import AppTest

from winter_agents import long_risk_review as risk, long_factor_research as factors
from winter_agents import long_research_ui as ui
from tests.test_strategy_comparison_ui import study
from tests.test_vibe_tools_ui import CAT

ROOT = Path(__file__).resolve().parents[1]


class LongResearchUI(unittest.TestCase):
    def setUp(self):
        self.gateway=self.enterContext(patch("winter_agents.chat_ui._api",side_effect=AssertionError("unexpected gateway call")))

    def tearDown(self):
        self.gateway.assert_not_called()

    def test_risk_does_not_write_until_explicit_and_requests_all_periods(self):
        source = dict(id="SC-001", start="2022-01-03",end="2023-12-29",sessions=501)
        r=dict(id="LR-001",strategy_key="momentum20",factor_id="qlib158_roc20",limit_pct=10,
               full_base_drawdown_pct=36.58,full_double_drawdown_pct=36.83,created_at="2026-12-03",
               status="exceeded",rule_sha256="one",source_sha256="two",
               rows=[dict(comparison_id=source["id"],label="window",start=source["start"],end=source["end"],
                     sessions=501,case=c,return_pct=-1.,drawdown_pct=35.,peak_date="2022-01-03",
                     peak_at_initial=False,trough_date="2022-10-17",exceeds=True) for c in ("base","double")],
               legacy=[dict(start="2026-01-12",end="2026-11-13",sessions=213,drawdown_pct=7.09,
                            report_id="VF-old",factor_id="qlib158_roc20")])
        with (patch.object(ui.compare,"_history",return_value=[source]),patch.object(risk,"review",return_value=r) as write,
              patch.object(risk,"load",return_value=r),patch.object(risk,"history",return_value=[r])):
            app=AppTest.from_string("from winter_agents.long_research_ui import show_risk\nshow_risk()").run()
            self.assertFalse(app.exception or app.error)
            self.assertIn("36.58",app.warning[0].value)
            self.assertTrue(any("7.09" in c.value for c in app.caption))
            self.assertEqual(len(app.dataframe[0].value),2)
            self.assertEqual([b.key for b in app.button],["long_risk_run"])
            app.segmented_control(key="long_risk_strategy").set_value("momentum20").run()
            write.assert_not_called()
            app.button(key="long_risk_run").click().run()
            write.assert_called_once_with("SC-001","momentum20")
            self.assertFalse(app.exception or app.error)
            app.session_state["lang"]="English"
            app.run()
            self.assertIn("36.83",app.warning[0].value)
            self.assertIn("Trough",app.dataframe[0].value)
            self.assertEqual(write.call_count,1)

    def test_factors_missing_fields_explicit_run_and_drilldown(self):
        p=study("SC-a",250,"2025-01-06")
        p["control_comparison_id"]=p["id"]
        for case in p["scenarios"].values():
            case["books"]["factor"]=case["books"].pop("high52w")
        p["rankings"]=[dict(trade_date=x,signal_date="2025-01-02",ranking=[dict(symbol="XLK",score=.12)]) for x in (p["start"],p["end"])]
        b=dict(id="FL-a",factor_id="qlib158_beta10",direction="weakest",protocol=p["protocol"],source=p["source"],periods=[p])
        with (patch.object(factors,"history",return_value=[b]),patch.object(ui,"_factor_bundle",return_value=b),
              patch("winter_agents.vibe_tools_ui._catalog",return_value=CAT),patch.object(factors,"run",return_value=b) as run):
            app=AppTest.from_string("from winter_agents.long_research_ui import show_factors\nshow_factors()").run()
            self.assertFalse(app.exception or app.error)
            self.assertEqual(len(app.dataframe[0].value),6)
            app.segmented_control(key="long_factor_case").set_value("double").run()
            self.assertEqual(len(app.dataframe[-1].value),1)
            self.assertFalse(app.button)
            app.segmented_control(key="long_factor_mode").set_value("run").run()
            app.toggle(key="long_factor_filter").set_value(False).run()
            app.selectbox(key="long_factor_pick").select("fund_roe").run()
            self.assertIn("fund:roe",app.warning[0].value)
            self.assertFalse(app.button)
            app.selectbox(key="long_factor_pick").select("qlib158_beta10").run()
            app.segmented_control(key="long_factor_direction_qlib158_beta10").set_value("weakest").run()
            run.assert_not_called()
            app.button(key="long_factor_run").click().run()
            run.assert_called_once_with("qlib158_beta10",direction="weakest")
            self.assertEqual(app.segmented_control(key="long_factor_mode").value,"history")
            self.assertEqual(app.selectbox(key="long_factor_history_id").value,"FL-a")
            self.assertFalse(app.exception or app.error)

    def test_desktop_navigation_handoff_and_empty_factor_archive(self):
        study0=study("SC-long",250,"2025-01-06")
        with (patch.object(ui.compare,"_history",return_value=[study0]),patch.object(ui.compare,"_load",return_value=study0),
              patch.object(risk,"history",return_value=[]),patch.object(risk,"review") as write,
              patch.object(factors,"history",return_value=[]),patch.object(factors,"run") as run):
            app=AppTest.from_file(str(ROOT/"engine"/"winter_app.py"),default_timeout=30)
            app.query_params["view"]="strategy-comparison"
            app.run().button(key="long_risk_handoff").click().run()
            self.assertEqual(app.radio(key="ew_main_section").value,"風控部")
            self.assertEqual(app.segmented_control(key="ew_market_group").value,"歷史複核")
            self.assertEqual(app.session_state["workspace"],"長期風控複核")
            self.assertFalse(app.exception or app.error)
            self.assertEqual(app.session_state["long_risk_source"],"SC-long")
            write.assert_not_called()
            app.query_params["view"]="long-factor-research"
            app.run()
            self.assertEqual(app.radio(key="ew_main_section").value,"策略開發部")
            self.assertEqual(app.segmented_control(key="ew_leaf").value,"長期因子比較")
            self.assertFalse(app.exception or app.error)
            run.assert_not_called()

    def test_pair_requires_all_six_matches_and_shares_benchmarks(self):
        p=study("SC-a",250,"2025-01-06")
        for case in p["scenarios"].values():
            case["books"]["factor"]=case["books"].pop("high52w")
        periods=[dict(p,control_comparison_id="SC-"+str(i),rankings=[]) for i in range(6)]
        first=dict(id="FL-1",factor_id="one",direction="weakest",protocol=p["protocol"],source=p["source"],periods=periods)
        second=deepcopy(first)
        second.update(id="FL-2",factor_id="two")
        with (patch.object(factors,"history",return_value=[first,second]),
              patch.object(ui,"_factor_bundle",side_effect={"FL-1":first,"FL-2":second}.__getitem__)):
            app=AppTest.from_string("from winter_agents.long_research_ui import show_factors\nshow_factors()").run()
            self.assertFalse(app.exception or app.error)
            self.assertEqual(len(app.dataframe[0].value),6)
            app.selectbox(key="long_factor_peer_FL-1").select("FL-2").run()
            self.assertFalse(app.exception or app.error)
            self.assertEqual(len(app.dataframe[0].value),8)
            self.assertEqual(len(first["periods"][0]["scenarios"]["base"]["books"]),3)
            second["periods"][-1]["control_comparison_id"]="changed"
            app.run()
            self.assertTrue(any("不能並列" in r.value for r in app.warning))
            self.assertEqual(len(app.dataframe[0].value),6)
