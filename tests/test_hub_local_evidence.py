"""No live services or installed databases are used in these tests."""
from contextlib import closing
from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from winter_agents import evidence_consensus_archive as archive
from winter_agents import evidence_market as market
from winter_agents.market_hub import local_evidence as hub


RECEIVED = datetime.fromisoformat("2024-05-03T08:00:00.000003+08:00")
BEFORE = RECEIVED - timedelta(microseconds=1)
AFTER = RECEIVED + timedelta(days=3)


class LocalEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.folder = self.root / "data/evidence_market"
        self.path = self.folder / "public.sqlite3"

    def database(self):
        self.folder.mkdir(parents=True, exist_ok=True)
        self.db = self.enterContext(closing(sqlite3.connect(self.path)))
        self.db.executescript(market.SCHEMA)

    def batch(self, feed, scope, records, when=RECEIVED):
        stamp = when.isoformat()
        cursor = self.db.execute(
            "INSERT INTO batch(feed,scope,received,raw_hash,rows) VALUES(?,?,?,?,?)",
            (feed, scope, stamp, "a" * 64, len(records)),
        )
        for symbol, period, metric, detail in records:
            digest = market._digest([symbol, period, metric, detail])
            self.db.execute("INSERT INTO observations VALUES(?,?,?,?,?,?)",
                            (cursor.lastrowid, symbol, period, metric, json.dumps(detail), digest))
        self.db.commit()

    def query(self, key, at=RECEIVED, sym="US.nvda", limit=10):
        rows = hub.fetch(self.root, key, sym, at, limit)
        json.dumps(rows, allow_nan=False)
        for row in rows:
            self.assertFalse(row["execution_approved"] or row["point_in_time_verified"])
            self.assertTrue(row["basis"] and row["provider"])
            self.assertLessEqual(datetime.fromisoformat(row["received_at"]), at)
            self.assertEqual(len(row["day"]), 10)
        return rows

    def test_missing_is_read_only_and_stable(self):
        inventory = hub.inventory(self.root)
        self.assertEqual([x["key"] for x in inventory], list(hub.KEYS))
        for entry in inventory:
            self.assertEqual(set(entry), {"key", "label", "provider", "rows", "symbols",
                                          "start", "end", "as_of", "note"})
            self.assertEqual(entry["rows"], 0)
            self.assertEqual(self.query(entry["key"]), [])
        self.assertFalse(self.folder.exists())
        with self.assertRaises(ValueError):
            self.query("estimates", at=RECEIVED.replace(tzinfo=None))
        with self.assertRaises(ValueError):
            self.query("unknown")
        with self.assertRaises(ValueError):
            self.query("earnings", limit=-1)

    def test_exact_receipt_revision_scope_and_no_leak(self):
        self.database()
        day = "2024-04-30"
        self.batch("finra", day, [
            ("NVDA", day, "off_exchange", {"shares": 100, "short_shares": 38}),
            ("TSLA", day, "off_exchange", {"shares": 80}),
        ])
        self.batch("finra", day, [("NVDA", day, "off_exchange", {"shares": 123})], AFTER)
        self.assertEqual(self.query("off_exchange", BEFORE), [])
        self.assertEqual(self.query("off_exchange")[0]["shares"], 100)
        self.assertEqual(len(self.query("off_exchange", sym=None)), 2)
        self.assertEqual(len(self.query("off_exchange", sym="", limit=1)), 1)
        self.assertEqual(self.query("off_exchange", AFTER)[0]["shares"], 123)
        self.assertEqual(self.query("off_exchange", AFTER, sym="TSLA"), [])
        self.assertEqual(hub.inventory(self.root)[0]["rows"], 1)
        self.db.execute("UPDATE observations SET detail='{}' WHERE sym='NVDA'")
        self.db.commit()
        with self.assertRaises(ValueError):
            self.query("off_exchange")

    def test_wal_commits_are_visible_and_source_sidecars_untouched(self):
        self.database()
        self.assertEqual(self.db.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        self.batch("finra", "2024-04-30", [("NVDA", "2024-04-30", "off_exchange", {"shares": 7})])

        def snapshot():
            return {p.name: (p.stat().st_mtime_ns, sha256(p.read_bytes()).digest())
                    for p in self.folder.iterdir()}

        before = snapshot()
        self.assertIn("public.sqlite3-wal", before)
        self.assertEqual(self.query("off_exchange")[0]["shares"], 7)
        self.assertEqual(hub.inventory(self.root)[0]["rows"], 1)
        self.assertEqual(snapshot(), before)

    def test_forecast_month_is_not_availability_and_calendar_is_retrospective(self):
        self.database()
        self.batch("fc", "NVDA", [("NVDA", "2025-03", "forecast_quarter",
                                    {"eps_usd": 1.1, "basis": "Nasdaq EPS"})])
        self.batch("nasdaq", "2024-04-30", [
            ("NVDA", "2024-03", "calendar_estimate", {"scheduled_date": "2024-04-30"}),
        ])
        self.batch("eps", "NVDA", [
            ("NVDA", "2024-03", "reported_eps", {"reported_date": "2024-04-29", "actual_eps_usd": 1.2}),
        ])
        self.assertFalse(self.query("earnings", BEFORE))
        self.assertFalse(self.query("estimates", BEFORE))
        row = self.query("estimates")[0]
        self.assertEqual((row["day"], row["period"], row["source_basis"]),
                         ("2024-05-03", "2025-03", "Nasdaq EPS"))
        rows = self.query("earnings")
        self.assertEqual([r["day"] for r in rows], ["2024-04-30", "2024-04-29"])
        self.assertTrue(all(r["retrospective_only"] for r in rows))

    def test_venue_month_end_and_indicative_loan(self):
        self.database()
        self.batch("605", "202402", [("NVDA", "2024-02", "BZX_11_21", {"effective_usd": .05})])
        self.batch("ib", "2024-05-03", [
            ("NVDA", "2024-05-02T18:30:00+00:00", "indicative_loan", {"annual_bps": 25}),
        ])
        self.assertEqual(self.query("execution_spreads")[0]["day"], "2024-02-29")
        self.assertFalse(self.query("borrow")[0]["locate_confirmed"])
        self.assertFalse(self.query("borrow")[0]["historical_only"])
        self.assertTrue(self.query("borrow", AFTER)[0]["historical_only"])

    def test_archive_keeps_original_basis_and_collection_gate(self):
        self.folder.mkdir(parents=True)
        document = {"provider": "FactSet", "received_at": BEFORE.isoformat(),
                    "published_date": "2024-03-15", "source_hash": "b" * 64}
        packet = {"documents": {"f": document}, "received_at": RECEIVED.isoformat(),
                  "rows": [{"document": "f", "symbol": "NVDA", "period": "2024Q1",
                            "basis": "GAAP", "average": 0.88}]}
        raw = json.dumps(packet).encode()
        path = self.folder / archive.FILENAME
        path.write_bytes(raw)
        # Substitute the pinned 74-observation corpus with one synthetic row.
        with patch.object(archive, "ARCHIVE_SHA", sha256(raw).hexdigest()), patch.object(archive, "_validate"):
            self.assertFalse(self.query("consensus_archive", BEFORE))
            row = self.query("consensus_archive")[0]
            self.assertEqual((row["day"], row["source_basis"]), ("2024-03-15", "GAAP"))
            self.assertTrue(row["retrospective_only"])
            self.assertFalse(self.query("consensus_archive", sym="AAPL"))
            path.write_bytes(b"{}")
            with self.assertRaises(ValueError):
                self.query("consensus_archive")


if __name__ == "__main__":
    unittest.main()
