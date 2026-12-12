"""Assistant drafts enter the department library through their existing saved identities."""
import tempfile
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from winter_agents import strategy_department_page as page
from winter_agents.coordinator import Coordinator


class AssistantStrategyLibraryTests(unittest.TestCase):
    def setUp(self):
        from tests.strategy_prices import strategy_prices
        self.enterContext(strategy_prices())
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.coordinator = Coordinator(root, start_worker=False)
        self.addCleanup(self.coordinator.close)
        self.cid = self.coordinator.create_conversation()["id"]
        self.enterContext(patch.object(page.vibe_reports, "history", return_value=[]))
        self.enterContext(patch.object(page.factor_idea_drafts, "history", return_value=[]))
        self.enterContext(patch.object(page.chat_ui, "_api", side_effect=self.api))

    def api(self, path):
        if path == page.department_ui.API:
            return self.coordinator.workflow.snapshot()
        if path.endswith("?department=strategy"):
            return self.coordinator.department_results("strategy")
        if path.startswith("/api/v1/jobs/"):
            return self.coordinator.get_job(path.rsplit("/", 1)[1])
        raise AssertionError(path)

    def draft(self):
        job = self.coordinator.submit(self.cid, "XLE 雙均線(5,20)，金叉買入，死叉賣出",
                                      as_of="2026-10-16", options={"allow_paid":False})
        self.assertTrue(self.coordinator.run_once())
        return job["id"]

    def test_saved_assistant_draft_is_searchable_runnable_and_returns_to_its_source(self):
        identifier = self.draft()
        items = page._strategy_items()
        self.assertEqual(list(items), [identifier])
        row = page.resolve_strategy_record(identifier, items[identifier][2])
        self.assertEqual(row["method"], "custom_rules_v1")
        self.assertEqual(row["rule_spec"]["entry"]["kind"], "sma_cross")
        self.assertEqual(row["conversation_id"], self.cid)
        app = AppTest.from_string("from winter_agents.strategy_department_page import _strategies\n_strategies()").run()
        self.assertFalse(app.exception)
        self.assertFalse(app.text_area)
        self.assertEqual(app.selectbox(key="dept-strategy-id").value, identifier)
        self.assertEqual(app.button(key="dept-strategy-run").label, "設定回測")
        app.button(key="dept-strategy-source").click().run()
        self.assertEqual(app.query_params["conversation"], self.cid)
        self.assertEqual(app.session_state["winter_followup_result"], (self.cid, identifier))

    def test_promoted_draft_points_to_existing_version(self):
        identifier = self.draft()
        self.coordinator.submit(self.cid, "確認並回測", options={"confirm_draft_id":identifier, "allow_paid":False})
        self.assertTrue(self.coordinator.run_once())
        version, = self.coordinator.workflow.snapshot()["versions"]
        items = page._strategy_items()
        self.assertEqual(list(items), [version["id"]])
        self.assertEqual(items[version["id"]][2]["source_job_id"], identifier)
        app = AppTest.from_string("""
import streamlit as st
from winter_agents.chat_ui import _strategy_library_link
from winter_agents.strategy_department_page import _strategies
if st.session_state.get("workspace") == "策略開發部":
    _strategies()
else:
    _strategy_library_link({"draft_job_id":st.session_state["origin"]}, "test")
""")
        app.session_state["origin"] = identifier
        app.run().button(key="library-draft-test").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.selectbox(key="dept-strategy-id").value, version["id"])
        with patch.object(page.chat_ui, "_api", return_value={"result":{"strategy_draft":{
                "type":"source_unavailable", "status":"unavailable", "summary":"Source unavailable"}}}):
            projected = page.resolve_strategy_record(version["id"], items[version["id"]][2])
        self.assertNotIn("rule_spec", projected)
        self.assertNotIn("method", projected)
        self.assertEqual(projected["backtest_unavailable"], "Source unavailable")

    def test_selected_draft_with_unavailable_source_or_waiting_for_events_has_no_rules(self):
        identifier = self.draft()
        row = page._strategy_items()[identifier][2]
        for artifact in ({"type":"source_unavailable", "summary":"Missing source"},
                         {"type":"strategy_draft", "draft_job_id":identifier, "status":"clarify",
                          "research_design":{"symbol":"NVDA"}, "design_status":"awaiting_event_data"}):
            with self.subTest(artifact=artifact), patch.object(page.chat_ui, "_api", return_value={
                    "result":{"strategy_draft":artifact}}):
                resolved = page.resolve_strategy_record(identifier, row)
                self.assertEqual(resolved["assistant_artifact"], artifact)
                self.assertNotIn("rule_spec", resolved)
                self.assertNotIn("method", resolved)
