"""Exercise the backup tool and test launcher with disposable stores only."""
from contextlib import closing, redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import zlib

import runtime
from scripts import step0_backup_and_verify as backup
from scripts import step0_isolated_baseline_tests as runner


class TestBackupAndIsolation(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.source = self.home / "source"
        self.archive = self.home / "backup"
        self.restore = self.home / "restore"
        (self.source / "data").mkdir(parents=True)
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))

    def save(self):
        return backup.main(["--source-root", str(self.source), "--out-dir", str(self.archive)])

    def load(self):
        return backup.main(["--restore-from", str(self.archive), "--out-dir", str(self.restore)])

    def events(self):
        path = self.source / "data/events.sqlite3"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE events(id TEXT)")
            db.execute("INSERT INTO events VALUES ('known')")

    def test_active_then_released_lock_and_verified_restore(self):
        self.events()
        lock = self.source / "engine/modules/news/data/news-service.lock"
        lock.parent.mkdir(parents=True)
        with runtime.try_file_lock(lock) as held:
            self.assertTrue(held)
            self.assertEqual(self.save(), 2)
            self.assertFalse(self.archive.exists())
        self.assertTrue(lock.exists())
        self.assertEqual(self.save(), 0)
        self.assertEqual(self.load(), 0)
        with closing(sqlite3.connect(self.restore / "data/events.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT * FROM events").fetchall(), [("known",)])
        with self.assertRaises(FileExistsError):
            self.load()

    def test_missing_or_changed_stores_cannot_pass(self):
        self.assertEqual(self.save(), 2)
        self.assertFalse(self.archive.exists())
        self.events()
        self.assertEqual(self.save(), 0)
        with (self.archive / "dbs/data/events.sqlite3").open("ab") as f:
            f.write(b"unexpected")
        with self.assertRaisesRegex(ValueError, "mismatch"):
            self.load()
        self.assertFalse(self.restore.exists())

    def test_restore_rejects_path_traversal_before_writing(self):
        self.events()
        self.assertEqual(self.save(), 0)
        path = self.archive / "manifest.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest["databases"][0]["relpath"] = "../data/events.sqlite3"
        path.write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Invalid database path"):
            self.load()
        self.assertFalse(self.restore.exists())

    def test_ledger_digest_is_verified_even_when_sqlite_integrity_passes(self):
        paper = self.source / "engine/memory_training/private/vibe_paper_desk.sqlite3"
        paper.parent.mkdir(parents=True)
        with closing(sqlite3.connect(paper)) as db, db:
            for table in ("desks", "plans"):
                db.execute(f"CREATE TABLE {table}(id TEXT, body BLOB, digest TEXT)")
            db.execute("INSERT INTO desks VALUES ('paper', ?, ?)",
                       (zlib.compress(b"{}"), hashlib.sha256(b"other").hexdigest()))
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        with self.assertRaisesRegex(ValueError, "ledger digest"):
            self.save()
        self.assertFalse((self.archive / "manifest.json").exists())

    def test_sandbox_excludes_private_files_and_user_overrides(self):
        self.events()
        (self.source / ".env").write_text("TEST=fixture")
        src = self.source / "engine/vendor/ndxbots/src/ndxbots/data"
        src.mkdir(parents=True)
        (src / "__init__.py").touch()
        target = self.home / "copy"
        shutil.copytree(self.source, target, ignore=runner._make_ignore(self.source))
        self.assertFalse((target / "data").exists())
        self.assertFalse((target / ".env").exists())
        self.assertTrue((target / src.relative_to(self.source) / "__init__.py").exists())
        fake = {"WINTER_ALLOW_REAL": "1", "OPENAI_API_KEY": "test", "WINTER_BUDGET_DB": str(self.source),
                "USER": "real-user", "USERNAME": "real-user", "LOGNAME": "real-user"}
        with patch.dict(os.environ, fake):
            env = runner.suite_environment(target)
            self.assertNotIn("WINTER_ALLOW_REAL", env)
            self.assertNotIn("OPENAI_API_KEY", env)
            self.assertEqual({env[key] for key in ("USERNAME", "USER", "LOGNAME")}, {"winter-test"})
            self.assertEqual(Path(env["WINTER_BUDGET_DB"]), target / "data/commander/winter_a5.sqlite3")

    def test_market_staging_only_accepts_pinned_inputs(self):
        pins = self.home / "test_market_inputs.json"
        (self.source / "bars.csv").write_bytes(b"synthetic prices")
        (self.source / "account.db").write_bytes(b"private")
        digest = hashlib.sha256(b"synthetic prices").hexdigest()
        pins.write_text(json.dumps({"bars.csv": digest}), encoding="utf-8")
        with patch.object(runner, "__file__", str(self.home / "runner.py")):
            self.assertEqual(runner.stage_market_inputs(self.source, self.restore), 1)
            self.assertEqual((self.restore / "data/bars.csv").read_bytes(), b"synthetic prices")
            self.assertFalse((self.restore / "data/account.db").exists())
            (self.source / "bars.csv").write_bytes(b"modified")
            with self.assertRaisesRegex(ValueError, "checksum"):
                runner.stage_market_inputs(self.source, self.archive)
            with self.assertRaisesRegex(ValueError, "panel"):
                runner.stage_price_panel(self.source / "bars.csv", self.archive)

    def test_archive_checks_entire_list_before_staging_and_refuses_overwrites(self):
        from scripts import stage_research_inputs as archives
        entries = ("summary.json", "stage/curve.csv")
        pins = tuple((name, 5, hashlib.sha256(b"input").hexdigest()) for name in entries)
        (self.source / "stage").mkdir()
        (self.source / entries[0]).write_bytes(b"input")
        (self.source / entries[1]).write_bytes(b"other")
        (self.source / "private.json").write_bytes(b"not part of the archive")
        with patch.object(archives, "_RUNS", pins):
            with self.assertRaisesRegex(ValueError, "checksum"):
                runner.stage_research_inputs(self.source, self.restore)
            self.assertFalse(self.restore.exists())
            (self.source / entries[1]).write_bytes(b"input")
            self.assertEqual(runner.stage_research_inputs(self.source, self.restore), 2)
            self.assertFalse((self.restore / "private.json").exists())
            with self.assertRaises(FileExistsError):
                runner.stage_research_inputs(self.source, self.restore)
            with self.assertRaises(ValueError):
                runner.stage_research_inputs(self.source, self.source / "nested")

    def test_case_report_distinguishes_skips_subtests_and_failures(self):
        target = self.source / "tests"
        target.mkdir()
        (target / "test_matrix.py").write_text(
            "import unittest\nclass Matrix(unittest.TestCase):\n"
            "    def test_ok(self):\n        with self.subTest(i=1): self.assertTrue(True)\n"
            "    def test_skip(self): self.skipTest('fixture')\n"
            "    def test_fail(self): self.fail('synthetic failure')\n", encoding="utf-8")
        report = self.home / "matrix.json"
        with patch.object(runner, "ROOT", self.source):
            rc = runner.main(["--suite", "root_tests", "--case-results", "--report", str(report)])
        self.assertEqual(rc, 1)
        cases = json.loads(report.read_text(encoding="utf-8"))["suites"][0]["cases"]
        self.assertEqual(cases["run"], 3)
        self.assertEqual(cases["passed"], ["test_matrix.Matrix.test_ok"])
        self.assertEqual(cases["subtests_passed"], ["test_matrix.Matrix.test_ok (i=1)"])
        self.assertEqual(cases["skipped"], ["test_matrix.Matrix.test_skip"])
        self.assertEqual(cases["failed"], ["test_matrix.Matrix.test_fail"])

    def test_child_failure_propagates_to_process_status_and_report(self):
        target = self.source / "tests"
        target.mkdir()
        (target / "test_failure.py").write_text(
            "import unittest\nclass Failure(unittest.TestCase):\n"
            "    def test_failure(self): self.fail('synthetic failure')\n", encoding="utf-8")
        report = self.home / "report.json"
        with patch.object(runner, "ROOT", self.source):
            rc = runner.main(["--suite", "root_tests", "--report", str(report)])
        self.assertEqual(rc, 1)
        suite = json.loads(report.read_text(encoding="utf-8"))["suites"][0]
        self.assertEqual(suite["exit_code"], 1)
        self.assertIn("synthetic failure", "\n".join(suite["tail"]))

    def test_background_failure_cannot_be_hidden_by_main_thread_success(self):
        target = self.source / "tests"
        target.mkdir()
        (target / "test_thread.py").write_text(
            "import threading, unittest\nclass ThreadFailure(unittest.TestCase):\n"
            "    def test_worker(self):\n"
            "        def fail(): raise RuntimeError('synthetic worker failure')\n"
            "        thread = threading.Thread(target=fail)\n"
            "        thread.start()\n"
            "        thread.join()\n", encoding="utf-8")
        report = self.home / "worker.json"
        with patch.object(runner, "ROOT", self.source):
            rc = runner.main(["--suite", "root_tests", "--report", str(report)])
        self.assertEqual(rc, 1)
        suite = json.loads(report.read_text(encoding="utf-8"))["suites"][0]
        self.assertIn("synthetic worker failure", "\n".join(suite["tail"]))
        self.assertIn("unhandled exception", suite["tail"][-1])

    def test_worker_uses_suite_package_and_a_fresh_ledger_per_case(self):
        target = self.source / "engine/modules/news/tests"
        target.mkdir(parents=True)
        (target / "fixture.py").write_text("NAME = 'local'", encoding="utf-8")
        (target / "test_ledgers.py").write_text(
            "import os, unittest\nfrom pathlib import Path\nfrom tests.fixture import NAME\n"
            "class Budget(unittest.TestCase):\n"
            "    def test_one(self):\n"
            "        self.assertEqual(NAME, 'local')\n"
            "        ledger = Path(os.environ['WINTER_BUDGET_DB'])\n"
            "        self.assertTrue(ledger.is_relative_to(os.environ['WINTER_TEST_ROOT']))\n"
            "        self.assertFalse(ledger.exists())\n"
            "        ledger.touch()\n"
            "        self.assertTrue(Path(os.environ['WINTER_BUDGET_DB']).exists())\n"
            "    test_two = test_one\n", encoding="utf-8")
        report = self.home / "budget-report.json"
        with patch.object(runner, "ROOT", self.source):
            rc = runner.main(["--suite", "news_tests", "--report", str(report)])
        suite = json.loads(report.read_text(encoding="utf-8"))["suites"][0]
        self.assertEqual(rc, 0, suite["tail"])
        self.assertIn("Ran 2 tests", "\n".join(suite["tail"]))
        self.assertFalse((target / "__init__.py").exists())
