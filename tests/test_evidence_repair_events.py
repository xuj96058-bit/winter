"""Offline event sidecar tests. Use the actual distributed packet when present."""
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import unittest

from winter_agents import evidence_repair_events as events
from winter_agents.evidence_data_ndx import snapshot, load_reference


class EventGuardTests(unittest.TestCase):
    def test_passage_distinct_from_bytes(self):
        doc = dict(fingerprint_scope="passage", normalized_length=5,
                   sha256=hashlib.sha256(b"ab123").hexdigest())
        self.assertTrue(events.verify_source(doc, "A b. 1-2-3"))
        self.assertFalse(events.verify_source(doc, "A b 132"))
        with self.assertRaises(ValueError):
            events.verify_source(doc, b"ab123")
        doc["fingerprint_scope"] = "file"
        self.assertTrue(events.verify_source(doc, b"ab123"))
        self.assertFalse(events.verify_source(doc, b"ab123\n"))
        with self.assertRaises(ValueError):
            events.verify_source(doc, "ab123")

    def test_missing_and_malformed_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(events.load_events(tmp))
            with self.assertRaises(ValueError):
                events.overlay(tmp, "2025-07-18")
            folder = Path(tmp) / "data/evidence_repair/events"
            folder.mkdir(parents=True)
            (folder / events.FILENAME).write_bytes(b"{}")
            with self.assertRaises(ValueError):
                events.load_events(tmp)

    def test_timezone_and_future_release_guard(self):
        with self.assertRaises(ValueError):
            events._stamp("2026-06-11T20:00:00")
        late = dict(kind="nasdaq_release", published_et="2026-06-22T20:00", effective_date="2026-06-22")
        with self.assertRaises(ValueError):
            events._index_changes({"test":late})


def _attachments():
    folder = Path(__file__).resolve().parent.parent
    for root in (folder, folder.parent):
        if (root / "data/evidence_repair/events" / events.FILENAME).is_file():
            return (root / "data/evidence_data/ndx-reference.json", root / "data/evidence_repair/actions.json",
                    root / "data/evidence_repair/events" / events.FILENAME)
    candidate = folder.parent / "repair"
    if (candidate / "events" / events.FILENAME).is_file():
        return (folder.parent / "data-example/ndx-reference.json", candidate / "final/actions.json",
                candidate / "events" / events.FILENAME)
    return None


@unittest.skipUnless(_attachments(), "optional offline review packet not installed")
class EventReviewCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.refs = self.root / "data/evidence_data/ndx-reference.json"
        self.alerts = self.root / "data/evidence_repair/actions.json"
        self.review = self.root / "data/evidence_repair/events" / events.FILENAME
        for src, dst in zip(_attachments(), (self.refs, self.alerts, self.review)):
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
        self.packet = events.load_events(self.root)
        self.at = self.packet["reviewed_at"]

    def test_distinct_time_semantics_and_publication(self):
        records = self.packet["rows"]
        self.assertEqual(len({r["candidate_id"] for r in records}), 53)
        self.assertEqual(self.packet["summary"]["by_status"], {"match":46, "conflict":3, "unresolved":4})
        self.assertEqual(sum(bool(r["published_at_utc"]) for r in records), 41)
        lookup = {(r["symbol"], r["action"]):r for r in records}
        self.assertEqual(lookup["ANSS","index_remove"]["published_at_utc"], "2025-07-19T00:00+00:00")
        self.assertEqual(lookup["AXON","index_add"]["published_at_utc"], "2024-12-14T01:00+00:00")
        self.assertIsNone(lookup["SOLS","index_add"]["published_at_utc"])
        self.assertIsNone(lookup["TRI","split"]["published_at_utc"])
        for key in (("EA","index_remove"),("HONA","index_add"),("VSNT","index_add"),("VSNT","index_remove")):
            self.assertIsNone(lookup[key]["source_date"])
            self.assertIsNone(lookup[key]["primary"])
            self.assertTrue(lookup[key]["supporting"])
        self.assertEqual(lookup["EA","last_trade"]["source_date"], "2026-08-04")
        self.assertEqual(self.packet["documents"]["exchange_HONA"]["when_issued_start"], "2026-06-15")
        self.assertEqual(self.packet["documents"]["exchange_VSNT"]["when_issued_start"], "2025-12-15")

    def test_all_fifteen_and_no_mutation(self):
        before = {p:p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        original = load_reference(self.root)
        expected = {s for s in original["sessions"] if "2025-07-18" <= s < "2025-07-28"
                    or "2025-10-20" <= s < "2025-10-30" or s == "2025-11-07"}
        self.assertEqual(len(expected), 15)
        self.assertEqual({x["session"] for x in self.packet["differences"]}, expected)
        for session in expected:
            output = events.overlay(self.root, session, known_at=self.at)
            self.assertFalse(output["execution_approved"] or output["point_in_time_verified"])
            self.assertEqual(output["total"], snapshot(original,session)["total"] + 1)
            additions = [r for r in output["members"] if r["corrected"]]
            self.assertEqual(len(additions), 1)
            row = additions[0]
            self.assertFalse(row["execution_approved"])
            if session < "2025-07-28":
                self.assertEqual((row["code"], row["market_state"]), ("US.ANSS","post_last_trade"))
            elif session < "2025-10-30":
                self.assertEqual((row["when_issued"], row["market_state"]), ("SOLSV","when_issued_only"))
                self.assertTrue(row["identity_hold"])
            else:
                self.assertEqual(row["code"], "US.SOLS")
        after = {p:p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        self.assertEqual(before, after)

    def test_boundary_dates_and_receipt_guard(self):
        for s, symbol, included in (("2025-07-17","US.ANSS",True), ("2025-07-28","US.ANSS",False),
                                    ("2025-10-17","US.SOLS",False), ("2025-10-30","US.SOLS",True),
                                    ("2025-11-10","US.SOLS",False)):
            output = events.overlay(self.root, s, known_at=self.at)
            self.assertEqual(output["total"], output["reference_total"])
            self.assertEqual(symbol in {r["code"] for r in output["members"]}, included)
        for cutoff in (datetime.fromisoformat(self.at) - timedelta(microseconds=1),
                       "2025-07-19T00:00:01Z", "2026-12-30T00:00:00"):
            with self.assertRaises(ValueError):
                events.overlay(self.root, "2025-07-18", known_at=cutoff)
        with self.assertRaises(ValueError):
            events.overlay(self.root, "2025-07-19", known_at=self.at)

    def test_mismatched_reference_actions_and_sidecar(self):
        for path in (self.refs, self.alerts, self.review):
            content = path.read_bytes()
            path.write_bytes(json.dumps({"tampered":True}).encode())
            with self.assertRaises(ValueError):
                events.overlay(self.root,"2025-10-20",known_at=self.at)
            path.write_bytes(content)
