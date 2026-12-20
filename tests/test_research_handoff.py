"""CPU-only invariants for the supplementary public-snapshot evidence run."""
import runtime
runtime.configure(preserve_test_env=True)

from contextlib import closing
from datetime import timedelta
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from scripts import verify_research_handoff as audit


class HandoffEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()

    def test_immutable_reader_cannot_write_or_create_a_store(self):
        path = self.root / "歷史資料 #1.sqlite3"
        with self.assertRaises(sqlite3.OperationalError):
            with audit.readonly(path):
                self.fail("unavailable snapshot should not be created")
        self.assertFalse(path.exists())
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE evidence(id INTEGER)")
        before = path.read_bytes()
        with audit.readonly(path) as db:
            self.assertEqual(db.execute("PRAGMA query_only").fetchone()[0], 1)
            with self.assertRaises(sqlite3.OperationalError):
                db.execute("INSERT INTO evidence VALUES(1)")
        self.assertEqual(before, path.read_bytes())
        self.assertEqual(list(self.root.iterdir()), [path])

    def test_unsupported_or_changed_public_version_rejected(self):
        path = self.root / "engine/modules/news/data/news.sqlite3"
        path.parent.mkdir(parents=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE winter_vibe_public_news_versions "
                       "(source_id, observed_at, version_sha256, url, public_json)")
            db.execute("INSERT INTO winter_vibe_public_news_versions VALUES(?,?,?,?,?)",
                       (*audit.PUBLIC[0], "https://www.federalreserve.gov/", "{}"))
        with self.assertRaisesRegex(ValueError, "changed public version"):
            audit.read_public(self.root)

    def test_trace_requires_paired_proposal_only_dispatch(self):
        req = dict(type="request", msg_id="A", method="execution.persist_proposals",
                   recipient="Execution", payload=dict(execution_mode="proposals"))
        reply = dict(type="response", sender="Execution", correlation_id="A", status="ok",
                     payload=dict(selected_tool=dict(tool="save_proposal_only")))
        self.assertEqual(audit.trace_summary([req, reply])[0]["tool"], "save_proposal_only")
        bad_tool = dict(reply, payload=dict(selected_tool=dict(tool="match_historical_prices")))
        for messages in ([req], [req, reply, reply], [req, bad_tool],
                         [req, dict(reply, sender="Risk")],
                         [dict(req, payload=dict(execution_mode="historical")), reply]):
            with self.subTest(messages=messages), self.assertRaises(ValueError):
                audit.trace_summary(messages)

    def test_absent_proposal_is_not_filled_or_attributed_to_risk(self):
        row = dict(event=dict(available_at=audit.CUTOFF.isoformat(),
                              source_sha256=audit.PUBLIC[0][2]),
                   strategy={"action": "hold"}, risk={"status": "no_action"}, intent=None)
        result = audit.record_summary(row)
        self.assertIsNone(result["proposal"])
        self.assertEqual(result["manager"], {})
        row["event"]["available_at"] = (audit.CUTOFF + timedelta(seconds=1)).isoformat()
        with self.assertRaisesRegex(ValueError, "outside cutoff"):
            audit.record_summary(row)

    def test_mismatched_stop_or_evidence_is_rejected(self):
        manager = dict(status="decided", evidence_ids=["source"], inputs={"side": "buy"}, stop_loss=5)
        proposal = dict(status="proposed", evidence_id="source", quantity=1, side="buy",
                        stop_loss=5, take_profit=9, as_of=audit.CUTOFF.isoformat())
        row = dict(event=dict(available_at=audit.CUTOFF.isoformat(), evidence_id="source",
                              source_sha256=audit.PUBLIC[-1][2]),
                   strategy={"action": "buy", "take_profit": 9},
                   risk={"status": "approved", "manager": manager, "quantity": 1}, intent=proposal,
                   market_session={"valid_before_expiry": False})
        self.assertFalse(audit.record_summary(row)["market_session"]["valid_before_expiry"])
        for change in (dict(evidence_id="other"), dict(stop_loss=3), dict(take_profit=10),
                       dict(side="sell"), dict(quantity=2), dict(status="filled")):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "linkage"):
                audit.record_summary(dict(row, intent=dict(proposal, **change)))

    def test_existing_service_lock_cannot_be_bypassed_or_rewritten(self):
        # The rules-only handoff has no inference queue. The service still
        # serializes access to an existing byte lock during local operations.
        with self.assertRaises(ValueError):
            audit.pinned_file(self.root, "winter-service.lock")
        lock = self.root / "winter-service.lock"
        self.assertFalse(lock.exists())
        lock.write_bytes(b"1")
        before = lock.stat().st_mtime_ns
        with runtime.try_file_lock(lock) as acquired:
            self.assertTrue(acquired)
            with runtime.try_file_lock(lock) as contended:
                self.assertFalse(contended)
        with runtime.try_file_lock(lock) as reacquired:
            self.assertTrue(reacquired)
        self.assertEqual(lock.stat().st_mtime_ns, before)
        self.assertEqual(lock.read_bytes(), b"1")


if __name__ == "__main__":
    unittest.main()
