import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from winter_agents import chat_ui
from winter_agents.coordinator import Coordinator
from winter_agents.department_ui import API


ROOT = Path(__file__).resolve().parents[1]


def _button(app, label):
    return next(button for button in app.button if button.label == label)


class DepartmentWorkbenchTests(unittest.TestCase):
    def test_five_departments_expose_the_three_task_groups(self):
        from early_winter.workbench.navigation import DEPARTMENT_SECTIONS

        expected = {
            "新聞收集部": ("新聞與公告", "每日簡報", "資料來源"),
            "投資分析部": ("研究任務", "研報庫", "發現機會"),
            "策略開發部": ("策略草稿與版本", "因子研究", "回測與驗證"),
            "風控部": ("待審提案", "組合風險", "歷史複核"),
            "模擬交易執行部": ("待本人授權", "模擬帳本", "交易覆盤"),
        }
        source = """import streamlit as st
from early_winter.workbench.navigation import render_sidebar_navigation, render_section_navigation
page = st.session_state.setdefault('workspace', 'Agent 對話')
with st.sidebar:
    render_sidebar_navigation(page, departments=True)
render_section_navigation(page, departments=True)
"""
        app = AppTest.from_string(source).run()
        for department, groups in expected.items():
            app.radio(key="ew_main_section").set_value(department).run()
            self.assertEqual(app.segmented_control(key="ew_market_group").options, list(groups))
            for group in groups:
                app.segmented_control(key="ew_market_group").set_value(group).run()
                self.assertFalse(app.exception)
                self.assertEqual(app.session_state["workspace"], DEPARTMENT_SECTIONS[department][group][0])

    def test_analysis_task_entry_opens_its_original_conversation(self):
        with tempfile.TemporaryDirectory() as tmp:
            coordinator = Coordinator(Path(tmp), start_worker=False)
            self.addCleanup(coordinator.close)
            first = coordinator.create_conversation("Analysis")["id"]
            other = coordinator.create_conversation("General")["id"]
            job = coordinator.submit(first, "Compare the company reports", route="a1", options={"allow_paid": False})
            coordinator.submit(other, "Hello", route="chat", options={"allow_paid": False})
            self.assertEqual([item["id"] for item in coordinator.recent_analysis_tasks()], [job["id"]])

            def read(path):
                if path == "/api/v1/departments/analysis/tasks":
                    return coordinator.recent_analysis_tasks()
                if path == "/api/v1/conversations":
                    return coordinator.list_conversations()
                return []

            with (patch.object(chat_ui, "_api", side_effect=read),
                  patch("winter_agents.vibe_decay_watch_ui.watch_tick"),
                  patch("winter_agents.vibe_review_ui.show_review"), patch("winter_agents.a1.list_editions", return_value=[])):
                app = AppTest.from_file(str(ROOT / "engine/winter_app.py"), default_timeout=30)
                app.session_state["workspace"] = "投資分析"
                app.run()
                self.assertEqual(app.selectbox(key="analysis_task_pick").value, job["id"])
                app.button(key="analysis_task_open").click().run()
                self.assertFalse(app.exception)
                self.assertEqual(app.selectbox(key="winter_selected_chat").value, first)
                self.assertEqual(coordinator.get_job(job["id"])["status"], "queued")

    def test_deep_research_opens_department_and_returns_for_current_and_legacy_sessions(self):
        with tempfile.TemporaryDirectory() as folder:
            self.enterContext(patch.dict(os.environ, {
                "EARLY_WINTER_WORKBENCH_DB": str(Path(folder) / "workbench.sqlite3"),
                "EARLY_WINTER_KNOWLEDGE_DB": str(Path(folder) / "knowledge.sqlite3"),
                "EARLY_WINTER_SECTOR_DB": str(Path(folder) / "sector.sqlite3"),
            }))
            for target, value in (
                ("dotenv.load_dotenv", False),
                ("early_winter.workbench.settings.connection_values", ("openai", "gpt-6.2-sol", "", True, False)),
                ("early_winter.workbench.providers.provider_environment_key", None),
                ("early_winter.workbench.data.list_experiments", []),
                ("early_winter.workbench.weekly_bridge.list_reports", []),
                ("early_winter.workbench.news_controls.render_news_search_credential", None),
                ("early_winter.yahoo_mcp.get_yahoo_mcp_status", {"available": False}),
                ("winter_agents.vibe_decay_watch_ui.watch_tick", None),
                ("winter_agents.a1.list_editions", []),
                ("winter_agents.chat_ui._api", []),
            ):
                self.enterContext(patch(target, return_value=value))
            start = str(ROOT / "engine" / "winter_app.py")
            for legacy in (False, True):
                with self.subTest(legacy=legacy):
                    app = AppTest.from_file(start, default_timeout=30)
                    if legacy:
                        app.session_state["workspace"] = "Agent 對話"
                        app.session_state["agent_conversation_mode"] = "研究任務"
                        app.session_state["ew_deep_kind"] = "投資研判"
                    app.run()
                    self.assertFalse(app.exception)
                    if not legacy:
                        app.sidebar.button(key="workspace-destination-Agent 對話").click().run()
                        self.assertEqual(app.title[0].value, "助手")
                        app.segmented_control(key="agent_conversation_mode").set_value("研究任務").run()
                        self.assertFalse(app.exception)
                        self.assertEqual(app.selectbox(key="research_task_selection").value, "new")
                        self.assertFalse(any(w.key == "sector_view" for w in app.segmented_control))
                        _button(app, "開啟投資分析部的「發現機會」").click().run()
                    self.assertFalse(app.exception)
                    self.assertEqual(app.radio(key="ew_main_section").value, "投資分析部")
                    self.assertEqual(app.segmented_control(key="ew_market_group").value, "發現機會")
                    self.assertEqual(app.session_state["workspace"], "板塊機會")
                    self.assertIn("發現機會", [item.value for item in app.subheader])
                    desk = app.segmented_control(key="sector_view")
                    self.assertEqual(desk.options, ["啟動研究", "機會與追蹤", "倉位試算"])
                    desk.set_value("機會與追蹤").run()
                    self.assertFalse(app.exception)
                    self.assertTrue(any("尚未有研究紀錄" in notice.value for notice in app.info))
                    _button(app, "返回助手的深度研究").click().run()
                    self.assertFalse(app.exception)
                    self.assertEqual(app.title[0].value, "助手")
                    self.assertEqual(app.segmented_control(key="agent_conversation_mode").value, "研究任務")
                    self.assertEqual(app.selectbox(key="research_task_selection").value, "new")
                    self.assertNotIn("ew_deep_kind", app.session_state)
                    self.assertNotIn("sector_from_deep_research", app.session_state)

    def test_normal_entry_and_primary_workspaces_in_both_languages(self):
        with (patch.object(chat_ui, "_api", return_value=[]),
              patch("winter_agents.vibe_paper_desk.records", return_value=[]),
              patch("winter_agents.a1.list_editions", return_value=[])):
            app = AppTest.from_file(str(ROOT / "engine" / "winter_app.py"), default_timeout=45).run()
            self.assertFalse(app.exception)
            app.sidebar.button(key="workspace-destination-Agent 對話").click().run()
            self.assertEqual(app.title[0].value, "助手")
            keys = ["workspace-destination-Agent 對話", "workspace-destination-研究成果",
                    "ew_settings_link", "ew_library_link"]
            self.assertEqual([app.button(key=key).label for key in keys], ["助手", "研究成果", "設定", "知識庫"])
            app.selectbox(key="lang").set_value("English").run()
            self.assertEqual(app.title[0].value, "Assistant")
            self.assertEqual([app.button(key=key).label for key in keys],
                             ["Assistant", "Research results", "Settings", "Knowledge library"])
            app.session_state["workspace"] = "投資分析"
            app.run()
            self.assertFalse(app.exception)
            self.assertIn("Discover opportunities", app.segmented_control(key="ew_market_group").options)
            self.assertIn("Analyst personas (13)", [item.value for item in app.subheader])
            _button(app, "Ask the investment analysis department").click().run()
            self.assertEqual(app.selectbox(key="winter_agent_route").value, "a1")
            app.session_state["workspace"] = "策略審批"
            app.run()
            self.assertFalse(app.exception)
            self.assertEqual([item.value for item in app.title], ["Risk control"])
            self.assertFalse(app.main.text_input or app.main.number_input or app.main.button or app.main.markdown)

    def test_local_backtests_can_queue_a_candidate_without_an_execution_agent(self):
        from tests.strategy_prices import strategy_prices
        self.enterContext(strategy_prices())
        with tempfile.TemporaryDirectory() as tmp:
            self.enterContext(patch("winter_agents.strategy_library.a1", SimpleNamespace(PRIVATE=Path(tmp))))
            coordinator = Coordinator(Path(tmp), start_worker=False)
            self.addCleanup(coordinator.close)

            def transport(path, payload=None):
                if path == API:
                    return coordinator.workflow.snapshot()
                if path.startswith("/api/v1/departments/paper?"):
                    self.assertIsNone(payload)
                    return []
                if path.startswith(API + "/"):
                    return getattr(coordinator.workflow, path.rsplit("/", 1)[1])(**payload)
                if path == "/api/v1/conversations":
                    return coordinator.create_conversation(payload["title"])
                if path == "/api/v1/jobs":
                    self.assertIs(payload["options"]["allow_paid"], False)
                    job = coordinator.submit(**payload)
                    coordinator.run_once()
                    return job
                return coordinator.get_job(path.rsplit("/", 1)[1])

            with (patch.object(chat_ui, "_api", side_effect=transport),
                  patch("winter_agents.vibe_paper_desk.records", return_value=[])):
                app = AppTest.from_string(
                    "import streamlit as st\nfrom winter_agents.department_ui import show_department\n"
                    "page = st.radio('Workspace', ['策略版本', '策略執行'])\nshow_department(page)",
                    default_timeout=40,
                ).run()
                for target in (25.0, 10.0):
                    app.selectbox(key="department_symbol").set_value("XLE")
                    app.number_input(key="department_target").set_value(target)
                    _button(app, "執行本機回測").click().run()
                    self.assertFalse(app.exception)
                    self.assertFalse(app.error, [e.value for e in app.error])
                versions = coordinator.workflow.snapshot()["versions"]
                self.assertEqual(len(versions), 2)
                app.selectbox(key="department_candidate").set_value(versions[0]["id"]).run()
                _button(app, "保存為候選版本").click().run()
                self.assertFalse(app.exception)
                updated = coordinator.workflow.snapshot()["versions"][0]
                self.assertEqual(updated["state"], "selected")
                self.assertIsNone(updated["review"])
                app.radio[0].set_value("策略執行").run()
                self.assertFalse(app.exception)
                self.assertFalse(coordinator.workflow.snapshot()["executors"])
                self.assertFalse(app.button)

    def test_handoff_opens_the_requested_workspace(self):
        job = {"id": "j", "route": "risk", "status": "completed", "departments": ["risk"]}
        message = {"id": 12, "role": "assistant", "agent": "Risk", "content": "已交風控部",
                   "job_id": "j", "artifact": {"type": "department_handoff", "workspace": "策略審批", "version_id": "v3"}}
        def transport(path):
            if path.endswith("/jobs"):
                return [job]
            if path.endswith("/messages"):
                return [message]
            return []
        with patch.object(chat_ui, "_api", side_effect=transport):
            app = AppTest.from_string("from winter_agents.chat_ui import _messages\n_messages('c')").run()
            self.assertFalse(app.exception)
            self.assertEqual(app.chat_message[0].caption[0].value, "風控經理")
            _button(app, "開啟風控部").click().run()
            self.assertEqual(app.session_state["workspace"], "策略審批")
            self.assertEqual(app.session_state["department_requested_version"], "v3")
