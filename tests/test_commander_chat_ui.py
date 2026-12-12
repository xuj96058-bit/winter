import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from winter_agents import chat_ui
from winter_agents.coordinator import Coordinator


class CommanderChatUiTests(unittest.TestCase):
    def test_existing_summary_preference_uses_full_a1_from_chat_input(self):
        question = "納斯達克現在開始定投怎麽樣"
        answer = "這是測試研判結果。"
        ambiguous = "混在一起看看"
        clarification = "你想比較哪些標的？"
        synthetic_key = "test-only-session-connection"
        tasks = []
        requests = []

        def research(task, _progress):
            tasks.append(task)
            return {"type": "report", "summary": answer}

        def classify(question, history, api_key, *, max_usd, model):
            self.assertEqual(api_key, synthetic_key)
            self.assertEqual(model, "gpt-6.2-sol")
            if question == ambiguous:
                return {"intent": "clarify", "reason": "需要比較對象", "question": clarification,
                        "reference_job_id": "", "followup": False, "cost_usd": 0.004}
            return {"intent": "research", "reason": "評估此時開始定投", "question": "",
                    "reference_job_id": "", "followup": False, "cost_usd": 0.004}

        with tempfile.TemporaryDirectory() as folder:
            commander = Coordinator(Path(folder), a1_runner=research, intent_classifier=classify, start_worker=False)
            try:
                def transport(request, *, timeout):
                    path = request.selector
                    body = json.loads(request.data) if request.data else None
                    requests.append(request)
                    if path == "/api/v1/conversations":
                        result = commander.create_conversation(**body) if body else commander.list_conversations()
                    elif path == "/api/v1/jobs":
                        key = request.get_header("X-winter-research-key")
                        result = commander.submit(**body, research_api_key=key)
                        commander.run_once()
                    else:
                        _, _, _, resource, ident, collection = path.split("/")
                        reader = {
                            ("conversations", "jobs"): commander.list_jobs,
                            ("conversations", "messages"): commander.list_messages,
                            ("jobs", "events"): commander.list_events,
                        }[(resource, collection)]
                        result = reader(ident)
                    return io.BytesIO(json.dumps(result).encode())

                with (patch.object(chat_ui, "build_opener") as opener,
                      patch.object(chat_ui, "BASE", "http://127.0.0.1:8766"),
                      patch("winter_agents.a1.list_editions", return_value=[])):
                    opener.return_value.open.side_effect = transport
                    app = AppTest.from_string(
                        f"from winter_agents.chat_ui import show_commander\nshow_commander(openai_key={synthetic_key!r}, research_model='gpt-6.2-sol')",
                        default_timeout=15,
                    )
                    app.session_state["winter_a1_research_depth"] = "summary"
                    app.run()
                    self.assertFalse(app.exception)
                    self.assertTrue(any("gpt-6.2-sol" in caption.value for caption in app.caption))
                    self.assertFalse(any(widget.key == "winter_a1_research_depth"
                                         for widget in [*app.selectbox, *app.radio, *app.segmented_control]))
                    consent = next(x for x in app.checkbox if str(x.key).startswith("winter_paid_turn_"))
                    self.assertFalse(consent.value)
                    consent.check().run()
                    app.chat_input(key="winter_a5_prompt").set_value(question).run()
                    self.assertFalse(app.exception)
                    consent = next(x for x in app.checkbox if str(x.key).startswith("winter_paid_turn_"))
                    self.assertFalse(consent.value)
                    consent.check().run()
                    app.chat_input(key="winter_a5_prompt").set_value(ambiguous).run()
                    self.assertFalse(app.exception)

                self.assertEqual(len(tasks), 1)
                self.assertEqual(tasks[0]["question"], question)
                self.assertEqual(tasks[0]["options"]["research_mode"], "investment_research")
                self.assertEqual(tasks[0]["options"]["research_model"], "gpt-6.2-sol")
                self.assertEqual(tasks[0]["research_api_key"], synthetic_key)
                self.assertEqual(app.query_params["conversation"], tasks[0]["conversation_id"])
                self.assertEqual([message.markdown[0].value for message in app.chat_message],
                                 [question, answer, ambiguous, clarification])
                self.assertEqual(app.chat_message[1].caption[0].value, "投資分析經理")
                self.assertEqual(app.chat_message[3].caption[0].value, "助手")
                self.assertTrue(any("等待你補充" in item.label for item in app.expander))
                posts = [request for request in requests if request.selector == "/api/v1/jobs"]
                self.assertEqual(len(posts), 2)
                for post in posts:
                    self.assertEqual(json.loads(post.data)["route"], "auto")
                    self.assertNotIn("research_mode", json.loads(post.data)["options"])
                for request in requests:
                    self.assertNotIn(synthetic_key.encode(), request.data or b"")
                    self.assertNotIn(synthetic_key, request.headers.values())
                    self.assertEqual(request.get_header("X-winter-research-key"),
                                     synthetic_key if request in posts else None)
            finally:
                commander.close()
