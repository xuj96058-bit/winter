"""Run one copied suite offline. Keep the production budget rules intact."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import threading
import unittest


class IsolatedResult(unittest.TextTestResult):
    """Each test sees a new ledger. Retries and workers within it share one."""

    def startTest(self, test):
        super().startTest(test)
        self._saved_db = os.environ["WINTER_BUDGET_DB"]
        database = Path(os.environ["WINTER_TEST_ROOT"]) / "data" / "test-ledgers" / f"{self.testsRun}.sqlite3"
        database.parent.mkdir(parents=True, exist_ok=True)
        os.environ["WINTER_BUDGET_DB"] = str(database)

    def stopTest(self, test):
        os.environ["WINTER_BUDGET_DB"] = self._saved_db
        super().stopTest(test)


def _offline(event, args):
    if event == "socket.connect":
        address = args[1]
        if isinstance(address, tuple) and address[0] not in {"localhost", "127.0.0.1", "::1"}:
            raise OSError("External network disabled in isolated tests")


if __name__ == "__main__":
    if os.environ.get("WINTER_ISOLATED_TEST") != "1" or not os.environ.get("WINTER_TEST_ROOT"):
        raise SystemExit("Use step0_isolated_baseline_tests.py to create a disposable copy.")
    sys.addaudithook(_offline)
    # A file-based invocation normally prepends scripts/ rather than the suite.
    sys.path[0] = str(Path.cwd())
    runner = unittest.TextTestRunner(resultclass=IsolatedResult)
    # unittest normally prints an uncaught worker exception but still reports
    # success if the main test thread returns without raising.
    failed_worker = threading.Event()
    def worker_error(args):
        if args.exc_type is not SystemExit or args.exc_value.code not in (None, 0):
            failed_worker.set()
        threading.__excepthook__(args)

    threading.excepthook = worker_error
    program = unittest.main(module=None, testRunner=runner, exit=False)
    if failed_worker.is_set():
        raise SystemExit("FAILED: unhandled exception in a test worker")
    if not program.result.testsRun:
        raise SystemExit("FAILED: no tests were run")
    raise SystemExit(not program.result.wasSuccessful())
