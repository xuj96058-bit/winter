"""Exercise Winter's normal assistant entry point using isolated histories and transports."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from winter_agents import intent, local_chat
from winter_agents.coordinator import Coordinator


class AssistantConversationTests(unittest.TestCase):
    def setUp(self):
        engine = Path(intent.__file__).resolve().parents[1] / "engine"
        self.enterContext(patch.object(sys, "path", [str(engine / "src"), str(engine),
                                                    str(engine / "vendor/ndxbots/src"), *sys.path]))
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.coordinator = Coordinator(folder, start_worker=False)
        self.addCleanup(self.coordinator.close)
        self.cid = self.coordinator.create_conversation()["id"]
        self.local = self.enterContext(patch.object(local_chat, "answer", return_value="A locally written answer."))
        self.post = self.enterContext(patch.object(intent, "_post", side_effect=AssertionError("Unexpected cloud call")))
        self.enterContext(patch("winter_agents.coordinator._environment_connection", return_value=None))

    def send(self, question, *, cid=None, paid=False, language="zh-Hant"):
        job = self.coordinator.submit(cid or self.cid, question,
                                      options=dict(autonomous_research=True, allow_paid=paid, max_usd=3,
                                                   output_language=language, research_model="gpt-6.2-sol"),
                                      research_api_key="test-only-connection" if paid else None)
        self.assertTrue(self.coordinator.run_once())
        job = self.coordinator.get_job(job["id"])
        self.assertEqual(job["status"], "completed", job.get("error"))
        return job

    def test_exact_capability_questions_answer_directly_without_model_cost(self):
        model = self.send("現在跟我對話 的是什麽模型", paid=True)["result"]["chat"]
        self.assertIn("gpt-6.2-sol", model["markdown"])
        self.assertIn("本機設定", model["markdown"])
        self.assertEqual(model["source_mode"], "assistant_rules")
        strategy = self.send("你可以根據我的語言去生成一個策略嗎")["result"]
        self.assertEqual(set(strategy), {"chat"})
        self.assertIn("買入條件", strategy["chat"]["markdown"])
        self.assertEqual(self.coordinator.list_messages(self.cid)[-1]["content"], strategy["chat"]["markdown"])
        self.local.assert_not_called()
        self.post.assert_not_called()

    def test_cloud_chat_generates_and_routes_once_and_follows_its_prior_answer(self):
        def response(body, _key):
            payload = json.loads(body)
            self.assertFalse(payload["store"])
            self.assertEqual(payload["model"], "gpt-6.2-sol")
            self.assertEqual(len(payload["tools"]), 1)
            answer = "Think of a sample as a smaller set drawn from a population."
            args = dict(intent="chat", reason="An explanation was requested.", answer=answer,
                        reference_job_id="", followup=False, question="")
            return dict(status="completed", model="gpt-6.2-sol", service_tier="default",
                        output=[dict(type="function_call", name="classify_winter_request", call_id="call_1",
                                     arguments=json.dumps(args))], usage=dict(input_tokens=150, output_tokens=70))
        self.post.side_effect = response
        first = self.send("What is a random sample?", paid=True, language="en")
        chat = first["result"]["chat"]
        self.assertEqual(chat["source_mode"], "model_chat")
        self.assertEqual(chat["answer_model"], "gpt-6.2-sol")
        self.assertEqual(self.coordinator.list_messages(self.cid)[-1]["content"], chat["markdown"])
        self.assertGreater(first["routing"]["cost_usd"], 0)
        self.post.assert_called_once()
        self.send("Can you give me an example?", paid=True, language="en")
        context = json.loads(json.loads(self.post.call_args.args[0])["input"])
        self.assertEqual(context["recent_turns"][-1]["chat_answer"], chat["markdown"])
        self.assertEqual(self.post.call_count, 2)
        self.local.assert_not_called()

    def test_offline_followup_uses_own_chat_only_and_identifies_previous_model(self):
        foreign = self.coordinator.create_conversation()["id"]
        self.send("What is a sample?", cid=foreign)
        self.send("什麼是回測？")
        self.assertEqual(self.local.call_args.kwargs["history"], [])
        followup = self.send("可以舉個例子嗎？")["result"]["chat"]
        self.assertEqual(followup["source_mode"], "local_chat")
        history = self.local.call_args.kwargs["history"]
        self.assertEqual([turn["question"] for turn in history], ["什麼是回測？"])
        self.assertEqual(history[0]["answer"], "A locally written answer.")
        identity = self.send("剛才的回答是由哪個模型生成的？")["result"]["chat"]
        self.assertIn(followup["answer_model"], identity["markdown"])
        self.assertIn("上一則", identity["markdown"])
        self.post.assert_not_called()

    def test_local_failure_reports_unavailability_without_research_or_paid_retry(self):
        self.local.return_value = None
        saved = self.send("How are a median and a mean different?", language="en")
        chat = saved["result"]["chat"]
        self.assertEqual(set(saved["result"]), {"chat"})
        self.assertEqual(chat["status"], "incomplete")
        self.assertIn("could not return an answer", chat["markdown"])
        self.post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
