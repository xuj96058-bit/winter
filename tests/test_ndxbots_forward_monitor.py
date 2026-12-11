import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from threading import Event
from time import monotonic
from unittest.mock import patch

from winter_agents import forward_monitor as monitor


def eastern(instant):
    return datetime.fromisoformat(instant).replace(tzinfo=monitor.quotes.NY)


class TestNdxForwardMonitor(unittest.TestCase):
    def setUp(self):
        self.record = dict(id="paper-eren", strategy_kind="ndxbots", state="active",
                           mode="forward_paper", revision=1, authorized_at="2026-12-06T16:00:00+00:00")

    def test_session_key_uses_regular_minutes_and_final_daily_bar(self):
        def slot(when):
            return monitor._session_key(self.record, eastern(when)).split("|")[0]

        for when, required in [
            ("2026-12-06T14:00", "2026-12-04"), ("2026-12-07T09:29", "2026-12-04"),
            ("2026-12-07T09:30", "2026-12-07T09:30"), ("2026-12-07T10:00", "2026-12-07T10:00"),
            ("2026-12-07T16:14", "2026-12-07T16:14"), ("2026-12-07T16:15", "2026-12-07"),
            ("2026-12-24T13:14", "2026-12-24T13:14"), ("2026-12-24T13:15", "2026-12-24"),
            ("2026-12-25T10:01", "2026-12-24"),
        ]:
            with self.subTest(when=when):
                self.assertEqual(slot(when), required)

    def test_daily_retry_and_intraday_dedup_survive_fresh_calls(self):
        from winter_agents import ndxbots_paper_desk as ndx

        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(monitor.desk, "_db", return_value=Path(tmp) / "paper.sqlite3"))
        self.enterContext(patch.object(monitor.desk, "realtime_records", return_value=[self.record]))
        self.enterContext(patch.object(monitor.desk, "get", return_value=self.record))
        clock = self.enterContext(patch.object(monitor.desk, "_now"))
        update = self.enterContext(patch.object(ndx, "update", return_value={}))
        vibe = self.enterContext(patch.object(monitor.desk, "forward_update"))

        def tick(at):
            clock.return_value = eastern(at)
            monitor.run_once(strategy_kind="ndxbots")

        update.side_effect = ValueError("source unavailable")
        tick("2026-12-06T12:00")
        tick("2026-12-06T12:04")
        self.assertEqual(update.call_count, 1)
        self.assertEqual(monitor.status(self.record["id"])["error"], "source unavailable")
        update.side_effect = None
        tick("2026-12-06T12:05")
        tick("2026-12-07T09:29")
        self.assertEqual(update.call_count, 2)
        for at in ["2026-12-07T09:30:00", "2026-12-07T09:30:42", "2026-12-07T09:31:01"]:
            tick(at)
        self.assertEqual(update.call_count, 4)
        update.assert_called_with(self.record["id"], refresh=True)
        self.assertTrue(monitor.status(self.record["id"])["successful_session"].startswith("2026-12-07T09:31|"))
        self.assertIsNone(monitor.status(self.record["id"])["error"])
        monitor.run_once(strategy_kind="vibe_factor")
        vibe.assert_not_called()
        self.assertEqual(update.call_count, 4)
        update.return_value = {"pending": {"engine": {"status": "blocked", "last_message": "missing quote"}}}
        tick("2026-12-07T09:32:01")
        result = monitor.status(self.record["id"])
        self.assertEqual(result["error"], "missing quote")
        self.assertTrue(result["successful_session"].startswith("2026-12-07T09:31|"))

    def test_health_tracks_worker_and_claimed_account_without_a_new_market_bar(self):
        from winter_agents import ndxbots_paper_desk as ndx

        entered, release = Event(), Event()

        def await_quote(account_id, *, refresh):
            entered.set()
            release.wait(5)
            return {}

        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(monitor.desk, "_db", return_value=Path(tmp) / "paper.sqlite3"))
        self.enterContext(patch.object(monitor.desk, "realtime_records", return_value=[self.record]))
        self.enterContext(patch.object(monitor.desk, "get", return_value=self.record))
        self.enterContext(patch.object(ndx, "update", side_effect=await_quote))
        worker = monitor.start_monitor()
        try:
            self.assertTrue(entered.wait(5))
            live = worker.snapshot()
            self.assertTrue(live["vibe_factor"]["online"])
            self.assertIsNone(live["vibe_factor"]["account_id"])
            self.assertTrue(live["ndxbots"]["online"])
            self.assertEqual(live["ndxbots"]["account_id"], self.record["id"])
            self.assertIsNotNone(live["ndxbots"]["checked_at"])
            with patch.object(monitor, "monotonic", return_value=monotonic() + 181):
                self.assertTrue(worker.snapshot()["ndxbots"]["delayed"])
        finally:
            worker.set()
            release.set()
            for thread in worker._threads.values():
                thread.join(5)
        stopped = worker.snapshot()["ndxbots"]
        self.assertFalse(stopped["online"])
        self.assertIsNone(stopped["account_id"])
        self.assertFalse(stopped["delayed"])
        self.assertIsNotNone(monitor.status(self.record["id"])["last_success_at"])
