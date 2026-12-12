"""Step 2 acceptance tests: rotating log handler, occupied-port exit code, missing-price throttling."""
from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import socket
import subprocess
import sqlite3
from contextlib import closing
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import runtime

runtime.configure(preserve_test_env=True)
import server
import bootstrap
import news_api
from scripts.step0_isolated_baseline_tests import suite_environment
from scripts.step0_backup_and_verify import verify_restored_samples
from winter_agents import a1, forward_monitor, research_budget


class TestStep2LauncherAndLogging(unittest.TestCase):
    def test_rotating_log_handler_configured(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = server.configure_logging(Path(tmp))
            handlers = [h for h in logging.getLogger().handlers if isinstance(h, RotatingFileHandler)]
            matched = [h for h in handlers if Path(h.baseFilename) == log_path]
            self.assertEqual(len(matched), 1)
            self.assertEqual(matched[0].maxBytes, 10 * 1024 * 1024)
            self.assertEqual(matched[0].backupCount, 5)
            logging.getLogger().removeHandler(matched[0])
            matched[0].close()

    def test_port_occupied_by_non_winter_returns_nonzero(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as blocker:
            blocker.bind(("127.0.0.1", 0))
            blocker.listen(1)
            port = blocker.getsockname()[1]
            with patch.object(news_api, "Journal") as journal:
                rc = server.main(["--port", str(port), "--background"])
                journal.assert_not_called()
            self.assertNotEqual(rc, 0)

    def test_duplicate_launch_only_opens_existing_instance(self):
        health = {"service": "winter-commander", "installation": str(runtime.ROOT)}
        with (patch.object(server, "DesktopServer", side_effect=OSError()),
              patch.object(server, "_probe_existing_instance", return_value=health),
              patch.object(server.webbrowser, "open") as browser,
              patch.object(server, "Coordinator") as coordinator):
            self.assertEqual(server.main(["--open"]), 0)
            browser.assert_called_once_with("http://127.0.0.1:8766")
            coordinator.assert_not_called()

    def test_service_lock_precedes_opening_journals_even_on_another_port(self):
        lock = runtime.storage_root() / runtime.SERVICE_LOCK
        with (runtime.try_file_lock(lock) as held, patch.object(server, "DesktopServer") as constructor,
              patch.object(server, "_probe_existing_instance", return_value=None) as probe,
              patch.object(server.webbrowser, "open") as browser):
            self.assertTrue(held)
            self.assertEqual(server.main(["--port", "8876", "--background"]), 1)
            constructor.assert_not_called()
            probe.return_value = {"service": "winter-commander", "installation": str(runtime.ROOT)}
            self.assertEqual(server.main(["--open"]), 0)
            browser.assert_called_once_with("http://127.0.0.1:8766")
            constructor.assert_not_called()

    def test_isolated_storage_paths_and_journals(self):
        self.assertEqual(a1.PRIVATE, runtime.storage_root() / "engine/memory_training/private")
        self.assertEqual(a1.WEEKLY_DB, Path(os.environ["EARLY_WINTER_WEEKLY_DB"]))
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"WINTER_TEST_ROOT": tmp}):
            root = Path(tmp).resolve()
            runtime.configure(preserve_test_env=True)
            self.assertEqual(Path(os.environ["WINTER_BUDGET_DB"]), root / "data/commander/winter_a5.sqlite3")
            self.assertEqual(Path(os.environ["NEWS_DATA_DIR"]), root / "engine/modules/news/data")
            with news_api.WinterServer(0, data_dir=root / "custom") as api:
                self.assertEqual(api.news_db, root / "custom/news.sqlite3")
                self.assertEqual(Path(api.journal.path), root / "custom/events.sqlite3")
            with news_api.WinterServer(0) as api:
                self.assertEqual(Path(api.journal.path), root / "data/events.sqlite3")
                self.assertEqual(Path(api.demo.path), root / "data/examples.sqlite3")

    def test_launcher_workers_and_background_exit_status(self):
        for flags, count in (([], "1"), (["--workers", "3"], "3")):
            with (patch.object(sys, "argv", ["bootstrap.py", "--background", *flags]),
                  patch.object(bootstrap, "setup_lock"), patch.object(bootstrap, "install"),
                  patch.object(bootstrap.subprocess, "run") as run):
                run.return_value.returncode = 17
                self.assertEqual(bootstrap.main(), 17)
                args = run.call_args.args[0]
                self.assertEqual(args[args.index("--workers") + 1], count)
                self.assertIn("--background", args)
                self.assertNotIn("--open", args)

    def test_standalone_news_startup_ledger_can_be_verified_before_commander_exists(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            path = root / "data/commander/winter_a5.sqlite3"
            path.parent.mkdir(parents=True)
            with closing(sqlite3.connect(path)) as db:
                research_budget.ensure_daily_schema(db)
            checks = verify_restored_samples(root)
            self.assertEqual(checks["daily_budget_reservations"], 0)
            self.assertNotIn("known_conversation", checks)
            with closing(sqlite3.connect(path)) as db:
                db.execute("CREATE TABLE conversations (id TEXT, created_at TEXT)")
            with self.assertRaises(sqlite3.OperationalError):
                verify_restored_samples(root)

    def test_server_passes_workers_and_one_database_to_monitors(self):
        with (tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {}),
              patch.object(server, "DesktopServer") as constructor,
              patch.object(server, "initialize_local_stores"),
              patch.object(server, "Coordinator") as coordinator, patch.object(server, "PaperExecution"),
              patch.object(server, "WorkbenchSources") as sources,
              patch("winter_agents.forward_monitor.start_monitor"),
              patch("winter_agents.vibe_daily.start_monitor"),
              patch("winter_agents.daily_news_schedule.start_monitor") as daily):
            httpd = constructor.return_value
            httpd.news_db = Path(tmp) / "news.sqlite3"
            self.assertEqual(server.main(["--background", "--workers", "2", "--state-dir", tmp]), 0)
            self.assertEqual(coordinator.call_args.kwargs["worker_count"], 2)
            self.assertEqual(Path(os.environ["WINTER_BUDGET_DB"]), Path(tmp).resolve() / "winter_a5.sqlite3")
            self.assertEqual(sources.call_args.args[0], httpd.news_db)
            self.assertEqual(daily.call_args.args[1], httpd.news_db)

    def test_import_failure_leaves_traceback_in_isolated_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            cmd = [sys.executable, "-B", "-c", "import sys; sys.modules['news_api']=None; import server"]
            proc = subprocess.run(cmd, cwd=runtime.ROOT, env=suite_environment(root), capture_output=True)
            self.assertNotEqual(proc.returncode, 0)
            log = (root / "data/winter.log").read_text(encoding="utf-8")
            self.assertIn("Traceback", log)
            self.assertIn("news_api", log)

    def test_missing_price_summary_compacts_ticker_list(self):
        exc = ValueError("Missing quotes: US.AAPL, US.MSFT, US.NVDA, US.AMZN, US.META, US.GOOGL, US.TSLA, US.AVGO")
        summary = forward_monitor._summarize_forward_error(exc)
        self.assertIn("missing_symbols_count=8", summary)
        self.assertNotIn("US.AVGO", summary)


if __name__ == "__main__":
    unittest.main()
