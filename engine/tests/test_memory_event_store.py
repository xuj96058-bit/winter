"""Event imports and historical visibility; no network or API credentials."""
from contextlib import closing
import importlib.util
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("event_store_agent", ROOT / "memory_training/memory_agent.py")
agent = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(agent)

CREATED = "2026-10-25T10:00:00+00:00"
IMPORTED = "2026-10-26T10:00:00+00:00"
LATER = "2026-10-27T10:00:00+00:00"


def event(number=1):
    identity = {"schema_version": 1, "extractor_version": "1.0", "event_type": "worst_day",
                "metrics": {"return": -.02}, "number": number}
    return {"event_id": agent.digest(identity), "identity": identity,
            "created_at": CREATED, "available_at": CREATED,
            "note": "回測虧損觀察，原因尚未驗證。"}


class EventStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.folder = Path(self.temp.name)
        self.path = self.folder / "nested" / "memory.db"
        self.db = agent.connect(self.path)

    def tearDown(self):
        self.db.close()
        self.temp.cleanup()

    def import_at(self, events, now=IMPORTED):
        with patch.object(agent, "utc_now", return_value=now):
            return agent.import_events(self.db, events)

    def add_legacy_note(self, created="2026-10-24 00:00:00"):
        with self.db:
            return self.db.execute("INSERT INTO notes(raw,created) VALUES(?,?)",
                                   ("舊有研究紀錄", created)).lastrowid

    def add_card(self, note_id, created, approved_at, title):
        body = {key: "" for key in agent.FIELDS}
        body["hypothesis"] = title
        with self.db:
            return self.db.execute(
                "INSERT INTO cards(note_id,body,approved,created,approved_at) VALUES(?,?,1,?,?)",
                (note_id, agent.dump(body), created, approved_at)).lastrowid

    def test_import_preserves_event_and_links_one_raw_note(self):
        source = event()
        result = self.import_at([source])
        self.assertEqual((result["inserted"], result["skipped"]), (1, 0))
        self.assertTrue(result["events"][0]["inserted"])
        self.assertFalse(self.db.in_transaction)
        item = agent.snapshot(self.db, IMPORTED)[0]
        self.assertEqual(item["raw"], source["note"])
        self.assertEqual(item["event"]["record"], source)
        self.assertEqual(item["event"]["available_at"], IMPORTED)
        self.assertEqual(item["card"], {})
        self.assertEqual(self.db.execute("SELECT count(*) FROM cards").fetchone()[0], 0)

    def test_rerun_timestamp_change_skips_without_moving_availability(self):
        first = self.import_at([event()])
        rerun = {**event(), "created_at": LATER, "available_at": LATER}
        second = self.import_at([rerun], now=LATER)
        self.assertEqual((second["inserted"], second["skipped"]), (0, 1))
        self.assertEqual(first["events"][0]["note_id"], second["events"][0]["note_id"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM notes").fetchone()[0], 1)
        self.assertEqual(agent.snapshot(self.db, IMPORTED)[0]["event"]["available_at"], IMPORTED)

    def test_duplicates_within_batch_share_one_note(self):
        result = self.import_at([event(), event()])
        self.assertEqual((result["inserted"], result["skipped"]), (1, 1))
        self.assertEqual(result["events"][0]["note_id"], result["events"][1]["note_id"])

    def test_changed_note_under_same_id_rolls_back_whole_batch(self):
        self.import_at([event()])
        changed = {**event(), "note": "與原事件不一致的文字"}
        with self.assertRaisesRegex(ValueError, "different immutable"):
            self.import_at([event(2), changed])
        self.assertEqual(self.db.execute("SELECT count(*) FROM notes").fetchone()[0], 1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM event_imports").fetchone()[0], 1)
        self.assertFalse(self.db.in_transaction)

    def test_malformed_input_has_no_partial_import(self):
        malformed = [None, {}, {**event(), "event_id": "invalid"},
                     {**event(), "note": " "}, {**event(), "created_at": "2026-10-25"},
                     {**event(), "available_at": "2026-10-24T00:00:00Z"},
                     {**event(), "created_at": "not a date"}]
        infinite = event()
        infinite["identity"]["bad"] = float("nan")
        malformed.append(infinite)
        for bad in malformed:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.import_at([event(2), bad])
        self.assertEqual(self.db.execute("SELECT count(*) FROM notes").fetchone()[0], 0)

    def test_empty_batch_and_non_list(self):
        self.assertEqual(self.import_at([]), {"inserted": 0, "skipped": 0, "events": []})
        with self.assertRaises(ValueError):
            self.import_at(event())

    def test_failed_import_preserves_callers_pending_transaction(self):
        self.import_at([event()])
        self.db.execute("INSERT INTO state VALUES('pending','true')")
        with self.assertRaises(ValueError):
            self.import_at([event(2), {**event(), "note": "changed"}])
        self.assertTrue(self.db.in_transaction)
        self.assertIsNotNone(self.db.execute("SELECT * FROM state WHERE key='pending'").fetchone())
        self.assertEqual(self.db.execute("SELECT count(*) FROM notes").fetchone()[0], 1)
        self.db.rollback()
        self.assertIsNone(self.db.execute("SELECT * FROM state WHERE key='pending'").fetchone())

    def test_successful_import_does_not_commit_callers_transaction(self):
        self.db.execute("INSERT INTO state VALUES('pending','true')")
        self.import_at([event()])
        self.assertTrue(self.db.in_transaction)
        with closing(sqlite3.connect(self.path)) as reader:
            self.assertEqual(reader.execute("SELECT count(*) FROM notes").fetchone()[0], 0)
        self.db.rollback()
        self.assertEqual(self.db.execute("SELECT count(*) FROM event_imports").fetchone()[0], 0)

    def test_import_time_gates_raw_note_search(self):
        self.import_at([event()])
        before = agent.snapshot(self.db, "2026-10-26T09:59:59Z")
        self.assertEqual(agent.search(before, "回測虧損", .5), [])
        after = agent.snapshot(self.db, "2026-10-26T18:00:00+08:00")
        self.assertEqual(len(agent.search(after, "回測虧損", .5)), 1)

    def test_future_availability_is_hidden_even_in_current_snapshot(self):
        self.import_at([{**event(), "available_at": LATER}])
        with patch.object(agent, "utc_now", return_value=IMPORTED):
            self.assertEqual(agent.snapshot(self.db), [])
        self.assertEqual(len(agent.snapshot(self.db, LATER)), 1)

    def test_legacy_notes_are_utc_and_require_aware_cutoff(self):
        self.add_legacy_note("2026-10-25 12:00:00")
        self.assertEqual(agent.snapshot(self.db, "2026-10-25T11:59:59Z"), [])
        item = agent.snapshot(self.db, "2026-10-25T12:00:00Z")[0]
        self.assertNotIn("event", item)
        with self.assertRaisesRegex(ValueError, "timezone"):
            agent.snapshot(self.db, "2026-10-25T12:00:00")

    def test_cards_require_both_creation_and_approval_before_cutoff(self):
        note_id = self.add_legacy_note()
        old = self.add_card(note_id, CREATED, CREATED, "舊假設")
        self.add_card(note_id, CREATED, LATER, "後來才確認的假設")
        self.add_card(note_id, LATER, CREATED, "後來才建立的假設")
        self.assertEqual(agent.snapshot(self.db, IMPORTED)[0]["card_id"], old)
        self.assertEqual(agent.snapshot(self.db, LATER)[0]["card"]["hypothesis"], "後來才建立的假設")

    def test_future_evidence_is_excluded(self):
        note_id = self.add_legacy_note()
        card_id = self.add_card(note_id, CREATED, CREATED, "待驗證假設")
        with self.db:
            for verdict, when in (("support", CREATED), ("counter", LATER)):
                self.db.execute("INSERT INTO evidence(card_id,body,created) VALUES(?,?,?)",
                                (card_id, agent.dump({"verdict": verdict}), when))
        self.assertEqual(agent.snapshot(self.db, IMPORTED)[0]["evidence"], [{"verdict": "support"}])
        self.assertEqual(len(agent.snapshot(self.db, LATER)[0]["evidence"]), 2)

    def test_feedback_keeps_subsecond_creation_after_cutoff(self):
        note_id = self.add_legacy_note()
        card_id = self.add_card(note_id, CREATED, CREATED, "待驗證假設")
        path = self.folder / "evidence.json"
        path.write_text(agent.dump({"card_id": card_id, "verdict": "counter", "source": "experiment",
                                    "summary": "稍後取得的新證據"}), encoding="utf-8")
        arrival = "2026-10-26T10:00:00.900000+00:00"
        with patch.object(agent, "utc_now", return_value=arrival):
            agent.feedback(self.db, path)
        self.assertEqual(self.db.execute("SELECT created FROM evidence").fetchone()[0], arrival)
        self.assertEqual(agent.snapshot(self.db, "2026-10-26T10:00:00.100000Z")[0]["evidence"], [])
        self.assertEqual(len(agent.snapshot(self.db, arrival)[0]["evidence"]), 1)

    def test_new_notes_and_cards_keep_subsecond_creation(self):
        path = self.folder / "note.txt"
        path.write_text("原始研究紀錄", encoding="utf-8")
        creation = "2026-10-26T10:00:00.900000+00:00"
        with patch.object(agent, "utc_now", return_value=creation):
            note_id = agent.add_note(self.db, path)["note_id"]
        self.assertEqual(self.db.execute("SELECT created FROM notes").fetchone()[0], creation)
        self.assertEqual(agent.snapshot(self.db, "2026-10-26T10:00:00.100000Z"), [])
        card_time = "2026-10-26T10:00:01.900000+00:00"
        card = dict.fromkeys(agent.FIELDS, "")
        card["source_quote"] = "原始研究"
        with patch.object(agent, "utc_now", return_value=card_time), \
                patch.object(agent, "ask_json", return_value=(card, None)):
            card_id = agent.distill(self.db, note_id)["card_id"]
            agent.approve(self.db, card_id)
        self.assertEqual(self.db.execute("SELECT created FROM cards").fetchone()[0], card_time)
        self.assertEqual(agent.snapshot(self.db, "2026-10-26T10:00:01.100000Z")[0]["card"], {})
        self.assertEqual(agent.snapshot(self.db, card_time)[0]["card_id"], card_id)

    def test_legacy_approval_has_no_historical_proof_until_reapproved(self):
        note_id = self.add_legacy_note()
        card_id = self.add_card(note_id, CREATED, None, "舊假設")
        with patch.object(agent, "utc_now", return_value=IMPORTED):
            self.assertEqual(agent.snapshot(self.db)[0]["card_id"], card_id)
            self.assertEqual(agent.snapshot(self.db, IMPORTED)[0]["card"], {})
            agent.approve(self.db, card_id)
        self.assertEqual(agent.snapshot(self.db, CREATED)[0]["card"], {})
        self.assertEqual(agent.snapshot(self.db, IMPORTED)[0]["card_id"], card_id)
        with patch.object(agent, "utc_now", return_value=LATER):
            agent.approve(self.db, card_id)
        self.assertEqual(agent.snapshot(self.db, IMPORTED)[0]["card_id"], card_id)

    def test_old_database_migration_preserves_rows_and_is_repeatable(self):
        old_path = self.folder / "old.db"
        with closing(sqlite3.connect(old_path)) as old:
            old.executescript("""
            CREATE TABLE notes (id INTEGER PRIMARY KEY, raw TEXT NOT NULL, created TEXT DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE cards (id INTEGER PRIMARY KEY, note_id INTEGER REFERENCES notes(id), body TEXT NOT NULL,
                                approved INTEGER DEFAULT 0, api_run_id INTEGER, created TEXT DEFAULT CURRENT_TIMESTAMP);
            INSERT INTO notes(raw) VALUES('existing');
            INSERT INTO cards(note_id,body,approved) VALUES(1,'{}',1);
            """)
        for _ in range(2):
            migrated = agent.connect(old_path)
            try:
                self.assertEqual(migrated.execute("SELECT raw FROM notes").fetchone()[0], "existing")
                self.assertIsNone(migrated.execute("SELECT approved_at FROM cards").fetchone()[0])
                self.assertEqual(migrated.execute("SELECT count(*) FROM event_imports").fetchone()[0], 0)
            finally:
                migrated.close()

    def test_search_cli_accepts_cutoff_without_future_raw_text(self):
        self.import_at([event()])
        output = io.StringIO()
        with patch("sys.argv", ["memory_agent.py", "--db", str(self.path), "search", "回測虧損",
                                "--as-of", "2026-10-25T23:59:59Z"]), patch("sys.stdout", output):
            agent.main()
        self.assertEqual(json.loads(output.getvalue()), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
