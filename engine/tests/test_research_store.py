"""Temporal integrity and provenance tests; all files and databases are local fixtures."""
import hashlib
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from early_winter.research_store import ResearchStore, ResearchStoreError


NOW = "2026-11-05T06:00:00+00:00"
EARLY = "2024-01-17T12:00:00+00:00"
AS_OF = "2024-01-18T12:00:00+00:00"
LATE = "2024-03-01T12:00:00+00:00"


def source(identifier="s1", **changes):
    result = {"id": identifier, "title": "Original earnings release", "url": "https://example.org/earnings",
              "published_at": EARLY, "sector": "ai_infrastructure", "entities": ["TEST"],
              "drivers": ["capacity"], "text": "Revenue was 100 units.", "attachments": []}
    result.update(changes)
    return result


def case(**changes):
    result = {"id": "c1", "title": "Capacity hypothesis", "sector": "ai_infrastructure",
              "mode": "historical_replay", "as_of": AS_OF, "source_ids": ["s1"],
              "hypothesis": "Capacity converts to recognized revenue.",
              "counterargument": "Customer acceptance may be delayed.",
              "invalidation": "Revenue below 100 units.", "deadline": "2024-02-29",
              "metrics": [{"target": "TEST", "metric": "revenue", "operator": "gte", "value": 100,
                           "unit": "USD million", "period": "2024Q1"}], "model": {}, "method_ids": ["K734"]}
    result.update(changes)
    return result


class ResearchStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.clock = patch("early_winter.research_store.utc_now", return_value=NOW)
        self.clock.start()
        self.addCleanup(self.clock.stop)
        self.store = ResearchStore(self.directory / "research.db")
        self.addCleanup(self.store.close)
        self.store.add_source(source())

    def test_source_content_is_immutable_and_reimport_is_idempotent(self):
        first = self.store.get_source("s1")
        second = self.store.add_source(source(captured_at="2026-11-04T00:00:00Z"))
        self.assertEqual(first, second)
        with self.assertRaises(ResearchStoreError):
            self.store.add_source(source(text="Revised value is 500."))
        self.assertEqual(self.store.get_source("s1")["text"], "Revenue was 100 units.")

    def test_source_digest_and_system_ingestion_are_recorded(self):
        saved = self.store.get_source("s1")
        self.assertEqual(saved["sha256"], hashlib.sha256(saved["text"].encode()).hexdigest())
        self.assertEqual(saved["ingested_at"], NOW)
        with self.assertRaises(ResearchStoreError):
            self.store.add_source(source("broken", sha256="0" * 64))

    def test_future_availability_excluded_even_if_publication_is_old(self):
        self.store.add_source(source("later", available_at=LATE, text="A late correction."))
        self.assertEqual([s["id"] for s in self.store.list_sources(as_of=AS_OF)], ["s1"])
        with self.assertRaises(ResearchStoreError):
            self.store.save_case(case(source_ids=["s1", "later"]))

    def test_missing_or_unzoned_timestamps_fail(self):
        for timestamp in (None, "2024-01-17", "2024-01-17T12:00:00"):
            with self.subTest(timestamp=timestamp), self.assertRaises(ResearchStoreError):
                self.store.add_source(source("bad", published_at=timestamp))
        with self.assertRaises(ResearchStoreError):
            self.store.add_source(source("bad", available_at="2024-01-16T12:00:00Z"))

    def test_timezone_equivalence_is_inclusive_at_cutoff(self):
        self.store.add_source(source("equal", published_at="2024-01-18T20:00:00+08:00", text="Contemporaneous."))
        saved = self.store.save_case(case(source_ids=["equal"]))
        self.assertEqual(saved["source_snapshots"][0]["published_at"], "2024-01-18T12:00:00.000000+00:00")

    def test_syndication_and_identical_text_do_not_inflate_independent_evidence(self):
        self.store.add_source(source("syndicated", url="https://example.net/repost", origin_id="https://example.org/earnings", text="A rewritten version."))
        self.store.add_source(source("copied", url="https://another.example.org/news"))
        self.store.add_source(source("independent", url="https://independent.example.org/release", text="Independent supplier delivery figures."))
        result = self.store.save_case(case(source_ids=["s1", "syndicated", "copied", "independent", "s1"]))
        self.assertEqual(len(result["source_ids"]), 4)
        self.assertEqual(result["independent_source_count"], 2)

    def test_case_updates_append_versions_and_do_not_replace_original(self):
        original = self.store.save_case(case())
        self.assertEqual(self.store.save_case(case())["version"], 1)
        revised = self.store.save_case(case(hypothesis="Capacity may only partly convert.", expected_version=1))
        self.assertEqual(revised["version"], 2)
        self.assertEqual(revised["previous_version"], 1)
        self.assertEqual(self.store.get_case("c1", 1), original)
        self.assertEqual(self.store.list_cases()[0]["version"], 2)
        with self.assertRaises(ResearchStoreError):
            self.store.save_case(case(hypothesis="Stale overwrite.", expected_version=1))

    def test_case_modes_and_chronology_cannot_be_rewritten(self):
        self.store.save_case(case())
        with self.assertRaises(ResearchStoreError):
            self.store.save_case(case(mode="prospective", as_of=NOW, deadline="2026-12-01"))
        with self.assertRaises(ResearchStoreError):
            self.store.save_case(case(as_of=EARLY))

    def test_prospective_registration_cannot_be_backdated(self):
        with self.assertRaises(ResearchStoreError):
            self.store.save_case(case(mode="prospective"))
        current = self.store.save_case(case(mode="prospective", as_of="2026-11-05T05:00:00Z",
                                            deadline="2026-12-01", created_at=EARLY, registered_at=EARLY))
        self.assertEqual(current["registered_at"], "2026-11-05T06:00:00.000000+00:00")
        self.assertEqual(current["created_at"], current["registered_at"])
        with self.assertRaises(ResearchStoreError):
            self.store.save_case(case(id="c2", mode="prospective", as_of="2026-11-04T05:59:59Z", deadline="2026-12-01"))
        with self.assertRaises(ResearchStoreError):
            self.store.save_case(case(id="future", as_of="2026-11-05T06:00:01Z", deadline="2026-12-01"))

    def test_deadline_and_numeric_metric_contract(self):
        with self.assertRaises(ResearchStoreError):
            self.store.save_case(case(deadline="2024-01-01"))
        for value in (float("inf"), True, "100"):
            target = case()
            target["metrics"][0]["value"] = value
            with self.subTest(value=value), self.assertRaises(ResearchStoreError):
                self.store.save_case(target)
        target = case()
        target["metrics"][0].update(operator="between", low=200, high=100)
        with self.assertRaises(ResearchStoreError):
            self.store.save_case(target)

    def test_review_before_deadline_is_provisional_even_if_final_requested(self):
        self.store.save_case(case())
        review = self.store.add_review("c1", 1, {"observed_at": "2024-02-20T00:00:00Z", "source_ids": ["s1"], "status": "final", "lesson": "Still waiting."})
        self.assertEqual(review["status"], "provisional")
        self.assertEqual(review["mode"], "historical_replay")
        self.assertEqual(self.store.get_case("c1")["version"], 1)

    def test_completed_review_preserves_case_snapshot_and_is_idempotent(self):
        original = self.store.save_case(case())
        self.store.add_source(source("outcome", published_at=LATE, text="Revenue reached 105 units."))
        data = {"observed_at": LATE, "source_ids": ["outcome"], "outcomes": [{"metric": "revenue", "value": 105}], "lesson": "Direction supported; causal claim still requires evidence."}
        review = self.store.add_review("c1", 1, data)
        self.assertEqual(review["status"], "final")
        self.assertEqual(self.store.add_review("c1", 1, data), review)
        self.assertEqual(len(self.store.list_reviews("c1")), 1)
        self.assertEqual(self.store.get_case("c1", 1), original)
        self.assertEqual(original["source_ids"], ["s1"])
        self.assertEqual(review["source_snapshots"][0]["id"], "outcome")

    def test_review_rejects_future_sources_and_pre_registration_results(self):
        self.store.save_case(case())
        self.store.add_source(source("outcome", published_at=LATE, text="Later outcome."))
        with self.assertRaises(ResearchStoreError):
            self.store.add_review("c1", 1, {"observed_at": "2024-02-29T12:00:00Z", "source_ids": ["outcome"]})
        current = self.store.save_case(case(id="current", mode="prospective", as_of="2026-11-05T05:00:00Z", deadline="2026-12-01"))
        with self.assertRaises(ResearchStoreError):
            self.store.add_review(current["id"], 1, {"observed_at": "2026-11-05T05:30:00Z", "source_ids": ["s1"]})

    def test_raw_database_update_and_delete_are_blocked_for_all_records(self):
        self.store.save_case(case())
        self.store.add_review("c1", 1, {"observed_at": LATE, "source_ids": ["s1"]})
        for table in ("research_sources", "research_cases", "research_reviews"):
            for sql in (f"DELETE FROM {table}", f"UPDATE {table} SET body_json='{{}}'"):
                with self.subTest(sql=sql), self.assertRaises(sqlite3.IntegrityError):
                    self.store.connection.execute(sql)
                self.store.connection.rollback()

    def test_attachments_are_checked_on_import_retrieval_and_case_read(self):
        picture = self.directory / "original.png"
        picture.write_bytes(b"immutable image fixture")
        attachment = {"path": str(picture), "sha256": hashlib.sha256(picture.read_bytes()).hexdigest(),
                      "caption": "Original figure", "review_status": "visually_reviewed", "source_url": "https://example.org/figure"}
        self.store.add_source(source("visual", text="A chart source.", attachments=[attachment]))
        self.store.save_case(case(source_ids=["visual"]))
        picture.write_bytes(b"replaced image")
        with self.assertRaises(ResearchStoreError):
            self.store.get_source("visual")
        with self.assertRaises(ResearchStoreError):
            self.store.get_case("c1")
        with self.assertRaises(ResearchStoreError):
            self.store.add_source(source("new-visual", attachments=[attachment]))

    def test_unknown_sources_and_unsafe_urls_are_rejected(self):
        with self.assertRaises(ResearchStoreError):
            self.store.save_case(case(source_ids=["unknown"]))
        with self.assertRaises(ResearchStoreError):
            self.store.add_source(source("secret", url="https://name:secret@example.org/"))
        self.assertIsNone(self.store.get_source("missing"))
        self.assertIsNone(self.store.get_case("missing"))


if __name__ == "__main__":
    unittest.main()
