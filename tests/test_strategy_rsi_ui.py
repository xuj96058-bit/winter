"""Headless checks of the real Winter routes, isolated study records and downloads."""
from __future__ import annotations
from contextlib import closing
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from streamlit.testing.v1 import AppTest
from tests import test_assistant_workspace_ui as workspace
from tests.test_strategy_rsi_core import bars
from winter_agents.strategy_rsi import dashboard, journal, mandate, navigation, report, research, sources

ROOT = Path(__file__).resolve().parents[1]
DRAFT = dict(type="strategy_draft",draft_job_id="job-"+"b"*32,visual_source_job_id="job-"+"a"*32,
             status="clarify",revision=1,preferences={"market":"US","signal":"三"},markdown="中樞 30 分鐘 5 分鐘 背馳 一買 三買")


class StudioTests(unittest.TestCase):
    def setUp(self):
        from early_winter.workbench.settings import connection_values
        self.session_connection=connection_values
        base=workspace.AssistantWorkspaceTests()
        self.addCleanup(base.doCleanups)
        base.setUp()
        self.base=base
        self.tmp=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(sources,"root",return_value=self.tmp/"data"))
        self.enterContext(patch.object(sources,"available",return_value=sorted(set(sources.REFERENCE)|{"BAC","JPM","ON","MU","XOM","SPY","QQQ","CSCO"})))
        self.enterContext(patch("winter_agents.strategy_rsi.cloud.visual_upgrade._ledger",
                                return_value=self.tmp/"test.sqlite3"))
        self.talk=self.enterContext(patch("early_winter.workbench.chat._send_json"))
        self.data=self.enterContext(patch.object(sources,"market",return_value=(bars(40),dict(symbol="AMD",coverage=1.,
             full_sessions=40,bars=3100,missing=0,fingerprint="synthetic"))))

    def app(self,**query):
        app=AppTest.from_file(str(ROOT/"engine/winter_app.py"),default_timeout=40)
        app.query_params.update(query)
        app.run()
        self.assertFalse(app.exception)
        return app

    def studio(self,**query):
        app=AppTest.from_file(str(ROOT/"engine/strategy_research_app.py"),default_timeout=40)
        app.query_params.update(query)
        app.run()
        self.assertFalse(app.exception)
        return app

    def test_assistant_c_prompt_to_unpaid_preview_no_archived_job(self):
        app=self.app(view="assistant")
        app.chat_input(key="winter_a5_prompt").set_value("C 模式請自主研究美股科技股，最大回撤不超過 8%，不隔夜").run()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state["workspace"],"策略開發部")
        self.assertEqual(app.session_state["department-strategy-section"],"strategy_rsi")
        self.assertTrue(any(x.value=="C" for x in app.segmented_control))
        self.assertEqual(next(x.value for x in app.number_input if x.label=="最大回撤 %"),8.)
        self.assertTrue(next(x.value for x in app.checkbox if "每日收市" in x.label))
        self.assertFalse(self.base.requests)
        self.assertFalse(journal.history())
        self.data.assert_not_called()
        self.talk.assert_not_called()

    def test_strategy_route_default_b_and_direct_c_link(self):
        for query,mode in (({"view":"department-strategy","research":"rsi"},"B"),
                           ({"view":"department-strategy","research":"rsi","mode":"C"},"C")):
            app=self.app(**query)
            self.assertEqual(app.session_state["workspace"],"策略開發部")
            self.assertEqual(app.session_state["department-strategy-section"],"strategy_rsi")
            self.assertTrue(any(x.value==mode for x in app.segmented_control))
            self.assertIn("開始研究",[x.label for x in app.button])
        self.talk.assert_not_called()
        self.data.assert_not_called()

    def test_chat_and_library_use_current_draft_only(self):
        job={"id":DRAFT["draft_job_id"],"status":"completed","created_at":"2026","result":{"strategy_draft":DRAFT}}
        self.assertEqual(navigation.route("B 模式保留原稿回測",{"x":job})["draft"],DRAFT)
        self.assertIsNone(navigation.route("C 模式美股研究",{"x":job})["draft"])
        self.assertIsNone(navigation.route("我想用來做美股市場",{"x":job}))
        app=AppTest.from_string("from winter_agents.strategy_rsi.navigation import draft_button\n"
                         f"draft_button({DRAFT!r},'one')",default_timeout=15).run()
        app.button(key="sr-seed-one").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state["sr_seed"]["draft"],DRAFT)
        self.assertEqual(app.session_state["department-strategy-section"],"strategy_rsi")
        self.assertEqual(app.query_params["view"],"department-strategy")
        self.talk.assert_not_called()

    def test_draft_universe_limits_and_latest_typed_request(self):
        draft={**DRAFT,"preferences":{**DRAFT["preferences"],"universe":"AMD / MSFT","initial_cash":70000,
                                      "target_pct":15,"take_profit_pct":5,"stop_loss_pct":2.4}}
        app=self.studio()
        app.session_state["sr_seed"]=dict(mode="B",nonce="draft-pref",draft=draft,prompt="")
        app.run()
        self.assertFalse(app.exception)
        self.assertEqual(next(i.value for i in app.multiselect if i.label=="研究標的"),["AMD","MSFT"])
        self.assertEqual(next(i.value for i in app.number_input if "初始" in i.label),70000.)
        self.assertEqual(next(i.value for i in app.number_input if "固定止盈" in i.label),5.)
        self.assertEqual(next(i.value for i in app.number_input if "固定停損" in i.label),2.4)
        app.text_area[0].set_value("只做三買，只研究 NVDA，初始資金 4 萬，止盈 8%").run()
        self.assertFalse(app.exception)
        self.assertEqual(next(i.value for i in app.multiselect if i.label=="研究標的"),["NVDA"])
        self.assertEqual(next(i.value for i in app.number_input if "初始" in i.label),40000.)
        self.assertEqual(next(i.value for i in app.number_input if "固定止盈" in i.label),8.)
        app.text_area[0].set_value("只研究 AMD、ZZZZZZ").run()
        self.assertTrue(any("ZZZZZZ" in w.value for w in app.warning))
        self.assertFalse(any(b.label=="開始研究" and not b.disabled for b in app.button))
        self.assertFalse(journal.history())
        self.talk.assert_not_called()

    def test_no_training_on_a_sealed_ticker_without_a_visible_warning(self):
        journal.register("old",["MSFT"],dict(start="2023-01-01",end="2024-01-01"),"explored")
        self.assertFalse(journal.exposed(["MSFT"],"2024-02-01",""))
        self.assertTrue(journal.exposed(["MSFT"]))
        app=self.studio(research="rsi",mode="C")
        app.text_area[0].set_value("研究美股科技股，不隔夜").run()
        self.assertFalse(app.exception)
        self.assertTrue(any("先略過 MSFT" in i.label and i.value for i in app.checkbox))
        self.assertTrue(any("本題實際樣本" in i.value and "MSFT" not in i.value for i in app.caption))
        app.text_area[0].set_value("只研究 MSFT").run()
        self.assertFalse(app.exception)
        self.assertTrue(any("只能探索" in i.value for i in app.warning))
        self.assertFalse(any("先略過" in i.label for i in app.checkbox))
        self.talk.assert_not_called()

    def test_new_mode_switch_and_unpaid_entry(self):
        app=self.studio()
        self.assertEqual(app.segmented_control[0].value,"B")
        app.segmented_control[0].set_value("C").run()
        self.assertEqual(app.selectbox[0].value,"discovery")
        self.assertTrue(any(widget.value and "挑選研究" in widget.label for widget in app.toggle))
        with patch.object(research,"start") as start:
            next(b for b in app.button if b.label=="開始研究").click().run()
            self.assertFalse(app.exception)
            start.assert_called_once()
            rid=start.call_args.args[0]
            self.assertFalse(start.call_args.kwargs["consent"])
            self.assertIsNone(start.call_args.kwargs["key"])
            doc=journal.load(rid)
            self.assertEqual(doc["plan"]["mode"],"C")
            self.assertFalse(doc["plan"]["network"])
            self.assertFalse(doc["plan"]["cloud"])
            self.assertEqual(app.session_state["sr_selected"],rid)
        self.talk.assert_not_called()

    def test_visible_goal_settings_reach_background_research_and_clone_without_a_paid_grant(self):
        app=self.studio()
        goal="美股纏論只做三買，初始資金 5 萬，同時最多兩隻，止損 4%，不隔夜"
        app.text_area[0].set_value(goal).run()
        self.assertFalse(app.exception)
        self.assertEqual(next(i.value for i in app.number_input if "初始" in i.label),50000.)
        self.assertEqual(next(i.value for i in app.number_input if "同時" in i.label),2)
        next(i for i in app.number_input if "版本上限" in i.label).set_value(2)
        next(i for i in app.number_input if "同時" in i.label).set_value(3)
        next(i for i in app.multiselect if i.label=="研究標的").set_value(["AMD"])
        next(b for b in app.button if b.label=="開始研究").click().run()
        self.assertFalse(app.exception)
        rid=app.session_state["sr_selected"]
        with research._GUARD:
            thread=research._THREADS.get(rid)
        if thread:
            thread.join(timeout=30)
            self.assertFalse(thread.is_alive())
        doc=journal.load(rid)
        self.assertEqual(doc["state"],"completed",doc.get("decision"))
        p=doc["plan"]
        self.assertEqual((p["mode"],p["picks"],p["max_rounds"]),("B","3",2))
        self.assertTrue(p["flat_daily"])
        self.assertEqual(p["book"]["max_slots"],3)
        self.assertEqual(p["book"]["risk_pct"],4.)
        self.assertEqual(p["symbols"],["AMD"])
        self.assertFalse(p["network"] or p["cloud"])
        app.run()
        app.button(key=rid+"clone").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(next(i.value for i in app.number_input if "同時" in i.label),3)
        self.assertEqual(next(i.value for i in app.number_input if "版本上限" in i.label),2)
        self.assertTrue(next(i.value for i in app.checkbox if "每日收市" in i.label))
        self.talk.assert_not_called()

    def test_standalone_requires_per_task_authorization_and_clears_session_input(self):
        self.enterContext(patch("early_winter.workbench.settings.provider_environment_key",return_value=""))
        self.enterContext(patch("early_winter.workbench.settings.connection_values",new=self.session_connection))
        app=self.studio(research="rsi",mode="C")
        access=app.toggle(key="sr_connect_enabled")
        access.set_value(True).run()
        self.assertFalse(app.exception)
        app.text_input(key="ai_api_key").set_value("synthetic-ephemeral-connection").run()
        with patch("winter_agents.strategy_rsi.ui.research_budget.task_limit",return_value=2.):
            next(w for w in app.toggle if "用 OpenAI" in w.label).set_value(True).run()
            self.assertFalse(app.exception)
            consent=next(w for w in app.checkbox if "授權本題" in w.label)
            self.assertFalse(consent.value)
            self.assertTrue(next(w.disabled for w in app.button if w.label=="開始研究"))
            consent.check().run()
            self.assertFalse(next(w.disabled for w in app.button if w.label=="開始研究"))
            next(w for w in app.number_input if "費用上限" in w.label).set_value(.5).run()
            self.assertFalse(next(w.value for w in app.checkbox if "授權本題" in w.label))
            app.toggle(key="sr_connect_enabled").set_value(False).run()
            self.assertFalse(app.exception)
            self.assertFalse(app.session_state["ai_api_key"])
            self.assertFalse(any(w.label=="開始研究" and not w.disabled for w in app.button))
        self.assertFalse(journal.history())
        self.talk.assert_not_called()

    def test_ceo_passed_only_projection_and_shortcut(self):
        self.assertIsNone(dashboard.snapshot()["latest"])
        self.assertFalse(sources.root().exists())
        rid=journal.create(mandate.create(mode="A",symbols=["AMD"]))
        self.assertEqual(dashboard.snapshot()["active"],1)
        doc=research.run(rid)
        self.assertEqual(doc["decision"]["status"],"rejected")
        self.assertEqual(dashboard.snapshot()["reliable"],0)
        self.assertIsNone(dashboard.snapshot()["latest"])
        app=AppTest.from_string("from winter_agents.strategy_rsi.dashboard import render\nrender()",default_timeout=15).run()
        app.button(key="ceo-strategy-rsi").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state["department-strategy-section"],"strategy_rsi")

    def test_report_escape_exports_and_read_saved_program(self):
        goal="測試 <script>alert('x')</script> 本機研究"
        rid=journal.create(mandate.create(goal=goal,mode="B",symbols=["AMD"],max_rounds=3))
        doc=research.run(rid)
        self.assertEqual(doc["state"],"completed")
        page=report.page([doc]).decode()
        self.assertNotIn("<script>",page)
        self.assertIn("&lt;script&gt;",page)
        self.assertIn("Data provided for free by IEX.",page)
        with ZipFile(BytesIO(report.bundle(doc))) as z:
            self.assertIsNone(z.testzip())
            self.assertFalse(any(name.endswith((".parquet",".csv")) for name in z.namelist()))
            self.assertTrue(z.read("program-v1.py").startswith(b"def strategy"))
            for ln in z.read("SHA256SUMS.txt").decode().splitlines():
                value,file=ln.split("  ",1)
                self.assertEqual(sha256(z.read(file)).hexdigest(),value)
        app=self.studio(research="rsi",study=rid)
        self.assertEqual(app.session_state["sr_selected"],rid)
        self.assertIn("檢查版本",[x.label for x in app.selectbox])
        app.button(key=rid+"clone").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state["sr_page"],"new")
        self.assertEqual(app.text_area[0].value,goal)
        self.assertFalse(app.checkbox[1].value)
        self.talk.assert_not_called()
