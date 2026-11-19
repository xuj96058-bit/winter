import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor

from winter_agents.coordinator import Coordinator


class CoordinatorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="winter-coordinator-")
        self.addCleanup(self.temp.cleanup)
        self.calls = []
        self.coordinator = self.make_coordinator()
        self.conversation_id = self.coordinator.create_conversation()["id"]

    def make_coordinator(self, **kwargs):
        options = {"a1_runner": self.report, "a3_runner": self.backtest, "start_worker": False, **kwargs}
        coordinator = Coordinator(self.temp.name, **options)
        self.addCleanup(coordinator.close)
        return coordinator

    def report(self, task, progress):
        self.calls.append(("A1", task))
        progress({"stage": "sources", "message": "正讀取封存材料", "count": 1})
        return {"title": task["question"], "as_of": task["as_of"], "evidence_ids": ["origin-1"],
                "source_report_id": f"archive-{task['as_of']}"}

    def backtest(self, task, progress):
        self.calls.append(("A3", task))
        progress("compute", "計算回測", strategy="momentum")
        return {"title": "回測結果", "summary": "後段樣本的條件回報為 1.23%。",
                "report": task["report"], "rows": 30}

    def submit(self, question, **kwargs):
        return self.coordinator.submit(self.conversation_id, question, **kwargs)

    def test_handoff_to_a3_pins_a1_and_cutoff(self):
        report_job = self.submit("請寫港股研報", as_of="2026-11-16")
        backtest_job = self.submit("把剛才的假設拿去回測")
        self.submit("請寫另一份市場研報", as_of="2026-11-18")

        self.assertEqual(backtest_job["report_job_id"], report_job["id"])
        self.assertEqual(backtest_job["as_of"], "2026-11-16")
        self.assertTrue(self.coordinator.run_once())
        self.assertTrue(self.coordinator.run_once())
        finished = self.coordinator.get_job(backtest_job["id"])
        self.assertEqual(finished["status"], "completed")
        self.assertEqual(finished["result"]["a3"]["report"]["title"], "請寫港股研報")
        self.assertEqual(self.calls[1][1]["request"]["recipient"], "A3")
        self.assertEqual(self.calls[1][1]["request"]["payload"]["report_job_id"], report_job["id"])
        trace = self.coordinator.get_trace(finished["trace_id"])
        request, response = trace["messages"]
        self.assertEqual(request["msg_id"], response["correlation_id"])
        self.assertEqual(response["status"], "ok")
        events = self.coordinator.list_events(finished["id"])
        self.assertIsInstance(events[0]["id"], int)
        self.assertEqual([event["stage"] for event in events],
                         ["queued", "started", "dispatched", "compute", "step_completed", "completed"])

    def test_explicit_pin_targets_an_older_report_in_same_conversation(self):
        older = self.submit("舊市場研報", as_of="2026-11-14")
        self.submit("新市場研報", as_of="2026-11-16")
        self.assertTrue(self.coordinator.run_once())
        self.assertTrue(self.coordinator.run_once())

        job = self.submit("回測這份研報", options={"report_job_id": older["id"]})
        self.assertEqual(job["route"], "a3")
        self.assertEqual(job["as_of"], "2026-11-14")
        self.assertTrue(self.coordinator.run_once())
        completed = self.coordinator.get_job(job["id"])
        self.assertEqual(completed["result"]["a3"]["report"]["title"], "舊市場研報")

        other = self.coordinator.create_conversation()["id"]
        with self.assertRaisesRegex(ValueError, "指定的 A1"):
            self.coordinator.submit(other, "回測", options={"report_job_id": older["id"]})
        with self.assertRaisesRegex(ValueError, "僅適用於 A3"):
            self.submit("寫研報", route="a1", options={"report_job_id": older["id"]})
        with self.assertRaisesRegex(ValueError, "指定的 A1"):
            self.submit("回測", options={"report_job_id": job["id"]})

    def test_compound_and_standalone_quant(self):
        compound = self.submit("寫一份市場研報，再回測當中的假設")
        standalone = self.submit("請回測動能策略")
        self.assertEqual(compound["route"], "a1_a3")
        self.assertEqual(standalone["route"], "a3")
        self.assertTrue(self.coordinator.run_once())
        self.assertTrue(self.coordinator.run_once())
        finished = self.coordinator.get_job(compound["id"])
        self.assertEqual(finished["result"]["a3"]["report"], finished["result"]["a1"])
        self.assertIsNone(self.coordinator.get_job(standalone["id"])["result"]["a3"]["report"])
        messages = self.coordinator.list_messages(self.conversation_id)
        self.assertEqual([row["agent"] for row in messages if row["role"] == "assistant"], ["A1", "A3", "A3"])

    def test_descriptive_backtest_word_does_not_dispatch_a3(self):
        analysis = self.submit("分析能源 XLE 相對 SPY 的表現，提出可回測的價格假設")
        compound = self.submit("分析能源 XLE 相對 SPY 的表現，並回測價格假設")
        self.assertEqual(analysis["route"], "a1")
        self.assertEqual(compound["route"], "a1_a3")
        self.assertTrue(self.coordinator.run_once())
        self.assertEqual([call[0] for call in self.calls], ["A1"])

    def test_bare_backtest_pins_previous_report_but_new_symbol_stays_independent(self):
        report = self.submit("能源市場研究", as_of="2026-11-16")
        short = self.submit("回測")
        polite = self.submit("可以回測一下嗎？", options={"report_id": "archive-2026-11-16"})
        direct = self.submit("回測 XLF")
        self.assertEqual(short["report_job_id"], report["id"])
        self.assertEqual(polite["report_job_id"], report["id"])
        self.assertEqual(short["as_of"], "2026-11-16")
        self.assertIsNone(direct["report_job_id"])

    def test_artifact_followups_read_same_conversation_and_do_not_dispatch_agents(self):
        report = self.submit("請寫港股研報", as_of="2026-11-16")
        backtest = self.submit("回測")
        source = self.submit("用的是哪一份週報？")
        result = self.submit("剛才結果怎麼樣？")
        for _ in range(4):
            self.assertTrue(self.coordinator.run_once())
        self.assertEqual(source["route"], "chat")
        self.assertEqual(result["route"], "chat")
        source_reply = self.coordinator.get_job(source["id"])["result"]["chat"]
        result_reply = self.coordinator.get_job(result["id"])["result"]["chat"]
        self.assertIn("archive-2026-11-16", source_reply)
        self.assertIn("1.23%", result_reply)
        self.assertEqual([call[0] for call in self.calls], ["A1", "A3"])
        self.assertTrue(self.coordinator.get_job(report["id"])["result"]["a1"])
        self.assertTrue(self.coordinator.get_job(backtest["id"])["result"]["a3"])
        other = self.coordinator.create_conversation()["id"]
        isolated = self.coordinator.submit(other, "用的是哪一份週報？")
        self.assertTrue(self.coordinator.run_once())
        self.assertIn("暫時沒有", self.coordinator.get_job(isolated["id"])["result"]["chat"])

    def test_missing_report_cannot_fall_back_to_new_research(self):
        follow_up = self.submit("把剛才研報拿去回測")
        self.assertEqual(follow_up["route"], "a3")
        self.assertTrue(self.coordinator.run_once())
        finished = self.coordinator.get_job(follow_up["id"])
        self.assertEqual(finished["status"], "failed")
        self.assertIn("尚無可使用", finished["error"])
        self.assertEqual(self.calls, [])

    def test_idempotent_submit_and_shared_database(self):
        same_database = self.make_coordinator()
        def submit(coordinator):
            return coordinator.submit(self.conversation_id, "寫研報", request_id="test-request")

        with ThreadPoolExecutor(2) as pool:
            jobs = list(pool.map(submit, [self.coordinator, same_database]))
        self.assertEqual(jobs[0]["id"], jobs[1]["id"])
        self.assertEqual(len(self.coordinator.list_messages(self.conversation_id)), 1)
        with self.assertRaisesRegex(ValueError, "內容不同"):
            self.submit("寫另一份研報", request_id="test-request")
        self.assertTrue(same_database.run_once())
        self.assertFalse(self.coordinator.run_once())
        self.assertEqual(len(self.calls), 1)

    def test_abandoned_job_preserves_completed_a1_when_worker_recovers(self):
        def crash_once(task, progress):
            raise KeyboardInterrupt()

        worker = self.make_coordinator(a3_runner=crash_once)
        job = self.submit("寫研報並回測", route="a1_a3")
        with self.assertRaises(KeyboardInterrupt):
            worker.run_once()
        interrupted = self.coordinator.get_job(job["id"])
        self.assertEqual(interrupted["status"], "running")
        self.assertEqual(set(interrupted["result"]), {"a1"})
        self.assertFalse(self.coordinator.run_once())

        with self.coordinator._db(write=True) as db:
            db.execute("UPDATE jobs SET lease_until = 0 WHERE id = ?", (job["id"],))
        self.assertTrue(self.coordinator.run_once())
        finished = self.coordinator.get_job(job["id"])
        self.assertEqual(finished["status"], "completed")
        self.assertEqual([call[0] for call in self.calls], ["A1", "A3"])
        self.assertIn("resumed", [event["stage"] for event in self.coordinator.list_events(job["id"])])

    def test_running_worker_renews_lease(self):
        entered = threading.Event()
        release = threading.Event()

        def delayed(task, progress):
            entered.set()
            if not release.wait(4):
                raise ValueError("test worker release timed out")
            return self.report(task, progress)

        active = self.make_coordinator(a1_runner=delayed, start_worker=True, lease_seconds=1)
        job = self.submit("寫研報")
        try:
            self.assertTrue(entered.wait(2))
            time.sleep(1.2)
            self.assertFalse(self.coordinator.run_once())
        finally:
            release.set()
        deadline = time.monotonic() + 2
        while active.get_job(job["id"])["status"] == "running" and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(active.get_job(job["id"])["status"], "completed")
        self.assertEqual(len(self.calls), 1)

    def test_commander_envelope_roundtrip_and_jsonrpc(self):
        inbox = self.coordinator.handle_incoming
        reply = inbox({"msg_id": "external-msg", "trace_id": "external-trace",
                       "sender": "analyst", "recipient": "A5", "method": "research.submit",
                       "payload": {"conversation_id": self.conversation_id, "question": "寫研報"}})
        self.assertEqual(reply["correlation_id"], "external-msg")
        self.assertEqual(reply["trace_id"], "external-trace")
        self.assertEqual(reply["recipient"], "analyst")
        self.assertEqual(reply["status"], "ok")
        self.assertTrue(self.coordinator.run_once())
        job_id = reply["payload"]["result"]["id"]
        rpc = inbox({"jsonrpc": "2.0", "id": 42, "method": "task.get", "params": {"job_id": job_id}})
        self.assertEqual(rpc["id"], 42)
        self.assertEqual(rpc["result"]["status"], "completed")
        self.assertEqual(inbox({"jsonrpc": "2.0", "id": 1, "method": "missing"})["error"]["code"], -32601)


if __name__ == "__main__":
    unittest.main()
