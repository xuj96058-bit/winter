from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import winter_agents
from winter_agents import daily_news_schedule as daily


class DailyNewsScheduleTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.news = self.root / "inbox.sqlite3"
        self.monitor = daily.DailyNewsMonitor(self.root, self.news)
        self.now = datetime(2026, 12, 7, 2, tzinfo=timezone.utc)
        self.enterContext(patch.object(daily, "_now", side_effect=lambda: self.now))
        self.sources = [SimpleNamespace(id=x, enabled=True) for x in ("issuer", "market", "disabled")]
        self.enterContext(patch.object(daily.news_signal_channels, "catalog", return_value=self.sources))
        with closing(sqlite3.connect(self.news)) as db, db:
            db.executescript("""
                CREATE TABLE collection_runs(id INTEGER PRIMARY KEY, source_id,run_at,status);
                CREATE TABLE collection_schedules(source_id,enabled,last_run_at,interval_minutes);
                INSERT INTO collection_schedules VALUES ('disabled',0,NULL,60);
            """)
        self.refresh = self.enterContext(patch.object(daily.news_signal_channels, "refresh", side_effect=self._refresh))
        self.owner = self.enterContext(patch.object(daily.news_signal_auto, "status", return_value={"enabled": False}))
        self.events = Mock()
        self.retention = Mock()
        self.retention.prune_batch.side_effect = self._prune
        self.enterContext(patch.object(winter_agents, "daily_news_retention", self.retention, create=True))
        self.events.process_batch.return_value = {"status": "complete"}
        self.events.status.return_value = {"completed_versions": 2, "pending_versions": 0}
        self.enterContext(patch.object(winter_agents, "daily_news_events", self.events, create=True))
        self.enterContext(patch.object(winter_agents, "daily_news_retrieval",
            SimpleNamespace(tracked_symbols=lambda **kwargs: {"holdings": {"COST"}, "watchlist": {"NVDA"}}), create=True))

    def _receipt(self, sid, result, stamp=None):
        with closing(sqlite3.connect(self.news)) as db, db:
            db.execute("INSERT INTO collection_runs(source_id,run_at,status) VALUES (?,?,?)",
                       (sid, (stamp or self.now).isoformat(), result))

    def _refresh(self, *, path, sources):
        self.assertEqual(path, self.news)
        for source in sources:
            self._receipt(source.id, "ok")

    def _prune(self, path, *, now, scheduled_for, limit):
        self.assertEqual((path, now, limit), (self.news, self.now, 128))
        self.assertEqual(scheduled_for, daily._window(now))
        return dict(cutoff_date="2026-08-07", cutoff_utc="2026-08-06T16:00:00+00:00",
                    counts={"articles": 2}, more_pending=False)

    def test_retention_honors_opt_in_and_the_eight_am_boundary_when_paused(self):
        self.monitor.set_enabled(False)
        self.monitor._tick()
        self.retention.prune_batch.assert_not_called()
        self.assertFalse(self.monitor.path.exists())
        # A paused installation created by the pre-retention release was previously opted in.
        daily._save(self.monitor.path, enabled=False, state="paused")
        self.now = datetime(2026, 12, 7, 23, 59, tzinfo=timezone.utc)
        self.monitor._tick()
        self.assertEqual(self.retention.prune_batch.call_args.kwargs["scheduled_for"],
                         datetime(2026, 12, 7, tzinfo=timezone.utc))
        self.monitor._tick()
        self.assertEqual(self.retention.prune_batch.call_count, 1)
        self.now += timedelta(minutes=1)
        restarted = daily.DailyNewsMonitor(self.root, self.news)
        restarted._tick()
        self.assertEqual(self.retention.prune_batch.call_count, 2)
        self.now += timedelta(days=4)
        restarted._tick()
        self.assertEqual(self.retention.prune_batch.call_count, 3)
        self.assertEqual(restarted.snapshot()["retention"]["last_success"]["scheduled_for"], self.now.isoformat())
        self.assertEqual(restarted.snapshot()["retention"]["last_success"]["counts"], {"articles": 2})
        self.events.process_batch.assert_not_called()
        self.refresh.assert_not_called()

    def test_retention_partial_retry_and_deferred_lease_allow_other_work(self):
        complete = self._prune(self.news, now=self.now, scheduled_for=daily._window(self.now), limit=128)
        self.retention.prune_batch.side_effect = [
            dict(complete, counts={"articles": 1}, more_pending=True,
                 deferred_until=(self.now + timedelta(minutes=2)).isoformat()),
            sqlite3.OperationalError("busy"), complete,
        ]
        self.monitor.set_enabled(True)
        self.monitor._tick()
        self.events.process_batch.assert_called_once()
        self.refresh.assert_called_once()
        self.assertEqual(self.monitor.snapshot()["retention"]["state"], "pending")
        self.now += timedelta(minutes=1)
        self.monitor._tick()
        self.assertEqual(self.retention.prune_batch.call_count, 1)
        self.now += timedelta(minutes=1)
        with self.assertLogs(daily.LOG, level="ERROR"):
            self.monitor._tick()
        failed = self.monitor.snapshot()["retention"]
        self.assertEqual((failed["state"], failed["retries"], failed["counts"]), ("retry", 1, {"articles": 1}))
        self.monitor._tick()
        self.assertEqual(self.retention.prune_batch.call_count, 2)
        self.now += timedelta(minutes=5)
        daily.DailyNewsMonitor(self.root, self.news)._tick()
        saved = self.monitor.snapshot()["retention"]
        self.assertEqual((saved["state"], saved["counts"], saved["last_success"]["counts"]),
                         ("complete", {"articles": 2}, {"articles": 2}))

    def test_second_monitor_cannot_prune_while_another_owns_the_workspace(self):
        second = daily.DailyNewsMonitor(self.root, self.news)
        self.monitor.set_enabled(True)
        self.monitor.set_enabled(False)
        def competing(path, **kwargs):
            self.retention.prune_batch.side_effect = AssertionError("a competing worker entered retention")
            second._tick()
            return self._prune(path, **kwargs)
        self.retention.prune_batch.side_effect = competing
        self.monitor._tick()
        second._tick()
        self.retention.prune_batch.assert_called_once()
        self.assertEqual(self.monitor.snapshot()["retention"]["state"], "complete")

    def test_real_retention_resumes_bounded_batches_without_running_extraction(self):
        from importlib import import_module
        from winter_agents import vibe_news_versions as versions
        real = import_module("winter_agents.daily_news_retention")
        self.enterContext(patch.object(winter_agents, "daily_news_retention", real))
        expires = real.cutoff_for(self.now)
        with closing(sqlite3.connect(self.news)) as db, db:
            db.execute(versions._SCHEMA)
            for index in range(130):
                stamp = expires if index == 129 else expires - timedelta(seconds=1)
                versions._put(db, dict(source_id="nvidia",url=f"https://nvidianews.nvidia.com/{index}",
                                       title=f"Sample {index}"), stamp)
        self.monitor.set_enabled(True)
        self.monitor.set_enabled(False)
        self.monitor._tick()
        first = self.monitor.snapshot()["retention"]
        self.assertEqual((first["state"], first["counts"]["public_versions"]), ("pending", 128))
        self.now += timedelta(seconds=20)
        restarted = daily.DailyNewsMonitor(self.root, self.news)
        restarted._tick()
        result = restarted.snapshot()["retention"]
        self.assertEqual((result["state"], result["last_success"]["counts"]["public_versions"]), ("complete", 129))
        with closing(sqlite3.connect(self.news)) as db:
            self.assertEqual(db.execute(f"SELECT observed_at FROM {versions.TABLE}").fetchall(),
                             [(expires.isoformat(timespec="microseconds"),)])
        self.events.process_batch.assert_not_called()

    def test_explicit_activation_reuses_source_receipts_and_drains_local_batches(self):
        self.monitor._tick()
        self.refresh.assert_not_called()
        self.events.process_batch.assert_not_called()
        self._receipt("issuer", "ok")
        self.monitor.set_enabled(True)
        self.monitor._tick()
        self.assertEqual([x.id for x in self.refresh.call_args.kwargs["sources"]], ["market"])
        self.events.process_batch.assert_called_once_with(db_path=self.news, tracked_symbols={"COST","NVDA"}, max_chunks=2)
        self.assertEqual(self.monitor.snapshot()["collection"], dict(checked=2, successful=2, partial=0, unavailable=0, enabled=2))
        self.monitor._tick()
        self.assertEqual(self.refresh.call_count, 1)
        self.assertEqual(self.events.process_batch.call_count, 1)
        self.monitor.set_enabled(False)
        self.now += timedelta(days=2)
        self.monitor._tick()
        self.assertEqual(self.events.process_batch.call_count, 1)

    def test_retry_partial_and_recover_after_sleep_on_next_tick(self):
        self._receipt("issuer", "ok")
        self._receipt("market", "partial")
        self.monitor.set_enabled(True)
        self.monitor._tick()
        self.refresh.assert_not_called()
        self.assertEqual(self.monitor.snapshot()["collection"]["partial"], 1)
        self.now += timedelta(hours=2)
        self.monitor._tick()
        self.assertEqual([x.id for x in self.refresh.call_args.kwargs["sources"]], ["market"])
        self.now += timedelta(days=3)
        restarted = daily.DailyNewsMonitor(self.root, self.news)
        restarted._tick()
        self.assertEqual([x.id for x in self.refresh.call_args.kwargs["sources"]], ["issuer","market"])
        self.assertEqual(restarted.snapshot()["last_collection_at"], self.now.isoformat())

    def test_existing_collector_given_time_but_cannot_block_processing_or_recovery(self):
        self.owner.return_value = {"enabled": True, "state": "running", "current_stage": "channels",
                                   "heartbeat_at": self.now.isoformat()}
        self.monitor.set_enabled(True)
        self.monitor._tick()
        self.refresh.assert_not_called()
        self.events.process_batch.assert_called_once()
        self.now += timedelta(minutes=11)
        self.monitor._tick()
        self.refresh.assert_called_once()
