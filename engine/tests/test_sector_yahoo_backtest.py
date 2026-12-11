"""Monthly calendar and shared-budget checks; no provider requests are made."""
from argparse import Namespace
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from scripts import run_sector_yahoo_backtest as yahoo
from early_winter.workbench.research_api import Budget, write_json


def news_row(identifier, published="2025-01-15T00:00:00Z", available="2025-01-16T23:00:00Z", **changes):
    return {"id": identifier, "published_at": published, "available_at": available,
            "url": "https://finance.yahoo.com/news/" + identifier, "text": "Frozen dated article.", **changes}


class YahooCalendarTests(unittest.TestCase):
    def test_twelve_fixed_dates_and_newly_available_triggers(self):
        news = [news_row("JAN"),
                news_row("LATE", "2025-01-17T00:00:00Z", "2025-01-18T23:00:00Z"),
                news_row("FUTURE_PUBLICATION", "2025-02-17T00:00:00Z", "2025-02-15T23:00:00Z")]
        events = yahoo.build_monthly_events(news)
        self.assertEqual([e["as_of"] for e in events], [f"2025-{m:02}-16T23:00:00+00:00" for m in range(1, 13)])
        self.assertTrue(all(e["monthly_review"] for e in events))
        self.assertEqual(events[0]["trigger_ids"], ["JAN"])
        self.assertEqual(events[1]["trigger_ids"], ["LATE"])
        self.assertEqual(events[2]["trigger_ids"], ["FUTURE_PUBLICATION"])
        first = yahoo.base.news_at(news, events[0])
        changed = deepcopy(news)
        changed[1]["text"] = "Later article mutated; cannot change January."
        self.assertEqual(first, yahoo.base.news_at(changed, events[0]))
        self.assertEqual([row["id"] for row in first], ["JAN"])

    def test_two_same_day_yahoo_articles_per_month_and_original_rows_unchanged(self):
        original = [news_row("ORIGINAL-" + str(i), url="https://official.example/" + str(i)) for i in range(63)]
        added = [news_row(f"YAHOO-{month}-{n}", f"2025-{month:02}-15T00:00:00Z", f"2025-{month:02}-16T23:00:00Z")
                 for month in range(1, 13) for n in range(2)]
        cohort = yahoo.validate_cohort(original + added, original)
        self.assertEqual(cohort["yahoo_sources"], 24)
        changed = deepcopy(original + added)
        changed[0]["text"] = "Changed original data"
        with self.assertRaisesRegex(ValueError, "unchanged"):
            yahoo.validate_cohort(changed, original)
        late = deepcopy(added)
        late[0]["available_at"] = "2025-01-17T00:00:00Z"
        with self.assertRaisesRegex(ValueError, "unavailable"):
            yahoo.validate_cohort(original + late, original)


class YahooSharedBudgetTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.args = Namespace(original_run=root / "original", out=root / "supplement", data_dir=root / "data")
        self.args.original_run.mkdir()
        self.args.out.mkdir()
        self.original = {"runtime_hashes": yahoo.base.runtime_hashes(), "api_budget_usd": 15,
                         "api_request_limit": 200, "timeout_seconds": 14400}
        self.original["protocol_sha256"] = yahoo.base.digest(self.original)
        write_json(self.args.original_run / "protocol.json", self.original)
        write_json(self.args.original_run / "comparison.json", {"status": "completed", "protocol": self.original})
        self.ledger = self.args.original_run / "budget.json"
        Budget(self.ledger, **yahoo.SHARED_LIMITS)
        self.plan = {"shared_budget_path": str(self.ledger.resolve()), "protocol_sha256": "supplement-test",
                     "original_protocol_sha256": self.original["protocol_sha256"]}

    def test_only_original_ledger_records_spending_and_incremental_cost(self):
        budget = yahoo.shared_budget(self.args, self.plan, require_completed=True)
        self.assertEqual(budget.path, self.ledger.resolve())
        start = yahoo.start_receipt(self.args, self.plan, budget)
        self.assertEqual(start["cost_before_usd"], 0)
        identifier = budget.reserve({"model": "gpt-6.1-sol", "service_tier": "default", "max_output_tokens": 1, "input": []}, "offline-ledger-test")
        budget.settle(identifier, {"input_tokens": 100, "output_tokens": 1})
        saved = yahoo.base.read(self.ledger)
        self.assertEqual(len(saved["entries"]), 1)
        self.assertFalse((self.args.out / "budget.json").exists())
        summary = yahoo.budget_report(self.args, self.plan, budget)
        self.assertEqual(summary["incremental_requests"], 1)
        self.assertAlmostEqual(summary["incremental_cost_usd"], 0.00026)
        self.assertEqual(yahoo.start_receipt(self.args, self.plan, budget), start)
        tampered = {**start, "cost_before_usd": -1}
        write_json(self.args.out / "supplement_start.json", tampered)
        with self.assertRaisesRegex(ValueError, "lineage changed"):
            yahoo.budget_report(self.args, self.plan, budget)

    def test_incomplete_original_or_unsettled_request_prevents_start(self):
        write_json(self.args.original_run / "comparison.json", {"status": "incomplete", "protocol": self.original})
        with self.assertRaisesRegex(ValueError, "Finish the original"):
            yahoo.shared_budget(self.args, self.plan, require_completed=True)
        write_json(self.args.original_run / "comparison.json", {"status": "completed", "protocol": self.original})
        budget = Budget(self.ledger, **yahoo.SHARED_LIMITS)
        budget.reserve({"model": "gpt-6.1-sol", "service_tier": "default", "max_output_tokens": 1, "input": []}, "unsettled-test")
        with self.assertRaisesRegex(ValueError, "Unsettled"):
            yahoo.shared_budget(self.args, self.plan, require_completed=True)

    def test_cannot_redirect_to_new_or_missing_ledger(self):
        other = {**self.plan, "shared_budget_path": str(self.args.out / "budget.json")}
        with self.assertRaisesRegex(ValueError, "Existing original shared budget"):
            yahoo.shared_budget(self.args, other, require_completed=True)
        self.ledger.unlink()
        with self.assertRaisesRegex(ValueError, "Existing original shared budget"):
            yahoo.shared_budget(self.args, self.plan, require_completed=True)
        self.assertFalse(self.ledger.exists())

    def test_second_output_ledger_is_rejected(self):
        write_json(self.args.out / "budget.json", {"not": "an allowed new budget"})
        with self.assertRaisesRegex(ValueError, "second budget ledger"):
            yahoo.shared_budget(self.args, self.plan, require_completed=True)


if __name__ == "__main__":
    unittest.main()
