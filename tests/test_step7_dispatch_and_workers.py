"""Step 7 acceptance tests: generalized dispatch, no Costco/QQQ hijack, 3-worker cross-conv parallelism, same-conv FIFO."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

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
        first_wave = threading.Barrier(3, timeout=10)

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
                if task["question"] != "c1-second":
                    first_wave.wait()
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
                self.assertEqual([(d["question"], d["status"], d["error"]) for d in done
                                  if d["status"] != "completed"], [])
                self.assertEqual(max_parallel, 3)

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

    def test_lease_starts_after_sqlite_writer_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            coord = Coordinator(Path(tmp), start_worker=False, lease_seconds=1)
            try:
                cid = coord.create_conversation()["id"]
                job = coord.submit(cid, "archive", route="a1", options={"allow_paid": False})
                db = coord._db
                with patch("winter_agents.coordinator.time", wraps=time) as clock:
                    clock.time.return_value = 100.

                    @contextmanager
                    def delayed_connection(*, write=False):
                        with db(write=write) as conn:
                            clock.time.return_value = 102.  # Wait for another writer exceeded lease duration.
                            yield conn

                    with patch.object(coord, "_db", delayed_connection):
                        claimed, token = coord._claim()
                        self.assertEqual(claimed["id"], job["id"])
                        self.assertEqual(coord._claim(), (None, None))
                        with db() as conn:
                            self.assertTrue(coordinator_store.owns_lease(conn, job["id"], token))
            finally:
                coord.close()

    def test_three_workers_keep_session_keys_private_per_job(self):
        first_wave = threading.Barrier(3, timeout=10)
        seen = {}
        lock = threading.Lock()

        def runner(task, progress):
            first_wave.wait()
            with lock:
                seen[task["conversation_id"]] = task.get("research_api_key")
            return {"type": "report", "summary": "local test", "costs": {"estimated_upper_usd": 0.0}}

        with tempfile.TemporaryDirectory() as tmp:
            coord = Coordinator(Path(tmp), a1_runner=runner, start_worker=True, worker_count=3)
            try:
                jobs, expected = [], {}
                for i in range(3):
                    cid = coord.create_conversation()["id"]
                    key = f"synthetic-job-credential-{i}"
                    expected[cid] = key if i != 2 else None
                    options = {"allow_paid": i != 2, "research_mode": "investment_research" if i != 2 else "archive",
                               "max_usd": 0.5}
                    jobs.append(coord.submit(cid, f"test subject {i}", route="a1", options=options,
                                             research_api_key=key))
                for job in jobs:
                    done = _wait(coord, job["id"])
                    self.assertEqual(done["status"], "completed", done["error"])
                self.assertEqual(seen, expected)
                with coord._db() as db:
                    self.assertNotIn("synthetic-job-credential-", "\n".join(db.iterdump()))
                self.assertEqual(coord._research_keys, {})
            finally:
                coord.close()

    def test_three_workers_share_single_daily_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "winter_a5.sqlite3"
            t0 = datetime(2026, 12, 11, 4, 0, tzinfo=timezone.utc)
            barrier = threading.Barrier(3, timeout=10)

            def worker(idx):
                barrier.wait()
                return research_budget.reserve_paid_call(
                    db, job_id=f"wjob-{idx}", stage="a1", requested_usd=2.0, job_limit_usd=3.0, daily_limit_usd=5.0, now=t0
                )

            # Iterating map propagates worker errors to the test thread.
            with ThreadPoolExecutor(max_workers=3) as pool:
                wins = [r for r in pool.map(worker, range(3)) if r is not None]
            # 3 workers asking for $2 each against $5 daily cap -> at most 2 succeed ($4 <= $5)
            self.assertEqual(len(wins), 2)


if __name__ == "__main__":
    unittest.main()
