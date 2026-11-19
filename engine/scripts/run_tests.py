"""Run all local and vendored unittest tests with offline safeguards.

Usage: python scripts/run_tests.py [--output runs/test_results.json]
No pytest installation is required. Test fixtures may use temporary directories;
the runner writes no persistent file unless --output is explicitly supplied.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from datetime import datetime, timezone
import importlib
import io
import json
import os
from pathlib import Path
import socket
import sys
import time
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True


class DetailedResult(unittest.TextTestResult):
    """Keep explicit test identities, including skips and import failures."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.records: list[dict] = []

    def addSuccess(self, test):
        super().addSuccess(test)
        self.records.append({"id": test.id(), "status": "passed"})

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self.records.append({"id": test.id(), "status": "failed", "traceback": self._exc_info_to_string(err, test)})

    def addError(self, test, err):
        super().addError(test, err)
        self.records.append({"id": test.id(), "status": "error", "traceback": self._exc_info_to_string(err, test)})

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        self.records.append({"id": test.id(), "status": "skipped", "reason": reason})

    def addExpectedFailure(self, test, err):
        super().addExpectedFailure(test, err)
        self.records.append({"id": test.id(), "status": "expected_failure", "traceback": self._exc_info_to_string(err, test)})

    def addUnexpectedSuccess(self, test):
        super().addUnexpectedSuccess(test)
        self.records.append({"id": test.id(), "status": "unexpected_success"})

    def addSubTest(self, test, subtest, err):
        super().addSubTest(test, subtest, err)
        if err is not None:
            self.records.append({"id": subtest.id(), "status": "subtest_failed", "traceback": self._exc_info_to_string(err, test)})


def run(project: Path, verbose: bool = False) -> dict:
    vendor = project / "vendor" / "ndxbots"
    roots = {"project": project / "tests", "vendor": vendor / "tests"}
    for folder in (project / "src", vendor / "src", vendor / "tests", project / "tests"):
        if not folder.is_dir():
            raise FileNotFoundError(f"Required source/test directory missing: {folder}")
    source_paths = [str(project / "src"), str(vendor / "src"), str(vendor / "tests"), str(project / "tests")]
    sys.path[:0] = source_paths
    environment = {
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHON_DOTENV_DISABLED": "1",  # Also inherited by the offline worker CLI test.
        "PYTHONPATH": os.pathsep.join(source_paths),
    }
    blocked_connections = []

    def block_network(*args, **kwargs):
        # Do not serialize host arguments: no secrets or addresses enter reports.
        blocked_connections.append("Network access attempted by a test and blocked")
        raise RuntimeError("Network access is disabled by the offline test runner")

    runner_log, test_output = io.StringIO(), io.StringIO()
    started = time.monotonic()
    discovered = {}
    with ExitStack() as stack:
        stack.enter_context(patch.dict(os.environ, environment))
        stack.enter_context(patch("dotenv.load_dotenv", return_value=False))
        # Most vendor tests inject fake SDKs. Block accidental actual connections.
        for target in ("socket.create_connection", "socket.getaddrinfo", "socket.socket.connect", "socket.socket.connect_ex", "socket.socket.sendto"):
            stack.enter_context(patch(target, side_effect=block_network))
        with redirect_stdout(test_output), redirect_stderr(test_output):
            importlib.import_module("ndxbots.config")
            suite = unittest.TestSuite()
            for name, folder in roots.items():
                # A separate loader prevents the first discover() top-level path
                # from being reused for the second independent test directory.
                loader = unittest.TestLoader()
                found = loader.discover(str(folder), pattern="test_*.py", top_level_dir=str(folder))
                discovered[name] = {
                    "directory": str(folder),
                    "files": [str(p.relative_to(project)) for p in sorted(folder.glob("test_*.py"))],
                    "test_count": found.countTestCases(),
                    "discovery_errors": list(loader.errors),
                }
                suite.addTests(found)
            result = unittest.TextTestRunner(stream=runner_log, verbosity=2 if verbose else 1, resultclass=DetailedResult).run(suite)

    limitations = [
        "Tests use local/synthetic fixtures and mocked broker APIs; no live Futu, brokerage, or remote data service was exercised.",
        "The real child-process tests only test timeout cleanup and rejection of a forbidden worker operation before SDK initialization.",
    ]
    for test, reason in result.skipped:
        limitations.append(f"Skipped {test.id()}: {reason}")
    for name, discovered_group in discovered.items():
        if not discovered_group["test_count"]:
            limitations.append(f"No tests discovered in {name}")
        if discovered_group["discovery_errors"]:
            limitations.append(f"{name}: {len(discovered_group['discovery_errors'])} import/discovery errors; see discovery_errors and test tracebacks")
    successful = result.wasSuccessful() and not blocked_connections and all(group["test_count"] for group in discovered.values())
    records = result.records
    return {
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "python_executable": sys.executable,
        "python_version": sys.version.split()[0],
        "project_root": str(project),
        "elapsed_seconds": round(time.monotonic() - started, 3),
        "successful": successful,
        "tests_run": result.testsRun,
        "failures": len(result.failures), "errors": len(result.errors),
        "skipped": len(result.skipped), "expected_failures": len(result.expectedFailures),
        "unexpected_successes": len(result.unexpectedSuccesses),
        "status_counts": dict(Counter(record["status"] for record in records)),
        "network_access_blocked": True,
        "blocked_network_attempts": len(blocked_connections),
        "dotenv_loading_disabled": True,
        "bytecode_writing_disabled": True,
        "discovery": discovered,
        "limitations": limitations,
        "tests": records,
        "unittest_output": runner_log.getvalue(),
        "captured_test_output": test_output.getvalue(),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Optional JSON report destination")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    report = run(Path(__file__).resolve().parents[1], args.verbose)
    if args.output:
        destination = args.output.resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    summary_keys = ("successful", "tests_run", "failures", "errors", "skipped", "expected_failures", "unexpected_successes", "elapsed_seconds", "blocked_network_attempts")
    summary = {key: report[key] for key in summary_keys}
    summary["test_groups"] = {name: group["test_count"] for name, group in report["discovery"].items()}
    summary["report"] = str(args.output.resolve()) if args.output else None
    print(json.dumps(summary, indent=2))
    if not report["successful"]:
        print(report["unittest_output"], file=sys.stderr)
    if report["skipped"]:
        print("\n".join(item for item in report["limitations"] if item.startswith("Skipped ")), file=sys.stderr)
    return 0 if report["successful"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
