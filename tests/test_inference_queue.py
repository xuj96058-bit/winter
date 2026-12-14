"""SQLite ticket fairness, bounded failure and GPU lock lifetime without model files."""
from contextlib import closing, contextmanager, nullcontext
from pathlib import Path
import sqlite3
import tempfile
from threading import Lock
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from winter_agents import inference_queue as q, news_model_context as context, vibe_local_model as local


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.path = self.root / "queue.sqlite3"
        self.enterContext(patch.object(q, "_path", return_value=self.path))
        self.backend = SimpleNamespace(_LOCK=Lock(), _machine_slot=lambda: nullcontext(True))

    def tickets(self):
        with closing(sqlite3.connect(self.path)) as db:
            return [r[0] for r in db.execute("SELECT ticket FROM queue ORDER BY rowid")]

    def test_worker_priorities_and_fifo_ties(self):
        names = ["winter-forward-macro_news", "winter-research-targets", "winter-vibe-daily",
                 "MainThread", "winter-local-news", "winter-automation-quant"]
        self.assertEqual([q.priority(n) for n in names], [0, 0, 1, 2, 3, 4])
        self.assertTrue(q._turn(self.path, "news", 3, 100))
        self.assertTrue(q._turn(self.path, "macro", 0, 100))
        self.assertFalse(q._turn(self.path, "peer", 0, 100))
        q._leave(self.path, "macro")
        self.assertTrue(q._turn(self.path, "peer", 0, 101))

    def test_aging_beats_new_urgent_jobs_before_lowest_wait_expires(self):
        self.assertLess(4 * q.AGE_STEP, q.WAITS[4])
        self.assertTrue(q._turn(self.path, "quant", 4, 100))
        for second in range(1, int(4 * q.AGE_STEP)):
            self.assertTrue(q._turn(self.path, "urgent", 0, 100 + second))
            self.assertFalse(q._turn(self.path, "quant", 4, 100 + second))
            q._leave(self.path, "urgent")
        self.assertFalse(q._turn(self.path, "urgent", 0, 100 + 4 * q.AGE_STEP))
        self.assertTrue(q._turn(self.path, "quant", 4, 100 + 4 * q.AGE_STEP))

    def test_dead_or_future_waiters_cannot_block_after_restart(self):
        q._turn(self.path, "dead", 0, 10)
        self.assertTrue(q._turn(self.path, "later", 4, 10 + q.STALE + 1))
        self.assertEqual(self.tickets(), ["later"])
        self.assertTrue(q._turn(self.path, "clock_reset", 4, 1))
        self.assertEqual(self.tickets(), ["clock_reset"])

    def test_held_thread_and_machine_locks_are_never_bypassed(self):
        with self.backend._LOCK:
            with q.slot(self.backend, wait=0) as held:
                self.assertFalse(held)
            self.assertTrue(self.backend._LOCK.locked())
        self.backend._machine_slot = lambda: nullcontext(False)
        with q.slot(self.backend, wait=0) as held:
            self.assertFalse(held)
        self.assertFalse(self.backend._LOCK.locked())
        self.assertEqual(self.tickets(), [])

    def test_interrupted_inference_releases_machine_and_thread_lock(self):
        released = Mock()
        @contextmanager
        def machine():
            try:
                yield True
            finally:
                released()
        self.backend._machine_slot = machine
        with self.assertRaisesRegex(OSError, "model malfunction"):
            with q.slot(self.backend, wait=0) as held:
                self.assertTrue(held)
                self.assertTrue(self.backend._LOCK.locked())
                self.assertEqual(self.tickets(), [])
                raise OSError("model malfunction")
        released.assert_called_once()
        self.assertFalse(self.backend._LOCK.locked())

    def test_malformed_queue_or_lock_error_fails_closed(self):
        self.backend._machine_slot = Mock(side_effect=OSError("cannot lock"))
        with q.slot(self.backend, wait=0) as held:
            self.assertFalse(held)
        self.assertFalse(self.backend._LOCK.locked())
        self.assertEqual(self.tickets(), [])
        self.path.write_bytes(b"corrupt test bytes")
        self.backend._machine_slot.reset_mock()
        with q.slot(self.backend, wait=0) as held:
            self.assertFalse(held)
        self.backend._machine_slot.assert_not_called()
        self.assertEqual(self.path.read_bytes(), b"corrupt test bytes")

    def test_deadline_and_removed_waiter(self):
        self.backend._machine_slot = lambda: nullcontext(False)
        clock = Mock()
        clock.time.side_effect = [10, 10.35]
        clock.monotonic.side_effect = [1, 1.1, 1.5]
        with patch.object(q, "time", clock), q.slot(self.backend, wait=.5) as acquired:
            self.assertFalse(acquired)
        clock.sleep.assert_called_once_with(.35)
        self.assertEqual(self.tickets(), [])
        for wait in (-1, float("nan"), float("inf"), True):
            with self.assertRaises(ValueError), q.slot(self.backend, wait=wait):
                self.fail("invalid wait accepted")

    def test_local_entrypoints_share_gate_and_other_providers_do_not(self):
        evidence = [dict(id="r1", title="Macro news", excerpt="Test", publisher="Test")]
        with patch.object(local, "status", return_value={"available": True}), \
             patch.object(q, "slot", side_effect=lambda *_: nullcontext(False)) as gate:
            self.assertEqual(local.annotate(evidence)["reason"], "busy")
            self.assertEqual(local.choose_fields([dict(ref="x")], "Test", {"x": ["hold"]})["reason"], "busy")
            with context.inference_slot(local) as held:
                self.assertFalse(held)
            with context.inference_slot(object()) as held:
                self.assertTrue(held)
            self.assertEqual(gate.call_count, 3)

    def test_no_text_in_queue_schema(self):
        with q.slot(self.backend, wait=0) as held:
            self.assertTrue(held)
            with closing(sqlite3.connect(self.path)) as db:
                self.assertEqual([r[1] for r in db.execute("pragma table_info(queue)")],
                                 ["ticket", "rank", "born", "seen"])
