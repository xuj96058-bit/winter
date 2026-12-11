import tempfile
import unittest
from unittest.mock import Mock

from winter_agents.coordinator import Coordinator


class AgentCapabilityChatTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="winter-capability-")
        self.addCleanup(temp.cleanup)
        self.a1 = Mock(return_value={"title": "能源研報", "source_report_id": "energy-archive"})
        self.a3 = Mock(return_value={"title": "回測結果"})
        self.coordinator = Coordinator(temp.name, a1_runner=self.a1, a3_runner=self.a3, start_worker=False)
        self.addCleanup(self.coordinator.close)
        self.conversation = self.coordinator.create_conversation()["id"]

    def send(self, question):
        submitted = self.coordinator.submit(self.conversation, question)
        self.assertTrue(self.coordinator.run_once())
        job = self.coordinator.get_job(submitted["id"])
        self.assertEqual(job["status"], "completed")
        return job

    def test_agent_contact_question_gets_a5_answer_without_a_report(self):
        cases = (
            ("你可以聯係到新聞agent嗎", "新聞收集經理", "新聞"),
            ("你可以聯繫到新聞agent嗎", "新聞收集經理", "新聞"),
            ("Can you contact the news agent?", "新聞收集經理", "新聞"),
            ("回測 Agent 現在可用嗎？", "策略開發經理", "回測"),
            ("Is the backtest agent available?", "策略開發經理", "回測"),
        )
        for question, agent, capability in cases:
            with self.subTest(question=question):
                job = self.send(question)
                self.assertEqual(job["route"], "chat")
                self.assertEqual(set(job["result"]), {"chat"})
                reply = self.coordinator.list_messages(self.conversation)[-1]
                self.assertEqual(reply["agent"], "A5")
                self.assertIn(agent, reply["content"])
                self.assertIn(capability, reply["content"])
                self.assertIsNone(reply["artifact"])
        self.a1.assert_not_called()
        self.a3.assert_not_called()

    def test_capability_question_between_report_and_backtest_keeps_original_report(self):
        report_job = self.send("你可以聯絡新聞 Agent 幫我分析能源板塊嗎？")
        self.assertEqual(report_job["route"], "a1")
        self.a1.assert_called_once()
        capability = self.send("你可以聯繫到新聞agent嗎")
        self.assertEqual(capability["route"], "chat")
        self.assertNotIn("energy-archive", capability["result"]["chat"])
        self.a1.assert_called_once()
        self.a3.assert_not_called()

        backtest_job = self.send("回測剛才的價格假設")
        self.assertEqual(backtest_job["report_job_id"], report_job["id"])
        self.assertEqual(self.a3.call_args.args[0]["report"], self.a1.return_value)

    def test_politely_asking_the_backtest_agent_to_act_still_dispatches_it(self):
        job = self.send("你可以請回測 Agent 幫我回測 XLE 嗎？")
        self.assertEqual(job["route"], "a3")
        self.a3.assert_called_once()
        self.a1.assert_not_called()


if __name__ == "__main__":
    unittest.main()
