import tempfile
import unittest
from unittest.mock import Mock

from winter_agents.coordinator import Coordinator


class ResearchFollowupTests(unittest.TestCase):
    invite = "你可以聯係到新聞agent嗎"

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="winter-followup-")
        self.addCleanup(temp.cleanup)
        self.root = temp.name
        self.a1 = Mock(return_value={"title": "公司研究", "source_report_id": "edition-123"})
        self.a3 = Mock(return_value={"title": "回測結果"})
        self.coordinator = self.open_coordinator()

    def open_coordinator(self):
        coordinator = Coordinator(self.root, a1_runner=self.a1, a3_runner=self.a3, start_worker=False)
        self.addCleanup(coordinator.close)
        return coordinator

    def conversation(self):
        return self.coordinator.create_conversation()["id"]

    def send(self, cid, question, **options):
        job = self.coordinator.submit(cid, question, **options)
        self.assertTrue(self.coordinator.run_once())
        finished = self.coordinator.get_job(job["id"])
        self.assertEqual(finished["status"], "completed", finished.get("error"))
        return finished

    def test_screenshot_sequence_delivers_actual_question_to_a1(self):
        cid = self.conversation()
        self.assertEqual(self.send(cid, self.invite)["route"], "chat")
        self.a1.assert_not_called()
        question = "中芯國際,值得買入嗎"
        job = self.send(cid, question)
        self.assertEqual(job["route"], "a1")
        self.a1.assert_called_once()
        task = self.a1.call_args.args[0]
        self.assertEqual((task["conversation_id"], task["question"]), (cid, question))
        self.assertEqual(self.coordinator.list_messages(cid)[-1]["agent"], "A1")
        self.a3.assert_not_called()

    def test_bare_subjects_answer_the_invitation_after_reopening(self):
        for subject in ("0293.HK", "海底撈", "晶圓代工產能利用率"):
            with self.subTest(subject=subject):
                cid = self.conversation()
                self.send(cid, self.invite)
                self.coordinator.close()
                self.coordinator = self.open_coordinator()
                self.assertEqual(self.send(cid, subject)["route"], "a1")
                self.assertEqual(self.a1.call_args.args[0]["question"], subject)

    def test_buy_decision_questions_do_not_require_a_previous_invitation(self):
        for question in ("中芯國際,值得買入嗎", "Is MSFT worth buying?"):
            with self.subTest(question=question):
                self.assertEqual(self.send(self.conversation(), question)["route"], "a1")
                self.assertEqual(self.a1.call_args.args[0]["question"], question)

    def test_implicit_buy_question_uses_only_this_conversations_prior_research(self):
        cid = self.conversation()
        self.send(cid, self.invite)
        self.send(cid, "中芯國際")
        followup = "那值得買入嗎？"
        self.assertEqual(self.send(cid, followup)["route"], "a1")
        task = self.a1.call_args.args[0]
        self.assertEqual(task["question"], followup)
        self.assertEqual(task["prior_research_question"], "中芯國際")
        self.assertEqual(self.send(self.conversation(), followup)["route"], "a1")
        self.assertFalse(self.a1.call_args.args[0].get("prior_research_question"))

    def test_followup_invitation_is_local_to_the_conversation(self):
        invited, other = self.conversation(), self.conversation()
        self.send(invited, self.invite)
        bare_subject = "晶圓代工產能利用率"
        self.assertEqual(self.send(other, bare_subject)["route"], "chat")
        self.a1.assert_not_called()
        self.assertEqual(self.send(invited, bare_subject)["route"], "a1")
        self.a1.assert_called_once()

    def test_cancel_greeting_and_order_are_not_topics(self):
        for question in ("取消", "不用分析了", "你好", "幫我下單買入中芯國際 100 股", "買入中芯國際100股"):
            with self.subTest(question=question):
                cid = self.conversation()
                self.send(cid, self.invite)
                self.assertEqual(self.send(cid, question)["route"], "chat")
                if question == "取消":
                    self.assertEqual(self.send(cid, "晶圓代工產能利用率")["route"], "chat")
        self.a1.assert_not_called()
        self.a3.assert_not_called()

    def test_invitation_yields_to_existing_artifact_and_explicit_routes(self):
        cid = self.conversation()
        report = self.send(cid, "分析能源板塊")
        self.send(cid, self.invite)
        source = self.send(cid, "用的是哪一份週報？")
        self.assertEqual(source["route"], "chat")
        self.assertIn("edition-123", source["result"]["chat"])
        self.send(cid, self.invite)
        pinned = self.send(cid, "回測剛才的價格假設")
        self.assertEqual((pinned["route"], pinned["report_job_id"]), ("a3", report["id"]))
        self.send(cid, self.invite)
        manual = self.send(cid, "中芯國際,值得買入嗎", route="chat")
        self.assertEqual(manual["route"], "chat")
        self.a1.assert_called_once()
        self.a3.assert_called_once()

    def test_company_research_source_followup_names_the_company_evidence(self):
        self.a1.return_value = {
            "title": "公司研究", "source_mode": "company_research", "as_of": "2026-11-19",
            "evidence": [{"title": "公司季度業績公告"}, {"title": "公司中期報告"}],
        }
        cid = self.conversation()
        self.send(cid, "中芯國際,值得買入嗎")
        source = self.send(cid, "用了哪些來源？")
        self.assertEqual(source["route"], "chat")
        self.assertIn("公司季度業績公告", source["result"]["chat"])
        self.assertIn("公司中期報告", source["result"]["chat"])
        self.assertNotIn("週報版本", source["result"]["chat"])
        self.a1.assert_called_once()


if __name__ == "__main__":
    unittest.main()
