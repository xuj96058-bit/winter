"""Step 7 acceptance tests: generalized dispatch, no Costco/QQQ hijack, 3-worker cross-conv parallelism, same-conv FIFO."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import tempfile
import threading
import time
import unittest

import runtime
runtime.configure(preserve_test_env=True)

from winter_agents import coordinator_store, research_budget
from winter_agents.coordinator import Coordinator


def _wait(coord: Coordinator, job_id: str, timeout: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = coord.get_job(job_id)
        if job["status"] in ("completed", "failed", "interrupted"):
            return job
        time.sleep(0.02)
    raise TimeoutError(job_id)


class TestStep7DispatchAndWorkers(unittest.TestCase):
    def test_costco_and_qqq_do_not_hijack_general_questions(self):
        with tempfile.TemporaryDirectory() as tmp:
            coord = Coordinator(Path(tmp), start_worker=False)
            try:
                cid = coord.create_conversation("general")["id"]
                j_costco = coord.submit(
                    cid, "Costco 會員續費率今年趨勢如何？",
                    options={"allow_paid": False, "autonomous_research": True},
                )
                j_qqq = coord.submit(
                    cid, "QQQ 和現金配置在降息週期怎麼看？",
                    options={"allow_paid": False, "autonomous_research": True},
                )
                j_unseen = coord.submit(
                    cid, "Lululemon 庫存週轉天數有沒有改善？",
                    options={"allow_paid": False, "autonomous_research": True},
                )
                self.assertNotEqual(j_costco["routing"].get("intent"), "costco_acceptance")
                self.assertNotEqual(j_qqq["routing"].get("intent"), "qqq_cash")
                self.assertNotEqual(j_unseen["routing"].get("intent"), "costco_acceptance")
            finally:
                coord.close()

    def test_three_workers_run_different_conversations_in_parallel_and_same_conversation_in_order(self):
        order_log = []
        active_lock = threading.Lock()
        active_convs = set()
        max_parallel = 0

        def runner(task, progress):
            nonlocal max_parallel
            cid = task["conversation_id"]
            with active_lock:
                # Same conversation must never run concurrently
                self.assertNotIn(cid, active_convs)
                active_convs.add(cid)
                max_parallel = max(max_parallel, len(active_convs))
            try:
                order_log.append(("start", cid, task["question"]))
                time.sleep(0.25)
                order_log.append(("end", cid, task["question"]))
                return {"type": "research", "title": task["question"], "summary": "ok"}
            finally:
                with active_lock:
                    active_convs.remove(cid)

        with tempfile.TemporaryDirectory() as tmp:
            coord = Coordinator(Path(tmp), a1_runner=runner, start_worker=True, worker_count=3)
            try:
                c1 = coord.create_conversation("conv1")["id"]
                c2 = coord.create_conversation("conv2")["id"]
                c3 = coord.create_conversation("conv3")["id"]
                j1a = coord.submit(c1, "c1-first", route="a1", options={"allow_paid": False, "research_mode": "archive"})
                j1b = coord.submit(c1, "c1-second", route="a1", options={"allow_paid": False, "research_mode": "archive"})
                j2 = coord.submit(c2, "c2-only", route="a1", options={"allow_paid": False, "research_mode": "archive"})
                j3 = coord.submit(c3, "c3-only", route="a1", options={"allow_paid": False, "research_mode": "archive"})

                done = [_wait(coord, j["id"]) for j in (j1a, j1b, j2, j3)]
                self.assertTrue(all(d["status"] == "completed" for d in done))
                self.assertGreaterEqual(max_parallel, 2)

                # Verify strict FIFO within c1
                c1_events = [(ev, q) for ev, cid, q in order_log if cid == c1]
                self.assertEqual(
                    c1_events,
                    [("start", "c1-first"), ("end", "c1-first"), ("start", "c1-second"), ("end", "c1-second")],
                )

                # Verify timings recorded for every job
                with coord._db() as db:
                    for j in (j1a, j1b, j2, j3):
                        t = coordinator_store.get_timings(db, j["id"])
                        self.assertIsNotNone(t.get("queue_ms"))
                        self.assertIsNotNone(t.get("execution_ms"))
            finally:
                coord.close()

    def test_three_workers_share_single_daily_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "winter_a5.sqlite3"
            t0 = datetime(2026, 12, 11, 4, 0, tzinfo=timezone.utc)
            wins = []
            lock = threading.Lock()

            def worker(idx):
                res = research_budget.reserve_paid_call(
                    db, job_id=f"wjob-{idx}", stage="a1", requested_usd=2.0, job_limit_usd=3.0, daily_limit_usd=5.0, now=t0
                )
                with lock:
                    if res is not None:
                        wins.append(res)

            threads = [threading.Thread(target=worker, args=(i,)) for i in range(3)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            # 3 workers asking for $2 each against $5 daily cap -> at most 2 succeed ($4 <= $5)
            self.assertEqual(len(wins), 2)


if __name__ == "__main__":
    unittest.main()
