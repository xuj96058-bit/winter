import tempfile
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest
from winter_agents import a1, chat_ui, research_budget
from winter_agents.coordinator import Coordinator


class CloudProviderSelectionTests(unittest.TestCase):
    def test_old_provider_does_not_trigger_a_request(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        c = Coordinator(folder, start_worker=False)
        self.addCleanup(c.close)
        cid = c.create_conversation()["id"]
        with patch("winter_agents.coordinator._environment_connection",side_effect=AssertionError("ambient credential")):
            for paid in (True,False):
                with self.assertRaisesRegex(ValueError, "research_provider"):
                    c.submit(cid, "研究個股", options=dict(research_provider="local_qwen",allow_paid=paid),
                             research_api_key="test-only")
        with patch("winter_agents.native_research.run_native_research") as runner:
            with self.assertRaisesRegex(ValueError, "research_provider"):
                a1.run_report(dict(question="研究個股", options=dict(research_provider="local_qwen"),
                                   research_api_key="test-only"), lambda *_: None)
            runner.assert_not_called()

    def test_streamlit_submission_uses_cloud_model_name_but_no_key_at_zero_budget(self):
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
            self.assertFalse(any((w.key or "").startswith("winter_research_provider_") for w in app.selectbox))
            app.chat_input[0].set_value(job["question"]).run()
            self.assertFalse(app.exception)
            self.assertEqual(len(submitted), 1)
            draft, keys = submitted[0]
            self.assertEqual(draft["options"]["research_model"], "gpt-6.2-sol")
            self.assertFalse(draft["options"]["allow_paid"])
            self.assertEqual(keys, {"research_key": None})
