import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import date, datetime, time, timedelta
from pathlib import Path
from unittest.mock import patch

from winter_agents import a1, a3, department_backtest_runner as runner, research_archives


class ConfiguredStrategyBacktests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        private = self.root / "engine/memory_training/private"
        cache = private / "sector_price_cache"
        cache.mkdir(parents=True)
        for key, value in (("INSTALL", self.root), ("PRIVATE", private)):
            location = patch.object(a1, key, value)
            location.start()
            self.addCleanup(location.stop)
        self.days = [date(2025, 2, 3) + timedelta(days=i) for i in range(28)
                     if (date(2025, 2, 3) + timedelta(days=i)).weekday() < 5]
        times = [int(datetime.combine(d, time(10), a3.NY).timestamp()) for d in self.days]
        for symbol, closes in (("SPY", [80] * 20), ("NVDA", [10,10,10,12,14,13,11,9,11,13]*2)):
            chart = dict(meta=dict(symbol=symbol, dataGranularity="1d"), timestamp=times,
                         indicators=dict(quote=[dict(open=closes, close=closes)]))
            (cache / (symbol + ".json")).write_text(json.dumps(dict(chart=dict(result=[chart]))))
        self.rule = dict(symbol="NVDA", target_pct=60, frequency="daily", slippage_bps=5, commission_bps=5,
                         entry=dict(kind="sma_cross", fast=2, slow=3, direction="above"),
                         exit=dict(kind="sma_cross", fast=2, slow=3, direction="below"))
        self.record = dict(id="NVDA-version", method="custom_rules_v1", rule_spec=self.rule)
        self.opts = dict(dataset_id="price_cache", start=self.days[3].isoformat(), end=self.days[-1].isoformat(),
                         initial_cash=20000, commission_bps=0, slippage_bps=0)

    def save(self, **changes):
        return runner.run(self.record["id"], self.record, **dict(self.opts, **changes))

    def detail(self, identifier):
        return research_archives.read_archive(self.root, identifier)["detail"]

    def test_ledger_uses_capital_costs_dates_and_archives_reproducibly(self):
        data, = runner.datasets(self.record["id"], self.record)
        self.assertEqual((data["start"], data["end"]), (self.days[3].isoformat(), self.days[-1].isoformat()))
        key = self.save()
        base = self.detail(key)
        self.assertEqual(self.save(), key)
        self.assertEqual([x["id"] for x in research_archives.list_archives(self.root)], [key])
        self.assertEqual(base["metrics"]["initial_cash"], 20000)
        self.assertGreater(len(base["fills"]), 1)
        self.assertEqual({row["symbol"] for row in base["source"]}, {"SPY", "NVDA"})
        double = self.detail(self.save(initial_cash=40000))
        self.assertAlmostEqual(double["fills"][0]["shares"], base["fills"][0]["shares"] * 2)
        fee = self.detail(self.save(commission_bps=13))
        slip = self.detail(self.save(slippage_bps=3))
        self.assertGreater(fee["metrics"]["commission"], 0)
        self.assertEqual(fee["metrics"]["slippage_cost"], 0)
        self.assertGreater(slip["metrics"]["slippage_cost"], 0)
        self.assertEqual(slip["metrics"]["commission"], 0)
        self.assertLess(fee["metrics"]["final_nav"], base["metrics"]["final_nav"])
        self.assertEqual(self.rule["commission_bps"], 5)
        d = self.days[8].isoformat()
        one = self.detail(self.save(start=d, end=d))
        self.assertEqual((one["start"], one["end"], len(one["nav"])), (d, d, 1))
        with self.assertRaises(ValueError):
            self.save(dataset_id="sector_5m")
        with self.assertRaises(ValueError):
            self.save(start=self.days[0].isoformat())
        with self.assertRaises(ValueError):
            self.save(initial_cash=float("nan"))
        self.assertEqual(len(research_archives.list_archives(self.root)), 5)

    def test_revoked_source_hides_header_detail_and_assistant_followup(self):
        path = self.root / "data/commander/winter_a5.sqlite3"
        path.parent.mkdir(parents=True)
        with closing(sqlite3.connect(path)) as jobs, jobs:
            jobs.execute("CREATE TABLE jobs(id TEXT PRIMARY KEY, result TEXT, report_job_id TEXT)")
            jobs.execute("INSERT INTO jobs VALUES('draft',?,NULL)", (json.dumps({"strategy_draft":{"type":"strategy_draft"}}),))
            jobs.execute("INSERT INTO jobs VALUES('run','{}','draft')")
        self.record.update(job_id="run", source_job_id="draft")
        key = self.save()
        self.assertEqual(self.detail(key)["source_jobs"], ["run", "draft"])
        with closing(sqlite3.connect(path)) as jobs, jobs:
            jobs.execute("UPDATE jobs SET result=? WHERE id='draft'", (json.dumps({"strategy_draft": {
                "required_task_sources": ["task_document:missing"], "department_references": []}}),))
        self.assertIsNone(research_archives.read_archive(self.root, key))
        self.assertEqual(research_archives.list_archives(self.root), [])
        with self.assertRaisesRegex(ValueError, "來源"):
            self.save(commission_bps=3)
