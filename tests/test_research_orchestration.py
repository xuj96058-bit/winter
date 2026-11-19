import json
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from winter_agents.coordinator import Coordinator


class ResearchOrchestrationTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.seen = []
        self.status = "completed"
        self.c = Coordinator(temp.name, a1_runner=self.research,
                             a3_runner=lambda *_: self.fail("no backtest expected"), start_worker=False)
        self.addCleanup(self.c.close)
        self.cid = self.c.create_conversation()["id"]

    def research(self, task, progress):
        self.seen.append(task.get("research_api_key"))
        return {"source_mode":"investment_research", "status":self.status, "summary":"研究紀錄",
                "title":"Earlywinter 完整投資研判", "native_run_id":"test-ref"}

    def submit(self, question="你最近有什麽投資方向", route="auto"):
        return self.c.submit(self.cid, question, route=route, research_api_key="ephemeral-test-marker",
                             options={"research_mode":"investment_research", "allow_paid":True, "max_usd":3})

    def test_connection_is_used_once_and_display_is_projected_at_read(self):
        job = self.submit()
        self.c.run_once()
        self.assertEqual(self.seen, ["ephemeral-test-marker"])
        self.assertNotIn(job["id"], self.c._research_keys)
        with self.c._db() as db:
            dump = "\n".join(db.iterdump())
        self.assertNotIn("ephemeral-test-marker", dump)
        with patch("winter_agents.native_research.project_native_artifact",
                   side_effect=lambda a: dict(a, summary="查閱當刻已核准的研究內容")):
            self.assertIn("已核准", self.c.get_job(job["id"])["result"]["a1"]["summary"])
            self.assertIn("已核准", self.c.list_messages(self.cid)[-1]["content"])
        self.assertNotIn("ephemeral-test-marker", json.dumps(self.c.get_trace(job["trace_id"])))
        followup = self.submit("用了哪些來源？")
        self.assertEqual(followup["route"], "chat")
        self.c.run_once()
        self.assertEqual(len(self.seen), 1)

    def test_incomplete_analyst_keeps_receipt_and_stops_before_a3(self):
        self.status = "incomplete"
        job = self.submit(route="a1_a3")
        self.c.run_once()
        result = self.c.get_job(job["id"])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["result"]["a1"]["status"], "incomplete")
        self.assertEqual([e["status"] for e in self.c.get_trace(job["trace_id"])["messages"]], ["pending","incomplete"])
