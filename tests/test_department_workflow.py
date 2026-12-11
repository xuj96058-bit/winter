from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, time, date, timedelta
import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from winter_agents import a1, a3
from winter_agents.department_workflow import DepartmentWorkflow


def synthetic_backtests():
    """Run the installed engine against the same archived bars for each target."""
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        prices = root / "sector_price_cache"
        prices.mkdir()
        start = date(2025, 1, 1)
        days = [start + timedelta(days=i) for i in range(200) if (start + timedelta(days=i)).weekday() < 5]
        for symbol, slope in (("XLE", 0.5), ("XLU", 0.4), ("SPY", 0.1)):
            closes = [100 + slope * i + (i % 23) * 0.9 for i in range(len(days))]
            chart = {"meta": {"symbol": symbol, "dataGranularity": "1d"},
                     "timestamp": [int(datetime.combine(d, time(9, 30), a3.NY).timestamp()) for d in days],
                     "indicators": {"quote": [{"open": [v - 0.1 for v in closes], "close": closes}]}}
            (prices / (symbol + ".json")).write_text(json.dumps({"chart": {"result": [chart]}}))
        results = {}
        with patch.object(a1, "PRIVATE", root):
            for symbol, target in (("XLE", 100), ("XLE", 25), ("XLE", 20), ("XLU", 30), ("XLU", 35)):
                options = {} if target == 100 else {"target_pct": target}
                task = {"question": f"Backtest ten-day {symbol} momentum relative to SPY",
                        "as_of": "2026-01-01", "options": options}
                results[symbol, target] = a3.run_backtest(task, lambda msg: None)
        return results


class DepartmentHandoffTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.results = synthetic_backtests()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.enterContext(patch("winter_agents.strategy_library.a1", SimpleNamespace(PRIVATE=Path(self.tmp.name))))
        self.workflow = DepartmentWorkflow(self.tmp.name)

    def record(self, symbol, target):
        return self.workflow.record_backtest(symbol + str(target), self.results[symbol, target])["id"]

    def test_distinct_rounds_signed_artifacts_and_legacy_adoption(self):
        old = self.results["XLE", 100]
        self.assertNotIn("target_pct", old)
        with closing(sqlite3.connect(self.workflow.jobs_path)) as db, db:
            db.execute("CREATE TABLE jobs(id,route,status,result)")
            db.execute("INSERT INTO jobs VALUES (?,?,?,?)", ("old", "a3", "completed", json.dumps({"a3": old})))
            db.execute("INSERT INTO jobs VALUES (?,?,?,?)", ("failed", "a3", "failed", json.dumps({"a3": old})))
        version, = self.workflow.snapshot()["versions"]
        self.assertEqual((version["job_id"],version["target_pct"]), ("old", 100))
        self.assertEqual(self.record("XLE", 100), version["id"])
        self.assertEqual(self.workflow.snapshot()["versions"][0]["backtest_jobs"], ["old", "XLE100"])
        with self.assertRaises(ValueError):
            self.workflow.select_candidate(version["id"])
        with self.assertRaises(ValueError):
            self.workflow.record_backtest("bad", dict(old, symbol="XLU"))
        with self.assertRaises(ValueError):
            self.workflow.record_backtest("old", self.results["XLE", 20])
        self.record("XLE", 20)
        self.assertEqual(self.workflow.select_candidate(version["id"])["round_count"], 2)
        self.assertEqual(self.workflow.snapshot()["executors"], [])

    def test_selection_stays_pending_after_retest_and_restart(self):
        first = self.record("XLE", 25)
        second = self.record("XLE", 20)
        self.assertNotEqual(self.results["XLE", 20]["full"]["nav"], self.results["XLE", 25]["full"]["nav"])
        self.assertGreater(self.results["XLE", 20]["full"]["metrics"]["trade_count"], 0)
        selected = self.workflow.select_candidate(second)
        self.assertEqual((selected["state"], selected["review"]), ("selected", None))
        self.assertEqual(self.workflow.select_candidate(second), selected)
        self.assertFalse(hasattr(self.workflow, "review"))
        with self.assertRaises(ValueError):
            self.workflow.authorize(second, confirmed=True)
        self.record("XLE", 100)
        saved = DepartmentWorkflow(self.tmp.name).snapshot()
        self.assertEqual(saved["executors"], [])
        self.assertEqual(saved["paper_cycles"], [])
        sources = {version["id"]: version for version in saved["versions"]}
        self.assertEqual((sources[first]["state"], sources[second]["state"]), ("tested", "selected"))
        self.assertTrue(all(v["execution_state"] == "never_authorized" for v in sources.values()))
        self.assertEqual({event["action"] for event in saved["activity"]}, {"backtested", "selected"})

    def test_concurrent_registration_deduplicates_retests(self):
        def register(job):
            return self.workflow.record_backtest(job, self.results["XLE", 25])["id"]
        with ThreadPoolExecutor(2) as pool:
            ids = list(pool.map(register, ("job-x", "job-y")))
        self.assertEqual(ids[0], ids[1])
        version, = self.workflow.snapshot()["versions"]
        self.assertEqual(version["round_count"], 1)
        with self.assertRaises(ValueError):
            self.workflow.select_candidate(version["id"])
