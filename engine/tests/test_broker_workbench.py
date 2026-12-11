"""Boundary tests for explicit NDx research operations and session credentials."""
from pathlib import Path
import os
import sys
import subprocess
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from early_winter.workbench.broker import OPERATIONS, task_command, task_environment, validate_connection, private_data_directory
from early_winter.workbench.paper_account import query_paper_account


class BrokerBoundaryTests(unittest.TestCase):
    def test_paper_snapshot_checks_identity_and_uses_scrubbed_child(self):
        with patch.dict(os.environ, {"FUTU_TRADE_PASSWORD": "fixture"}), patch(
                "early_winter.workbench.paper_account.subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, '{"env":"SIMULATE","acc_id":19,"nav":100.0}')
            result = query_paper_account(ROOT, ROOT / ".local/ndxbots", "localhost", 11111, account_id=19)
            self.assertEqual(result["nav"], 100.0)
            self.assertEqual(run.call_args.args[0][-1], "19")
            self.assertNotIn("FUTU_TRADE_PASSWORD", run.call_args.kwargs["env"])
            with self.assertRaisesRegex(ValueError, "不符"):
                query_paper_account(ROOT, ROOT / ".local/ndxbots", "localhost", 11111, account_id=20)
            run.return_value = subprocess.CompletedProcess([], 0, '{"env":"REAL","accounts":[]}')
            with self.assertRaisesRegex(ValueError, "無法讀取"):
                query_paper_account(ROOT, ROOT / ".local/ndxbots", "localhost", 11111)

    def test_child_environment_isolated_and_does_not_load_dotenv(self):
        original = {"PATH": "runtime", "SYSTEMROOT": "system", "FUTU_HOST": "old",
                    "FUTU_TRADE_PASSWORD": "private", "OPENAI_API_KEY": "private",
                    "TELEGRAM_BOT_TOKEN": "private", "SEC_USER_AGENT": "private-contact",
                    "INTRADAY_DIR": "other", "KLINE_END": "2000-01-01"}
        before = original.copy()
        result = task_environment(ROOT, ROOT / ".local/ndxbots", "127.0.0.1", 11111, original)
        self.assertEqual(original, before)
        self.assertEqual(result["FUTU_HOST"], "127.0.0.1")
        self.assertEqual(result["PYTHON_DOTENV_DISABLED"], "1")
        self.assertNotIn("FUTU_TRADE_PASSWORD", result)
        self.assertNotIn("OPENAI_API_KEY", result)
        self.assertNotIn("TELEGRAM_BOT_TOKEN", result)
        self.assertNotIn("SEC_USER_AGENT", result)
        self.assertNotIn("INTRADAY_DIR", result)
        self.assertNotIn("KLINE_END", result)
        self.assertEqual(result["PYTHONPATH"], str(ROOT / "vendor/ndxbots/src"))

    def test_research_dispatch_cannot_submit_orders(self):
        for operation in OPERATIONS:
            command = task_command(operation, ROOT / ".local/ndxbots")
            self.assertFalse(set(command) & {"--submit", "--confirm-real", "--unlock", "place", "cancel", "run", "tick"})
        self.assertEqual(task_command("accounts", ROOT)[-1], "accounts")
        for operation in ["place", "cancel", "run", "ndxbots.order", "--submit", "accounts; place"]:
            with self.assertRaises(ValueError):
                task_command(operation, ROOT)

    def test_dates_validated_before_process(self):
        for kwargs in [{"start": "bad"}, {"end": "2020-12-31"}, {"end": "2026-02-30"}]:
            with self.assertRaises(ValueError):
                task_command("intraday", ROOT, **kwargs)
        command = task_command("intraday", ROOT, start="2026-01-01", end="2026-02-01")
        self.assertEqual(command[-4:], ["--start", "2026-01-01", "--end", "2026-02-01"])

    def test_connection_validation(self):
        self.assertEqual(validate_connection("localhost", 11111), ("localhost", 11111))
        for host, port in [("", 11111), ("https://localhost/", 11111), ("local;calc", 11111),
                           ("localhost", True), ("localhost", 0), ("localhost", 65536)]:
            with self.assertRaises(ValueError):
                validate_connection(host, port)

    def test_sentiment_paths_belong_to_selected_data_root(self):
        command = task_command("sentiment", ROOT / ".local/ndxbots")
        self.assertIn(str(ROOT / ".local/ndxbots/panel/daily.parquet"), command)
        self.assertIn(str(ROOT / ".local/ndxbots/research/sentiment_qqq"), command)

    def test_research_writes_cannot_target_tracked_project_folders(self):
        self.assertEqual(private_data_directory(ROOT, ROOT / ".local/ndxbots"), ROOT / ".local/ndxbots")
        for path in (ROOT, ROOT / "data", ROOT / "vendor/ndxbots/data", ""):
            with self.assertRaises(ValueError):
                private_data_directory(ROOT, path)



if __name__ == "__main__":
    unittest.main()
