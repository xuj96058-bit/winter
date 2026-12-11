import tempfile
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest
from winter_agents import a1, chat_ui, research_budget
from winter_agents.coordinator import Coordinator, LOCAL_RESEARCH_MODEL


class LocalResearchSelectionTests(unittest.TestCase):
    def test_replay_and_continuation_keep_local_provider_at_zero_budget(self):
        tasks = []

        def research(task, _progress):
            tasks.append(task)
            return dict(type="report", summary="Test analysis", status="completed", evidence=[])

        with tempfile.TemporaryDirectory() as folder, patch("winter_agents.coordinator._environment_connection",
                side_effect=AssertionError("unexpected cloud provider lookup")):
            coordinator = Coordinator(folder, a1_runner=research, start_worker=False)
            self.addCleanup(coordinator.close)
            cid = coordinator.create_conversation()["id"]
            research_budget.set_task_limit(0, folder)
            options = dict(research_provider="local_qwen", autonomous_research=True)
            first = coordinator.submit(cid, "最近有什麽推薦的股票？", options=options,
                                       request_id="local-1", research_api_key="test-only", strategy_api_key="test-only")
            retry = coordinator.submit(cid, "最近有什麽推薦的股票？", options=options, request_id="local-1")
            self.assertEqual(retry["id"], first["id"])
            self.assertTrue(coordinator.run_once())
            reply = coordinator.get_job(first["id"])
            self.assertEqual(reply["status"], "completed", reply["error"])
            second = coordinator.submit(cid, "再研究個股的盈利", route="a1",
                    options=dict(autonomous_research=True, continue_result_id=first["id"]))
            self.assertTrue(coordinator.run_once())
            self.assertEqual(coordinator.get_job(second["id"])["status"], "completed")
            self.assertEqual(len(tasks), 2)
            for task in tasks:
                self.assertEqual(task["options"]["research_provider"], "local_qwen")
                self.assertEqual(task["options"]["research_model"], LOCAL_RESEARCH_MODEL)
                self.assertEqual(task["options"]["research_mode"], "investment_research")
                self.assertFalse(task["options"]["allow_paid"])
                self.assertNotIn("research_api_key", task)
            self.assertEqual(reply["research_budget"]["charged_upper_usd"], 0)
            self.assertEqual(reply["research_budget"]["reserved_usd"], 0)

    def test_local_report_entry_strips_ambient_credentials(self):
        options = dict(research_provider="local_qwen")
        with patch("winter_agents.native_research.run_native_research", return_value={"status":"ok"}) as runner:
            a1.run_report(dict(question="研究個股", options=options, research_api_key="test-only"), lambda *_: None)
        task = runner.call_args.args[0]
        self.assertFalse(task["options"]["allow_paid"])
        self.assertEqual(task["options"]["research_mode"], "investment_research")
        self.assertNotIn("research_api_key", task)

    def test_streamlit_submission_uses_the_selected_model_without_any_cloud_key(self):
        submitted = []
        job = dict(id="job-ui", status="completed", question="近期可研究哪些股票？",
                   route="a1", routing={}, options={})

        def api(path, payload=None, **keys):
            if path == "/api/v1/conversations":
                return {"id":"chat-ui"} if payload else ([dict(id="chat-ui", title="Review")] if submitted else [])
            if path == "/api/v1/jobs":
                submitted.append((dict(payload), keys))
                job["options"] = payload["options"]
                return job
            if path.endswith("/jobs"):
                return [job]
            if path.endswith("/messages"):
                return []
            raise AssertionError(path)

        with patch.object(chat_ui, "_api", api), patch.object(a1, "list_editions", return_value=[]), \
             patch.object(research_budget, "task_limit", return_value=0):
            app = AppTest.from_string("import streamlit as st\nfrom winter_agents.chat_ui import show_commander\n"
                "st.session_state['ai_provider']='openai'\nst.session_state['ai_api_key']='test-only'\n"
                "show_commander(openai_key='test-only', research_model='gpt-6.2-sol', autonomous=True)").run()
            picker = app.selectbox(key="winter_research_provider_new")
            self.assertEqual(picker.value, "openai")
            picker.set_value("local_qwen").run()
            app.chat_input[0].set_value(job["question"]).run()
            self.assertFalse(app.exception)
            self.assertEqual(app.selectbox(key="winter_research_provider_chat-ui").value, "local_qwen")
            self.assertEqual(len(submitted), 1)
            draft, keys = submitted[0]
            self.assertEqual(draft["options"]["research_model"], LOCAL_RESEARCH_MODEL)
            self.assertEqual(draft["options"]["research_provider"], "local_qwen")
            self.assertEqual(keys, {"research_key": None})
