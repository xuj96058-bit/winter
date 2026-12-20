"""Manual, research-only guidance reconciliation against synthetic, isolated evidence."""
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from winter_agents.market_hub import client, guidance_review as review, supplement


QUOTE = "Our expected quarterly revenue is $90 million to $100 million."
ADJUSTED = "We expect adjusted EPS of $1.25."
DAY = "2024-07-28"


class GuidanceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.hub = self.root / "data/market_hub"
        self.enterContext(patch.object(client, "data_dir", return_value=self.hub))
        self.query = self.enterContext(patch.object(client, "query"))
        self.enterContext(patch.object(supplement, "_request", side_effect=AssertionError("unexpected request")))
        self.received = (datetime.now(UTC) - timedelta(days=2)).isoformat(timespec="microseconds")
        self.actual = dict(symbol="NVDA", metric="revenue", day=DAY, amount=95e6, unit="USD",
                           quarters=1, status="month_rounding", form="10-Q", accession="test-filing",
                           available_on="2024-08-30", statement_day="2024-07-31")
        self.query.return_value = dict(id="source", rows=[self.actual], truncated=False)

    def source(self, symbol="NVDA", key="transcript", data=None):
        if data is None:
            data = dict(sections=[dict(paragraphs=[dict(text=QUOTE), dict(text=ADJUSTED)])],
                        summary="We expect EPS of $8 for next year.")
        obj = dict(key=key, symbol=symbol, data=data, provider="test", received_at=self.received)
        body = supplement._json(obj)
        ident = supplement._digest(body)
        with supplement._db(self.root, write=True) as db, db:
            db.execute("INSERT OR IGNORE INTO snapshots VALUES(?,?,?,?,?,?)",
                       (ident, key, symbol, "test", self.received, body))
        return ident

    def add(self, **options):
        values = dict(symbol="US.NVDA", quote=QUOTE, evidence_id=self.source(), target_day=DAY,
                      metric="revenue", low=90e6, high=100e6, unit="USD")
        return review.record(self.root, **{**values, **options})

    def rows(self, cutoff=None, symbol="NVDA"):
        result = review.fetch(self.root, "guidance_review", symbol, cutoff or datetime.now(UTC), 50)
        json.dumps(result, allow_nan=False)
        return result

    def test_empty_is_read_only(self):
        self.assertEqual(review.inventory(self.root)[0]["rows"], 0)
        self.assertFalse(self.rows())
        self.assertFalse(self.hub.exists())
        self.query.assert_not_called()

    def test_invalid_sources_and_inputs_leave_no_annotations(self):
        for args in [
            dict(quote="We expect EPS of $8 for next year."), dict(quote=QUOTE.lower()), dict(quote=ADJUSTED),
            dict(evidence_id=self.source(symbol="MSFT")), dict(evidence_id=self.source(key="fund_letters")),
            dict(evidence_id="0" * 64), dict(symbol="0700.HK"), dict(low=101e6), dict(high=float("nan")),
            dict(metric="unknown"), dict(unit="USD/shares"), dict(target_day="2024-02-30"),
        ]:
            with self.subTest(**args), self.assertRaises(ValueError):
                self.add(**args)
        self.assertFalse(self.rows())
        self.query.assert_not_called()

    def test_append_only_idempotence_and_annotation_cutoff(self):
        before = datetime.now(UTC) - timedelta(seconds=1)
        ident = self.add()
        self.assertEqual(self.add(), ident)
        self.assertEqual(review.inventory(self.root)[0]["rows"], 1)
        self.assertFalse(self.rows(cutoff=before))
        self.assertFalse(self.rows(symbol="TSLA"))
        self.query.assert_not_called()
        with review._db(self.root, write=True) as db:
            for sql in ("UPDATE guidance SET day='2025-01-01'", "DELETE FROM guidance"):
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute(sql)
        row, = self.rows()
        self.assertEqual(row["id"], ident)
        self.assertEqual(row["received_at"], self.received)
        self.assertGreater(datetime.fromisoformat(row["recorded_at"]), before)
        self.assertTrue(row["retrospective_only"])
        self.assertFalse(row["execution_approved"] or row["point_in_time_verified"])
        self.assertEqual(row["accession"], "test-filing")
        args, kwargs = self.query.call_args
        self.assertEqual(args, ("fundamentals",))
        self.assertEqual((kwargs["start"], kwargs["end"], kwargs["quarters"]), (DAY, DAY, 1))
        self.assertEqual(kwargs["cutoff"], kwargs["known_at"][:10])

    def test_inclusive_range_and_comparison(self):
        self.add(evidence_id=self.source(data={"transcript": [{"text": QUOTE}]}))
        for n, expected in [(89e6, "低於指引"), (90e6, "符合指引"), (100e6, "符合指引"), (101e6, "高於指引")]:
            self.actual["amount"] = n
            row, = self.rows()
            self.assertEqual((row["status"], row["actual"]), (expected, n))

    def test_quarter_unit_and_filing_mismatches_never_score(self):
        self.add()
        for mismatch in [dict(quarters=2), dict(unit="CNY"), dict(day="2024-07-31"), dict(symbol="AMD"),
                         dict(metric="net_income"), dict(status="different_value"), dict(amount=None),
                         dict(available_on="2099-01-01"), dict(form="20-F")]:
            self.query.return_value["rows"] = [{**self.actual, **mismatch}]
            self.assertIsNone(self.rows()[0]["actual"])
        self.query.return_value["rows"] = [self.actual, {**self.actual, "cik": "other"}]
        self.assertIsNone(self.rows()[0]["actual"])
        self.query.return_value = dict(rows=[self.actual], truncated=True)
        self.assertIsNone(self.rows()[0]["actual"])
        self.query.side_effect = ValueError("no snapshot at cutoff")
        self.assertIn("待核對", self.rows()[0]["status"])

    def test_pending_and_bounded_grouping(self):
        self.add(target_day="2099-06-30")
        self.assertEqual(self.rows()[0]["status"], "待公布")
        self.query.assert_not_called()
        self.add()
        self.add(target_day="2024-04-28")
        self.rows()
        self.query.assert_called_once()
        self.query.reset_mock()
        for symbol in ("MSFT", "META", "AAPL", "TSLA", "AMD"):
            self.add(symbol=symbol, evidence_id=self.source(symbol=symbol))
        self.rows(symbol=None)
        self.assertEqual(self.query.call_count, review.MAX_QUERIES)


if __name__ == "__main__":
    unittest.main()
