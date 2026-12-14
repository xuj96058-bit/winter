"""Offline watchdog and WAL recovery drills. No Windows registration or live service."""
from concurrent.futures import Future
from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import importlib.util
import os
from pathlib import Path
import sqlite3
import tempfile
from threading import Event, Thread
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile
import zlib

from runtime import try_file_lock
from winter_agents import automation_book
from winter_agents import ops_supervisor as ops
from winter_agents import ops_supervisor_backup as archives
from winter_agents.ops_supervisor_health import inspect


class OfflineFixtures(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (self.root / "data/ops").mkdir(parents=True)
        self.at = datetime(2026, 12, 14, 3, 30, tzinfo=timezone.utc)

    def store(self, key, schema):
        path = self.root / archives.STORES[key]
        path.parent.mkdir(parents=True, exist_ok=True)
        db = self.enterContext(closing(sqlite3.connect(path, isolation_level=None)))
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(schema)
        return db

    def paper(self):
        db = self.store("paper", """
            CREATE TABLE desks(id, body BLOB, digest);
            CREATE TABLE realtime_accounts(desk_id);
            CREATE TABLE macro_daily(account_id, session, outcome, body BLOB, digest);
            INSERT INTO realtime_accounts VALUES('test-account');
        """)
        payload = json.dumps(dict(mode="forward_paper", state="active", strategy_kind="macro")).encode()
        db.execute("INSERT INTO desks VALUES('test-account',?,?)",
                   (zlib.compress(payload), sha256(payload).hexdigest()))
        return db


class BackupTests(OfflineFixtures):
    def test_online_wal_trial_restore_and_exclude_secrets(self):
        db = self.paper()
        private = self.root / "engine/memory_training/private"
        (private / "credentials.sqlite3").write_bytes(b"do not archive")
        auto = self.store("automation", automation_book.SCHEMA)
        automation_book.create(auto, "synthetic", "version1", 20000, self.at)
        self.store("commander", "CREATE TABLE tasks(id);")
        self.store("news", "CREATE TABLE articles(id);")
        receipt = archives.backup(self.root, self.at)
        self.assertEqual(receipt["stores"], 4)
        archive = self.root / "data/ops/backups" / receipt["file"]
        self.assertEqual(receipt["sha256"], sha256(archive.read_bytes()).hexdigest())
        restored = self.root / "new"
        doc = archives.restore(archive, restored)
        self.assertEqual(set(doc["files"]), {"automation", "paper", "commander", "news"})
        self.assertFalse(any(p.name == "credentials.sqlite3" for p in restored.rglob("*")))
        with closing(sqlite3.connect(restored / archives.STORES["paper"])) as target:
            self.assertEqual(target.execute("SELECT count(*) FROM desks").fetchone()[0], 1)
        db.execute("INSERT INTO realtime_accounts VALUES('post-backup')")
        with self.assertRaises(ValueError):
            archives.restore(archive, restored)

    def test_corrupt_ledger_cannot_replace_older_verified_slot(self):
        db = self.paper()
        receipt = archives.backup(self.root, self.at)
        slot = self.root / "data/ops/backups" / receipt["file"]
        before = slot.read_bytes()
        db.execute("UPDATE desks SET digest='bad'")
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            archives.backup(self.root, self.at + timedelta(days=7))
        self.assertEqual(slot.read_bytes(), before)
        self.assertEqual(ops.snapshot(self.root)["backup"], receipt)

    def test_seven_daily_slots_and_no_duplicate_writers(self):
        self.paper()
        base = self.root / "data/ops/backups"
        for n in range(8):
            archives.backup(self.root, self.at + timedelta(days=n))
        self.assertEqual(len(list(base.glob("winter-*.zip"))), 7)
        with try_file_lock(base / "backup.lock") as acquired:
            self.assertTrue(acquired)
            with self.assertRaises(BlockingIOError):
                archives.backup(self.root, self.at)

    def test_unexpected_archive_paths_and_changed_bytes_rejected(self):
        self.paper()
        receipt = archives.backup(self.root, self.at)
        slot = self.root / "data/ops/backups" / receipt["file"]
        with ZipFile(slot) as z:
            doc = json.loads(z.read("manifest.json"))
            data = z.read("paper.sqlite3")
        for problem in ("sha", "path"):
            if problem == "sha":
                doc["files"]["paper"]["sha256"] = "0" * 64
            else:
                doc["files"]["paper"]["path"] = "../outside"
            bad = self.root / (problem + ".zip")
            with ZipFile(bad, "w") as z:
                z.writestr("manifest.json", json.dumps(doc))
                z.writestr("paper.sqlite3", data)
            with self.assertRaises(ValueError):
                archives.restore(bad, self.root / "restore")
            self.assertFalse((self.root / "restore").exists())
            self.assertFalse((self.root / "outside").exists())

    def test_missing_input_fails_without_publishing_empty_backup(self):
        with self.assertRaises(ValueError):
            archives.backup(self.root, self.at)
        self.assertEqual(ops.snapshot(self.root)["backup"], {})

    def test_changed_automation_history_is_not_a_valid_backup(self):
        auto = self.store("automation", automation_book.SCHEMA)
        automation_book.create(auto, "synthetic", "version1", 20000, self.at)
        auto.execute("UPDATE journal SET body='{}'")
        with self.assertRaisesRegex(ValueError, "paper_journal_changed"):
            archives.backup(self.root, self.at)
        self.assertEqual(ops.snapshot(self.root)["backup"], {})

    def test_missing_previously_covered_store_keeps_prior_receipt(self):
        self.paper()
        target = self.root / archives.STORES["news"]
        target.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(target)) as db:
            db.execute("CREATE TABLE articles(id)")
        receipt = archives.backup(self.root, self.at)
        target.rename(target.with_name("missing.sqlite3"))
        with self.assertRaisesRegex(ValueError, "previously backed up"):
            archives.backup(self.root, self.at + timedelta(days=1))
        self.assertEqual(ops.snapshot(self.root)["backup"], receipt)


class HealthTests(OfflineFixtures):
    def test_unavailable_news_stalled_heartbeat_and_controlled_error_text(self):
        stale = (self.at - timedelta(hours=2)).isoformat()
        db = self.store("automation", "CREATE TABLE heartbeat(name, updated_at, state, detail);")
        db.executemany("INSERT INTO heartbeat VALUES (?,?,?,?)",
            [("paper", stale, "error", "secret"), ("strategy", stale, "disabled", "secret")])
        db = self.store("news_schedule", "CREATE TABLE settings(name, value);")
        db.executemany("INSERT INTO settings VALUES (?,?)",
            [("enabled", "true"), ("next_process_at", json.dumps(stale)),
             ("collection", '{"partial": 1}'), ("last_error", '"secret"')])
        db = self.store("intents", "CREATE TABLE auto_control(id, value);")
        db.execute("INSERT INTO auto_control VALUES(1,?)",
                   (json.dumps(dict(enabled=True, heartbeat_at=stale, state="running")),))
        problems = inspect(self.root, self.at, {"daily_news_worker": False, "forward_workers": {
            "macro": {"online": True, "delayed": True}, "ndxbots": {"online": False, "error": "secret"}}})
        self.assertTrue({"news_overdue", "news_offline", "source_partial", "news_error", "news_missed",
                         "proposal_stalled", "worker_ndxbots", "slow_macro", "paper_blocked", "paper_stale"}
                        <= problems.keys())
        self.assertNotIn("strategy_stale", problems)
        self.assertNotIn("secret", json.dumps(problems))

    def test_waiting_cloud_is_not_a_healthy_review(self):
        paper = self.paper()
        paper.execute("INSERT INTO macro_daily VALUES('test-account','2026-12-11','missed',NULL,NULL)")
        db = self.store("research", "CREATE TABLE macro_status(account_id,result);")
        db.execute("INSERT INTO macro_status VALUES ('test-account',?)",
                   (json.dumps({"state": "waiting_cloud", "updated_at": self.at.isoformat()}),))
        issues = inspect(self.root, self.at, {})
        self.assertIn("macro_authorization", issues)
        self.assertIn("macro_close", issues)
        db.execute("UPDATE macro_status SET result=?",
                   (json.dumps({"state": "watching", "updated_at": self.at.isoformat()}),))
        self.assertNotIn("macro_authorization", inspect(self.root, self.at, {}))

    def test_no_worker_database_created_by_snapshot(self):
        root = self.root / "other"
        self.assertFalse(ops.snapshot(root)["online"])
        self.assertEqual(inspect(root, self.at, {}), {})
        self.assertFalse(root.exists())


class SupervisionTests(OfflineFixtures):
    def setUp(self):
        super().setUp()
        self.probe = self.enterContext(patch.object(ops, "_probe", return_value=None))
        self.spawn = self.enterContext(patch.object(ops, "_spawn"))
        self.child = self.spawn.return_value
        self.child.pid = 100
        self.child.poll.return_value = None
        self.enterContext(patch.object(ops, "_now", return_value=self.at))
        self.s = ops.Supervisor(self.root, self.root)

    def test_no_takeover_of_existing_server_or_backup_lock(self):
        with try_file_lock(self.root / "data/winter-service.lock"):
            self.s.step(self.at)
            self.assertEqual(self.s.mode, "locked")
            self.probe.return_value = {"daily_news_worker": True}
            self.s.step(self.at)
            self.assertEqual(self.s.mode, "observing")
            self.probe.return_value = None
            for _ in range(4):
                self.assertTrue(self.s.step(self.at))
        self.assertFalse(self.s.step(self.at))
        self.spawn.assert_not_called()
        self.child.terminate.assert_not_called()

    def test_backoff_stability_reset_and_clean_exit(self):
        self.s.step(self.at)
        self.spawn.assert_called_once()
        self.child.poll.return_value = 1
        self.s.step(self.at)
        self.assertEqual(self.s.mode, "backoff")
        self.assertEqual(self.s.retry_at, self.at + timedelta(seconds=10))
        self.s.step(self.at + timedelta(seconds=8))
        self.assertEqual(self.spawn.call_count, 1)
        self.s.step(self.at + timedelta(seconds=10))
        self.assertEqual(self.spawn.call_count, 2)
        self.child.poll.return_value = None
        self.probe.return_value = {}
        self.s.step(self.at + timedelta(seconds=30))
        self.s.step(self.at + timedelta(seconds=331))
        self.assertEqual(self.s.failures, 0)
        self.assertEqual(self.s.mode, "managed")
        self.child.poll.return_value = 0
        self.probe.return_value = None
        self.assertFalse(self.s.step(self.at + timedelta(seconds=332)))
        self.assertEqual(self.spawn.call_count, 2)

    def test_parent_stop_requests_are_session_bound(self):
        self.assertFalse(ops.request_stop(self.root))
        self.s.step(self.at)
        self.assertTrue(ops.request_stop(self.root))
        stop = json.loads((self.root / "data/ops/stop.json").read_text(encoding="utf-8"))
        self.assertEqual(stop["session"], self.s.session)
        self.assertNotEqual(stop["session"], ops.Supervisor(self.root, self.root).session)
        self.s.run()
        self.child.stdin.close.assert_called_once()
        self.assertFalse(ops.snapshot(self.root)["online"])

    def test_hung_managed_child_gets_graceful_stop(self):
        self.s.step(self.at)
        for t in (20, 40, 60, 80, 100):
            self.s.step(self.at + timedelta(seconds=t))
        self.child.stdin.close.assert_not_called()
        self.s.step(self.at + timedelta(seconds=120))
        self.child.stdin.close.assert_called_once()
        self.assertEqual(self.s.mode, "backoff")

    def test_alert_transitions_are_deduplicated_and_stale_visible(self):
        self.probe.return_value = {"daily_news_worker": False}
        for n in range(3):
            self.s.step(self.at + timedelta(seconds=n))
        self.probe.return_value = {}
        self.s.step(self.at + timedelta(seconds=4))
        path = self.root / "data/ops/alerts.jsonl"
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([r["event"] for r in rows], ["opened", "resolved"])
        with patch.object(ops, "_now", return_value=self.at + timedelta(minutes=2)):
            state = ops.snapshot(self.root)
            self.assertFalse(state["online"])
            self.assertEqual(state["alerts"][0]["code"], "supervisor_offline")

    def test_backup_failure_backoff_does_not_stop_polling(self):
        self.s.pool = Mock()
        self.s.future = Future()
        self.s.future.set_exception(OSError("private detail"))
        self.probe.return_value = {}
        self.s.step(self.at)
        self.assertIn("backup_failed", self.s.alerts)
        self.s.pool.submit.assert_not_called()
        self.s.step(self.at + timedelta(minutes=16))
        self.s.pool.submit.assert_called_once()
        self.assertNotIn("private detail", json.dumps(self.s.alerts))

    def test_single_supervisor_lock(self):
        with try_file_lock(self.root / "data/ops/supervisor.lock") as held:
            self.assertTrue(held)
            self.assertEqual(self.s.run(Event()), 0)
        self.probe.assert_not_called()

    def test_parent_pipe_eof_without_blocking_windows_crt(self):
        file = Path(__file__).resolve().parents[1] / "scripts" / "winter_supervisor.py"
        spec = importlib.util.spec_from_file_location("winter_supervisor_probe", file)
        command = importlib.util.module_from_spec(spec)
        with patch.object(ops.sys, "path", list(ops.sys.path)):
            spec.loader.exec_module(command)
        reader, writer = os.pipe()
        self.addCleanup(os.close, reader)
        done = Event()
        def wait_for_eof():
            command._wait_for_parent(reader)
            done.set()
        with patch.object(os, "read", wraps=os.read) as read:
            thread = Thread(target=wait_for_eof, daemon=True)
            thread.start()
            try:
                self.assertFalse(done.wait(.1))
            finally:
                os.close(writer)
            self.assertTrue(done.wait(3))
            thread.join(1)
            if os.name == "nt":
                # Holding the CRT stdin descriptor across imports can deadlock NumPy.
                read.assert_not_called()

    def test_unexpected_supervisor_error_publishes_offline_state(self):
        self.probe.side_effect = RuntimeError("synthetic failure")
        with self.assertRaisesRegex(RuntimeError, "synthetic failure"):
            self.s.run(Event())
        state = ops.snapshot(self.root)
        self.assertFalse(state["online"])
        self.assertEqual(state["mode"], "failed")
        self.assertIn("supervisor_error", {a["code"] for a in state["alerts"]})
