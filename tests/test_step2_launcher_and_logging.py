"""Step 2 acceptance tests: rotating log handler, occupied-port exit code, missing-price throttling."""
from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import socket
import tempfile
import unittest

import runtime

runtime.configure(preserve_test_env=True)
import server
from winter_agents import forward_monitor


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
            rc = server.main(["--port", str(port), "--background"])
            self.assertNotEqual(rc, 0)

    def test_missing_price_summary_compacts_ticker_list(self):
        exc = ValueError("Missing quotes: US.AAPL, US.MSFT, US.NVDA, US.AMZN, US.META, US.GOOGL, US.TSLA, US.AVGO")
        summary = forward_monitor._summarize_forward_error(exc)
        self.assertIn("missing_symbols_count=8", summary)
        self.assertNotIn("US.AVGO", summary)


if __name__ == "__main__":
    unittest.main()
