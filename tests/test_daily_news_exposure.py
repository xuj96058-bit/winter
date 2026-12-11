from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from winter_agents import daily_news_exposure as exposure
from winter_agents.daily_news_retrieval import save_symbols


class LocalAllocation(unittest.TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())) / "news.sqlite3"
        save_symbols(["NVDA", "0700.HK"], ["AAPL"], db_path=self.db)
        self.weights = {"NVDA": "10.125", "HKEX:700": "20.25"}

    def save(self, weights, expected=None):
        return exposure.save_weights(weights, db_path=self.db, expected_revision=expected)

    def impact(self, symbols, at=None):
        return exposure.aggregate_exposure(symbols, db_path=self.db,
            as_of=at or datetime.now(timezone.utc).isoformat())

    def test_discloses_only_aggregate_for_named_issuers(self):
        self.assertEqual(self.impact(["NVDA"]), {"status": "missing_weights"})
        view = self.save(self.weights, 0)
        self.assertEqual(view["cash_percent"], 69.625)
        self.assertEqual(self.impact(["NVDA", "NVDA", "AAPL", "0700.HK"]), {
            "status": "available", "affected_weight_pct": 30.375, "weights_as_of": view["saved_at"]})
        self.assertEqual(self.impact(["AAPL"])["affected_weight_pct"], 0)
        self.assertEqual(self.impact([]), {"status": "no_matching_events"})

    def test_roster_revisions_as_of_withdrawal_and_concurrent_edits(self):
        initial = self.save(self.weights)
        before = datetime.fromisoformat(initial["saved_at"]) - timedelta(microseconds=1)
        self.assertEqual(self.impact(["NVDA"], before), {"status": "missing_weights"})
        save_symbols(["NVDA", "0700.HK"], [], db_path=self.db)
        self.assertEqual(self.impact(["NVDA"])["affected_weight_pct"], 10.125)
        save_symbols(["NVDA"], [], db_path=self.db)
        save_symbols(["NVDA", "0700.HK"], [], db_path=self.db)
        self.assertEqual(self.impact(["NVDA"]), {"status": "holdings_changed"})
        self.assertEqual(self.impact(["NVDA"], initial["saved_at"])["affected_weight_pct"], 10.125)
        updated = self.save({"NVDA": 40, "0700.HK": 30}, initial["revision"])
        with self.assertRaises(ValueError):
            self.save(self.weights, initial["revision"])
        self.save(None, updated["revision"])
        self.assertEqual(self.impact(["NVDA"]), {"status": "missing_weights"})
        self.assertEqual(self.impact(["NVDA"], updated["saved_at"])["affected_weight_pct"], 40)

    def test_rejects_guesses_and_invalid_totals(self):
        for weights in ({"NVDA": 20}, {"NVDA": 20, "AAPL": 30}, {"NVDA": -1, "0700.HK": 20},
                        {"NVDA": 80, "0700.HK": 21}, {"NVDA": "NaN", "0700.HK": 7},
                        {"NVDA": 1.00001, "0700.HK": 2}, {"NVDA": 15, "0700.HK": 10, "HKEX:700": 12}):
            with self.subTest(weights=weights), self.assertRaises(ValueError):
                self.save(weights)
        self.assertEqual(exposure.settings_weights(db_path=self.db)["revision"], 0)
