"""Analyst research must survive registration, replay, and same-book append.

All databases and attachment bytes are synthetic temporary fixtures. No user's
book, network, or model provider is accessed by these integration tests.
"""
from contextlib import closing
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "tests")]

from memory_training.knowledge_store import KnowledgeStore
from early_winter import research_book as book
from early_winter.research_analyst_book import import_analyst_methods, TEACHER_SOURCES
from early_winter.research_methods import method_catalog
from early_winter.research_store import ResearchStore
from early_winter.research_workflow import analyze_case, register_case, review_case, sync_to_book, _digest
from test_research_methods import case as financial_case, source, fact


class AnalystResearchIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.root = Path(self.temp.name)
        self.path = self.root / "knowledge.db"
        policy = self.root / "policy.json"
        policy.write_text(json.dumps({"canonical_source_id": book.CANONICAL_SOURCE_ID}), encoding="utf-8")
        self.policy_patch = patch.object(book, "POLICY", policy)
        self.policy_patch.start()
        self.knowledge = KnowledgeStore(self.path)
        with patch("memory_training.knowledge_store.uuid.uuid4", return_value=book.CANONICAL_SOURCE_ID):
            self.knowledge.import_source("original.txt", "Original research and image provenance must remain intact.".encode(), title="Original book")
        teacher_id = sorted(TEACHER_SOURCES)[0]
        with patch("memory_training.knowledge_store.uuid.uuid4", return_value=teacher_id):
            self.knowledge.import_source("teacher.txt", "Synthetic teacher-method fixture; not original analyst quotations.".encode(), title="Teacher fixture")
        with closing(sqlite3.connect(self.path)) as db, db:
            for method in method_catalog():
                mid = method["parent_memory_id"]
                db.execute("INSERT INTO notes(id,raw,created) VALUES(?,?,?)", (mid, method["title"], "2025-01-01T00:00:00Z"))
                db.execute("INSERT INTO knowledge_memories(note_id,kind) VALUES(?,?)", (mid, "manual"))
                db.execute("INSERT INTO knowledge_memory_sources(note_id,source_id) VALUES(?,?)", (mid, teacher_id))
        self.knowledge = KnowledgeStore(self.path)
        original = self.knowledge.source_detail(book.CANONICAL_SOURCE_ID)["memories"][0]
        self.original_id = original["id"]
        ticket = self.knowledge.begin_memory_learning(self.original_id)
        self.knowledge.complete_memory_learning(ticket, {"summary": "Original research", "conditions": "Original conditions",
            "limitations": "Original limitations", "research_use": "Keep original findings", "source_quote": original["text"]})
        ticket = self.knowledge.begin_source_summary(book.CANONICAL_SOURCE_ID)
        self.original_summary = {"summary": "Prior synthesis remains relevant.", "limitations": "Prior uncertainty remains.",
                                 "themes": [{"title": "Prior theme", "text": "Prior finding", "memory_ids": [self.original_id]}]}
        self.knowledge.complete_source_summary(ticket, self.original_summary)
        self.original_rows = self._original_rows()
        self.research = ResearchStore(self.root / "research.sqlite3")
        self.image = self.root / "source-image.png"
        self.image.write_bytes(b"synthetic-attachment-fixture")
        self.source = self.research.add_source(source(attachments=[{"path": str(self.image),
            "sha256": hashlib.sha256(self.image.read_bytes()).hexdigest(), "source_url": "https://example.test/figure",
            "review_status": "not_visually_reviewed"}]))
        early = self.research.add_source(source("early", text="Guidance revenue 100.",
            published_at="2025-04-01T00:00:00+00:00", available_at="2025-04-01T00:00:00+00:00"))
        metadata = {"company": "TEST", "metric": "revenue", "period": "FY2025Q1", "unit": "USD", "basis": "GAAP"}
        comparison = {**metadata,
            "actual": {**metadata, **fact(110, "Forecast 110.", period="FY2025Q1"), "reported_at": "2025-05-01T00:00:00+00:00"},
            "benchmarks": [{"kind": "company_guidance", "issued_at": "2025-04-01T00:00:00+00:00",
                "estimate": {**metadata, **fact(100, "Guidance revenue 100.", period="FY2025Q1", sid=early["id"])}}]}
        self.draft = financial_case()
        self.draft.update(id="integration-case", title="Synthetic analyst research", mode="historical_replay",
            hypothesis="Revenue exceeds the registered threshold.", counterargument="Delivery may fall short.",
            source_ids=["s1", "early"], analyst_profile="william_ape_v2",
            analyst_method_ids=["wk01", "wk04", "wk05", "wk07", "wk08", "wk11"],
            expectations=[{"spec": comparison}])

    def tearDown(self):
        self.research.close()
        self.policy_patch.stop()
        self.temp.cleanup()

    def _original_rows(self):
        with closing(sqlite3.connect(self.path)) as db:
            return {"notes": db.execute("SELECT * FROM notes WHERE id<=585 ORDER BY id").fetchall(),
                    "sources": db.execute("SELECT * FROM knowledge_sources ORDER BY id").fetchall(),
                    "ownership": db.execute("SELECT * FROM knowledge_memory_sources WHERE note_id<=585 ORDER BY note_id,source_id").fetchall()}

    def test_teacher_lineage_is_exact_and_import_is_idempotent(self):
        first = import_analyst_methods(self.path)
        self.assertEqual(first["added_count"], 11)
        with closing(sqlite3.connect(self.path)) as db:
            for method in method_catalog():
                mid = int(first["method_mapping"][method["id"]][1:])
                self.assertEqual(db.execute("SELECT parent_note_id FROM knowledge_parents WHERE note_id=?", (mid,)).fetchall(),
                                 [(method["parent_memory_id"],)])
                raw = db.execute("SELECT raw FROM notes WHERE id=?", (mid,)).fetchone()[0]
                self.assertIn('"text_sha256"', raw)
                self.assertIn('"memory_id": ' + str(method["parent_memory_id"]), raw)
        before = _digest(self.path)
        self.assertEqual(import_analyst_methods(self.path)["reused_count"], 11)
        self.assertEqual(before, _digest(self.path))
        self.assertEqual(self.original_rows, self._original_rows())

    def test_missing_teacher_ownership_rejects_entire_batch(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DELETE FROM knowledge_memory_sources WHERE note_id=580")
        before = _digest(self.path)
        with self.assertRaisesRegex(ValueError, "K580"):
            import_analyst_methods(self.path)
        self.assertEqual(before, _digest(self.path))

    def test_registration_and_staged_sync_replay_preserve_sources_and_original_book(self):
        saved = register_case(self.research, self.draft)
        self.assertEqual(saved["version"], 1)
        self.assertEqual(register_case(self.research, self.draft)["version"], 1)
        replay = analyze_case(saved, saved["source_snapshots"])
        for field in ("company_model", "expectations", "analyst_methods"):
            self.assertEqual(saved[field], replay[field])
        receipt = sync_to_book(self.research, saved["id"], db_path=self.path)
        self.assertTrue(receipt["stage_verified"])
        self.assertTrue(Path(receipt["backup"]).is_file())
        note = self.knowledge.memory_detail(receipt["case"]["case_memory_id"])["memory"]
        self.assertLess(len(note["text"]), 24000)
        self.assertIn(self.source["attachments"][0]["sha256"], note["text"])
        self.assertIn(self.source["url"], note["text"])
        self.assertIn("not_visually_reviewed", note["text"])
        self.assertIn(book._digest(saved["company_model"]["spec"]), note["text"])
        self.assertIn('"consensus_status": "missing"', note["text"])
        self.assertEqual(self.original_rows, self._original_rows())
        summary = self.knowledge.source_detail(book.CANONICAL_SOURCE_ID)["source"]["learning"]
        self.assertEqual(summary["status"], "ready")
        self.assertEqual(summary["metadata"]["research_workflow_base_summary"], self.original_summary)
        self.assertTrue(summary["metadata"]["analyst_release_memory_ids"])
        before = _digest(self.path)
        second = sync_to_book(self.research, saved["id"], db_path=self.path)
        self.assertEqual(second["case"]["added_count"], 0)
        self.assertEqual(before, _digest(self.path))

    def test_forged_results_fail_before_book_append(self):
        saved = register_case(self.research, self.draft)
        book.import_methods(self.path)
        import_analyst_methods(self.path)
        before = _digest(self.path)
        for field in ("company_model", "expectations", "analyst_methods"):
            forged = deepcopy(saved)
            if field == "company_model":
                forged[field]["result"]["valuation"]["per_share"] = 999999
            elif field == "expectations":
                forged[field][0]["result"]["consensus_status"] = "available"
            else:
                forged[field]["result"]["results"][0]["status"] = "pass"
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "重算"):
                book.sync_research_case(self.path, forged)
            self.assertEqual(before, _digest(self.path))

    def test_versions_and_pending_review_never_overwrite_prior_judgment(self):
        first = register_case(self.research, self.draft)
        first_receipt = sync_to_book(self.research, first["id"], db_path=self.path)
        first_note_id = first_receipt["case"]["case_memory_id"]
        first_raw = self.knowledge.memory_detail(first_note_id)["memory"]["text"]
        pending = review_case(self.research, first["id"], first["version"], observations=[],
            observed_at="2025-06-02T00:00:00+00:00", lesson="This unverified success story must not enter the book.")
        self.assertEqual(pending["verdict"], "pending")
        receipt = sync_to_book(self.research, first["id"], db_path=self.path)
        pending_id = receipt["case"]["review_memory_ids"][0]
        pending_note = self.knowledge.memory_detail(pending_id)["memory"]
        self.assertIn("待驗證追蹤", pending_note["title"])
        self.assertNotIn("This unverified success story", pending_note["text"])
        revised = deepcopy(self.draft)
        revised["hypothesis"] = "Revised thesis after a documented challenge."
        revised["metrics"][0]["value"] = 111
        second = register_case(self.research, revised)
        self.assertEqual((second["version"], second["previous_version"]), (2, 1))
        sync_to_book(self.research, second["id"], 2, db_path=self.path)
        self.assertEqual(first, self.research.get_case(first["id"], 1))
        self.assertEqual(first_raw, self.knowledge.memory_detail(first_note_id)["memory"]["text"])
        with closing(sqlite3.connect(self.path)) as db:
            parents = {r[0] for r in db.execute("SELECT parent_note_id FROM knowledge_parents WHERE note_id=?", (pending_id,))}
        self.assertIn(first_note_id, parents)
        selected_ids = {int(first_receipt["methods"]["analyst_methods"]["method_mapping"][m][1:])
                        for m in self.draft["analyst_method_ids"]}
        self.assertTrue(selected_ids.issubset(parents))

    def test_mature_dated_business_failure_links_to_case_and_selected_methods(self):
        saved = register_case(self.research, self.draft)
        first = sync_to_book(self.research, saved["id"], db_path=self.path)
        original_analysis = deepcopy(saved["analyst_methods"])
        self.research.add_source(source("outcome", text="Revenue was 90 USD for FY2025.",
            published_at="2026-06-02T00:00:00+00:00", available_at="2026-06-02T00:00:00+00:00"))
        observation = {"target": "TEST", "metric": "revenue", "period": "FY2025", "unit": "USD", "value": 90,
                       "source_ids": ["outcome"], "evidence_quote": "Revenue was 90 USD for FY2025."}
        lesson = "Revenue missed the frozen threshold; revise the magnitude assumption. No price-return conclusion follows."
        reviewed = review_case(self.research, saved["id"], 1, observations=[observation],
            observed_at="2026-06-03T00:00:00+00:00", lesson=lesson, error_type="magnitude")
        self.assertEqual((reviewed["status"], reviewed["verdict"]), ("final", "refuted"))
        receipt = sync_to_book(self.research, saved["id"], 1, db_path=self.path)
        review_id = receipt["case"]["review_memory_ids"][0]
        note = self.knowledge.memory_detail(review_id)["memory"]
        self.assertIn("失敗修正", note["title"])
        self.assertIn(lesson, note["text"])
        self.assertIn(observation["evidence_quote"], note["text"])
        self.assertIn('"error_type": "magnitude"', note["text"])
        self.assertIn("非事前預測", note["text"])
        self.assertEqual(original_analysis, self.research.get_case(saved["id"], 1)["analyst_methods"])
        with closing(sqlite3.connect(self.path)) as db:
            parents = {r[0] for r in db.execute("SELECT parent_note_id FROM knowledge_parents WHERE note_id=?", (review_id,))}
        selected_ids = {int(first["methods"]["analyst_methods"]["method_mapping"][m][1:])
                        for m in self.draft["analyst_method_ids"]}
        self.assertTrue({first["case"]["case_memory_id"], *selected_ids}.issubset(parents))
        before = _digest(self.path)
        self.assertEqual(sync_to_book(self.research, saved["id"], 1, db_path=self.path)["case"]["added_count"], 0)
        self.assertEqual(before, _digest(self.path))

    def test_large_analysis_splits_without_losing_content_hashes_or_parent_links(self):
        from early_winter.research_analyst_book import compact_analysis
        draft = deepcopy(self.draft)
        brief = "BEGIN complete research reasoning. " + ("Synthetic counterevidence and causal uncertainty remain visible. " * 160) + " END complete reasoning."
        draft["research_brief"] = {"scope": brief}
        for index in range(12):
            sid = "extra-evidence-" + str(index)
            added = self.research.add_source(source(sid, title="Independent evidence " + str(index) + " contextual description " * 20,
                text="Synthetic independent disclosure " + str(index) + "."))
            draft["source_ids"].append(added["id"])
        saved = register_case(self.research, draft)
        complete_analysis = compact_analysis(saved)
        self.assertGreater(len(book._json(complete_analysis)) + len(book._json(book._manifest(saved["source_snapshots"]))), 24000)
        receipt = sync_to_book(self.research, saved["id"], db_path=self.path)
        case_receipt = receipt["case"]
        section_ids = case_receipt["analysis_memory_ids"]
        self.assertGreaterEqual(len(section_ids), 1)
        main_id = case_receipt["case_memory_id"]
        main_raw = self.knowledge.memory_detail(main_id)["memory"]["text"]
        main_body = json.loads(main_raw.split("研究內容：\n", 1)[1].split("\n來源與圖片追溯：\n", 1)[0])
        manifest = main_body["analyst_research"]
        self.assertEqual(manifest["complete_analysis_sha256"], book._digest(complete_analysis))
        self.assertIn(self.source["attachments"][0]["sha256"], main_raw)
        self.assertLessEqual(len(main_raw), 24000)
        by_key = {r["key"]: r["memory_id"] for r in case_receipt["records"]}
        selected_ids = {int(receipt["methods"]["analyst_methods"]["method_mapping"][m][1:]) for m in draft["analyst_method_ids"]}
        restored = {}
        for section in manifest["sections"]:
            note_id = by_key[section["key"]]
            self.assertIn(note_id, section_ids)
            raw = self.knowledge.memory_detail(note_id)["memory"]["text"]
            self.assertLessEqual(len(raw), 24000)
            content = json.loads(raw.split("\n", 1)[1])
            self.assertEqual(content["source_fingerprint"], saved["source_fingerprint"])
            self.assertEqual(content["version"], saved["version"])
            body = {key: value for key, value in content.items() if key in complete_analysis}
            self.assertEqual(section["sha256"], book._digest(body))
            restored.update(body)
            with closing(sqlite3.connect(self.path)) as db:
                parents = {r[0] for r in db.execute("SELECT parent_note_id FROM knowledge_parents WHERE note_id=?", (note_id,))}
            self.assertTrue({main_id, *selected_ids}.issubset(parents))
        self.assertEqual(restored["research_brief"]["scope"], brief)
        self.assertEqual(restored, {key: value for key, value in complete_analysis.items() if key not in {"analyst_profile", "full_record"}})
        before = _digest(self.path)
        again = sync_to_book(self.research, saved["id"], db_path=self.path)
        self.assertEqual(again["case"]["analysis_memory_ids"], section_ids)
        self.assertEqual(again["case"]["added_count"], 0)
        self.assertEqual(before, _digest(self.path))


if __name__ == "__main__":
    unittest.main()
