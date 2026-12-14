"""UI actions may prepare a draft or change views, never enable work implicitly."""
from pathlib import Path
from unittest import TestCase
from streamlit.testing.v1 import AppTest
from early_winter.workbench import navigation as nav

if __package__:
    from . import test_assistant_workspace_ui as assistant, test_auto_run_ui as auto
else:
    import test_assistant_workspace_ui as assistant
    import test_auto_run_ui as auto

APP = Path(__file__).resolve().parents[1] / "engine/winter_app.py"


class WinterNavigation(TestCase):
    def setup_app(self, factory):
        base = factory()
        self.addCleanup(base.doCleanups)
        base.setUp()
        app = AppTest.from_file(str(APP),default_timeout=40).run()
        self.assertFalse(app.exception)
        app.sidebar.button(key="workspace-destination-Agent 對話").click().run()
        return base, app

    def test_navigation_is_complete_and_unique(self):
        groups = [dest for _, items in nav.MAIN_GROUPS for dest,_ in items]
        self.assertCountEqual(groups, list(nav.MAIN_DESTINATIONS))

    def test_example_does_not_send_and_selection_loads_previous_conversation(self):
        base, app = self.setup_app(assistant.AssistantWorkspaceTests)
        for index in range(3):
            app.button(key=f"winter-prompt-{index}").click().run()
            self.assertFalse(app.exception)
            self.assertNotIn("conversation",app.query_params)
            self.assertEqual(base.requests,[])
        app.button(key="winter-recent-c").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.query_params["conversation"],"c")
        self.assertFalse(any(x.key=="winter-prompt-0" for x in app.button))
        self.assertEqual(base.requests,[])

    def test_view_status_then_manage_automation_is_read_only(self):
        base, app = self.setup_app(auto.AutoRunView)
        app.button(key="winter_auto_status").click().run()
        self.assertEqual(app.title[0].value,"自動運行")
        for _ in range(2):
            app.button(key="auto_open_unattended").click().run()
            self.assertFalse(app.exception)
            self.assertEqual(app.title[0].value,"模擬執行部")
            self.assertTrue(app.toggle(key="sim_unattended_control").value)
            self.assertEqual(app.segmented_control(key="auto-section").value,"status")
            app.segmented_control(key="auto-section").set_value("ledger").run()
            app.sidebar.button(key="workspace-destination-自動運行").click().run()
        self.assertEqual(base.writes,[])

    def test_changing_language_does_not_change_destination(self):
        base, app = self.setup_app(auto.AutoRunView)
        app.button(key="winter_auto_status").click().run()
        app.selectbox(key="lang").set_value("English").run()
        self.assertFalse(app.exception)
        self.assertEqual(app.title[0].value,"Automatic mode")
        self.assertEqual(app.button(key="auto_open_unattended").label,"Manage automation")
        self.assertEqual(app.query_params["view"],"auto-run")
        self.assertEqual(base.writes,[])
