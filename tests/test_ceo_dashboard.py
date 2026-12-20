"""First-page behaviour, absence of side effects, and drill-down regression tests."""
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from streamlit.testing.v1 import AppTest
from winter_agents import ceo_components as widgets, ceo_dashboard as ui, ceo_chart
from early_winter.workbench.navigation import DASHBOARD

if __package__:
    from . import test_assistant_workspace_ui as assistant, test_auto_run_ui as auto
else:
    import test_assistant_workspace_ui as assistant
    import test_auto_run_ui as auto

APP = Path(__file__).resolve().parents[1] / "engine/winter_app.py"


class DashboardTests(TestCase):
    def setUp(self):
        self.accounts = dict(issues=["no_curve"], curve=[], nav=103, pnl=3, capital=100, cash=103,
                             exposure=0, accounts=[dict(name="<img src=x>", kind="ndxbots", id="A",
                             state="active", capital=100, nav=103, pnl=3, cash=103, exposure=0, positions={},issues=[])])
        self.research = dict(results=[dict(id="old",job_id="old",kind="job",department="research",
                                   status="completed",title="<script>danger</script>",conversation_id="c",
                                   at="2026-12-14T02:12:00Z")],today_count=1,news_processed=12,pending_reviews=0)
        self.ops = dict(alerts=[dict(code="auto_partial", level="warning", zh="上次只完成部分工作",
                                     en="Partial cycle", target="auto-run")],
                        budget=dict(spent=0.0025,available=4.9975,limit=5))
        self.snap = self.enterContext(patch.object(ui.ceo_accounts,"snapshot",return_value=self.accounts))
        self.enterContext(patch.object(ui.ceo_research,"snapshot",return_value=self.research))
        self.enterContext(patch.object(ui.ceo_operations,"snapshot",return_value=self.ops))
        self.history = self.enterContext(patch.object(ui.ceo_history,"observe",return_value=[]))
        self.enterContext(patch("dotenv.load_dotenv",return_value=False))

    def start(self):
        app = AppTest.from_file(str(APP),default_timeout=40).run()
        self.assertFalse(app.exception)
        return app

    def mock_workbench(self, factory):
        base = factory()
        self.addCleanup(base.doCleanups)
        base.setUp()
        return base

    def test_dashboard_is_default_and_refresh_does_not_dispatch(self):
        with (patch("winter_agents.macro_connection_ui.sync_connection") as sync,
              patch("winter_agents.chat_ui._api") as api, patch("winter_agents.vibe_decay_watch_ui.watch_tick") as tick,
              patch("early_winter.workbench.settings.connection_values") as credentials):
            app = self.start()
            self.assertEqual(app.session_state["workspace"],DASHBOARD)
            self.assertEqual(app.title[0].value,"CEO 儀表板")
            for slug,_,_ in ui.DEPTS:
                self.assertTrue(app.button(key="ceo-dept-"+slug))
            app.button(key="ceo-refresh").click().run()
            self.assertFalse(app.exception)
            app.selectbox(key="lang").set_value("English").run()
            self.assertFalse(app.exception)
            self.assertEqual(app.title[0].value,"CEO Dashboard")
            self.assertEqual(app.button(key="ceo-alert-warning-auto_partial").label,"Partial cycle")
            self.assertGreaterEqual(self.snap.call_count,3)
            self.assertEqual(self.history.call_count,self.snap.call_count)
            for mock in (sync,api,tick,credentials):
                mock.assert_not_called()

    def test_alert_opens_auto_run_but_never_changes_controls(self):
        base = self.mock_workbench(auto.AutoRunView)
        app = self.start()
        app.button(key="ceo-alert-warning-auto_partial").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.query_params.get("view"),"auto-run")
        self.assertEqual(app.title[0].value,"自動運行")
        app.sidebar.button(key="workspace-destination-"+DASHBOARD).click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.title[0].value,"CEO 儀表板")
        self.assertFalse(base.writes)

    def test_job_drills_into_exact_topic_and_job(self):
        base = self.mock_workbench(assistant.AssistantWorkspaceTests)
        app = self.start()
        app.button(key="ceo-result-job-old").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.title[0].value,"研究成果")
        self.assertEqual(app.session_state["winter_result_topic"],"c")
        self.assertEqual(app.session_state["winter_result_job"],"old")
        self.assertFalse(base.requests)

    def test_sidebar_and_conversation_links_are_preserved(self):
        base = self.mock_workbench(assistant.AssistantWorkspaceTests)
        app = self.start()
        app.sidebar.button(key="workspace-destination-Agent 對話").click().run()
        self.assertEqual(app.query_params["view"],"assistant")
        app = AppTest.from_file(str(APP),default_timeout=40)
        app.query_params["conversation"]="c"
        app.run()
        self.assertFalse(app.exception)
        self.assertEqual(app.title[0].value,"助手")
        self.assertFalse(base.requests)

    def test_two_sources_do_not_merge_and_one_point_is_not_a_curve(self):
        self.history.return_value = [dict(day="2026-12-13",nav=100)]
        app = self.start()
        self.assertFalse(app.get("plotly_chart"))
        self.accounts["curve"] = [dict(day="2026-12-12",nav=98),dict(day="2026-12-13",nav=101)]
        app.run()
        self.assertFalse(app.exception)
        self.assertEqual(app.segmented_control(key="ceo-chart-source").value,"closed")
        self.history.return_value.append(dict(day="2026-12-14",nav=103))
        app.run()
        app.segmented_control(key="ceo-chart-source").set_value("observed").run()
        self.assertEqual(len(app.get("plotly_chart")),1)
        app.segmented_control(key="ceo-chart-source").set_value("allocation").run()
        self.assertFalse(app.exception)
        self.assertFalse(app.get("plotly_chart"))
        self.assertEqual(ceo_chart._series([{"day":"2026-12-13","nav":float("nan")}]),{})

    def test_failure_does_not_leak_details_or_hide_other_sections(self):
        self.snap.side_effect = OSError("private-path")
        app = self.start()
        self.assertTrue(app.button(key="ceo-alert-error-ledger_invalid"))
        self.assertTrue(app.button(key="ceo-result-job-old"))
        self.assertNotIn("private-path",str(app))
        self.assertEqual(widgets.usd(None),"—")
        self.assertEqual(widgets.usd(0),"$0.00")
        self.assertEqual(widgets.usd(.0025,precise=True),"$0.0025")
        self.assertEqual(widgets.pct(2,0),"—")
        self.assertEqual(widgets.pct(150,100),"150.00%")

    def test_titles_and_traders_are_text(self):
        import streamlit as st
        with patch.object(st, "html", wraps=st.html) as render:
            self.start()
        body = " ".join(str(c.args[0]) for c in render.call_args_list)
        self.assertIn("&lt;script&gt;",body)
        self.assertIn("&lt;img",body)
        self.assertNotIn("<script>danger",body)
        self.assertNotIn("<img src=x>",body)

    def test_disabled_experiment_is_separate_from_trader_kpis_and_has_a_ledger_link(self):
        import streamlit as st
        self.accounts["experiments"] = dict(issues=["ledger_invalid"], accounts=[
            dict(id="strategy:test",kind="strategy",state="disabled",enabled=False,positions={},
                 nav=20000.,capital=20000.,pnl=0.,issues=[])])
        with patch.object(st,"html",wraps=st.html) as render:
            app = self.start()
        body = [str(c.args[0]) for c in render.call_args_list]
        split = next(s for s in body if "class='ceo-split'" in s)
        self.assertIn("<b>1</b>交易員",split)
        self.assertNotIn("新聞",split)
        self.assertNotIn("20,000",split)
        self.assertTrue(any("策略實驗" in x.label for x in app.expander))
        self.assertTrue(any("已停用 · 歷史帳本" in s for s in body))
        self.assertTrue(app.button(key="ceo-experiment-strategy:test"))
        self.assertTrue(app.button(key="ceo-alert-error-experiment-ledger_invalid"))
        self.assertIn("1 個交易員帳戶",app.button(key="ceo-dept-execution").label)
        app.selectbox(key="lang").set_value("English").run()
        self.assertFalse(app.exception)
        self.assertTrue(any("Strategy experiments" in x.label for x in app.expander))

    def test_daily_news_stays_enabled_without_a_proposal_book_or_projected_experiment(self):
        import streamlit as st
        self.ops.update(daily_enabled=True,daily_state="complete",auto_enabled=False,auto_state="manual")
        self.accounts.update(experiments={"accounts":[],"issues":["no_accounts","no_curve"]})
        with patch.object(st,"html",wraps=st.html) as render:
            app = self.start()
        body = " ".join(str(c.args[0]) for c in render.call_args_list)
        self.assertIn("每日新聞整理</small><b>已啟用",body)
        self.assertNotIn("新聞研究排程",body)
        self.assertNotIn("新聞策略實驗",body)
        self.assertFalse(any("策略實驗" in x.label for x in app.expander))

    def test_partial_coverage_is_not_an_empty_ledger_or_an_empty_day(self):
        import streamlit as st
        self.snap.return_value = dict(accounts=[],issues=["no_accounts","ledger_invalid"])
        self.research.update(results=[],today_count=0,issues=["jobs_unavailable"])
        with patch.object(st,"html",wraps=st.html) as render:
            app = self.start()
        body = " ".join(str(c.args[0]) for c in render.call_args_list)
        self.assertIn("暫時無法核對帳本",body)
        self.assertNotIn("尚無可納入",body)
        self.assertTrue(any("可讀取的來源" in c.value for c in app.caption))

    def test_urgent_before_info_and_pending_sources_stay_distinct(self):
        self.research.update(pending_vibe=2,pending_strategy=4,issues=["daily_missing"])
        self.accounts["issues"].append("risk_halt")
        items = ui._attention(self.accounts,self.research,self.ops)
        self.assertEqual(items[0]["level"],"error")
        self.assertEqual(items[-1]["level"],"info")
        self.assertTrue({"strategy_review","reviews"}.issubset({i["target"] for i in items}))
