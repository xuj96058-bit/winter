"""Canonical book identity, immutable versions, provenance and honest lessons."""
from contextlib import closing
from datetime import date, timedelta
import copy
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parents[1] / "src")]

from memory_training.knowledge_store import KnowledgeStore
from early_winter import research_book as book


class ResearchBookTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.root = Path(self.temp.name)
        self.path = self.root / "knowledge.db"
        self.policy = self.root / "policy.json"
        self.policy.write_text(json.dumps({"canonical_source_id": book.CANONICAL_SOURCE_ID}), encoding="utf-8")
        self.policy_patch = patch.object(book, "POLICY", self.policy)
        self.policy_patch.start()
        self.store = KnowledgeStore(self.path)
        with patch("memory_training.knowledge_store.uuid.uuid4", return_value=book.CANONICAL_SOURCE_ID):
            self.store.import_source("original.txt", "原有內容與圖片不可改寫。".encode(), title="固定研究書籍")
        self.source = {"id": "s1", "title": "original report", "url": "https://example.org/report",
                       "published_at": "2024-01-01T12:00:00+00:00", "available_at": "2024-01-01T12:00:00+00:00",
                       "captured_at": "2026-11-05T00:00:00+00:00", "origin_id": "filing1",
                       "text": "收入100美元。", "attachments": []}
        self.case = {"id": "case1", "version": 1, "title": "零售研究", "sector": "consumer_retail",
                     "mode": "historical_replay", "as_of": "2024-01-02T00:00:00+00:00",
                     "deadline": "2024-04-01", "source_ids": ["s1"], "source_snapshots": [self.source],
                     "hypothesis": "收入成長。", "counterargument": "需求轉弱。", "invalidation": "同口徑收入下降。",
                     "metrics": [{"target": "WMT", "metric": "revenue", "operator": "gte", "value": 100,
                                  "unit": "USD", "period": "FY24"}],
                     "model": {}, "method_ids": [], "status": "research_lead"}

    def tearDown(self):
        self.policy_patch.stop()
        self.temp.cleanup()

    def test_canonical_missing_does_not_create_a_book(self):
        before = self.root / "absent.db"
        with self.assertRaisesRegex(ValueError, "固定研究書籍"):
            book.import_methods(before)
        self.assertFalse(before.exists())

    def test_methods_are_idempotent_keep_original_and_invalidate_summary(self):
        original = self.store.source_detail(book.CANONICAL_SOURCE_ID)["memories"][0]
        first = book.import_methods(self.path)
        self.assertEqual(first["added_count"], 4)
        before = self.path.read_bytes()
        second = book.import_methods(self.path)
        self.assertEqual(second["reused_count"], 4)
        self.assertEqual(before, self.path.read_bytes())
        self.assertEqual(original["text"], self.store.memory_detail(original["id"])["memory"]["text"])
        self.assertEqual(len(self.store.list_sources()), 1)
        self.assertTrue(first["summary_needs_refresh"])

    def test_case_keeps_image_hash_and_cannot_rewrite_a_saved_version(self):
        book.import_methods(self.path)
        img = self.root / "original.png"
        img.write_bytes(b"test-image-original")
        self.source["attachments"] = [{"path": str(img), "sha256": hashlib.sha256(img.read_bytes()).hexdigest(),
                                      "source_url": "https://example.org/figure", "review_status": "not_visually_reviewed"}]
        result = book.sync_research_case(self.path, self.case)
        note = self.store.memory_detail(result["case_memory_id"])["memory"]
        self.assertIn("not_visually_reviewed", note["text"])
        self.assertIn("歷史重播教材（非事前預測）", note["text"])
        self.assertEqual(book.sync_research_case(self.path, self.case)["added_count"], 0)
        self.case["hypothesis"] = "事後改成完全相反。"
        with self.assertRaisesRegex(ValueError, "新版本"):
            book.sync_research_case(self.path, self.case)
        self.case["version"] = 2
        self.assertEqual(book.sync_research_case(self.path, self.case)["added_count"], 1)
        img.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "圖片"):
            book.sync_research_case(self.path, self.case)

    def test_future_evidence_and_unknown_method_are_rejected_before_append(self):
        before = len(self.store.list_memories())
        self.source["available_at"] = "2025-01-01T00:00:00Z"
        with self.assertRaisesRegex(ValueError, "截止"):
            book.sync_research_case(self.path, self.case)
        self.source["available_at"] = self.source["published_at"]
        self.case["method_ids"] = ["K9999999"]
        with self.assertRaisesRegex(ValueError, "方法"):
            book.sync_research_case(self.path, self.case)
        self.assertEqual(before, len(self.store.list_memories()))

    def test_method_parent_trace_is_saved(self):
        methods = book.import_methods(self.path)
        self.case["method_ids"] = [methods["method_ids"][0]]
        result = book.sync_research_case(self.path, self.case)
        with closing(sqlite3.connect(self.path)) as db:
            parents = db.execute("SELECT parent_note_id FROM knowledge_parents WHERE note_id=?", (result["case_memory_id"],)).fetchall()
        self.assertEqual(parents, [(int(methods["method_ids"][0][1:]),)])

    def test_forged_success_review_is_rejected(self):
        book.import_methods(self.path)
        later = dict(self.source, id="s2", published_at="2024-04-01T00:00:00Z", available_at="2024-04-01T00:00:00Z")
        review = {"id": "r1", "observed_at": "2024-04-02T00:00:00Z", "source_snapshots": [later],
                  "observations": [], "evaluation": {"verdict": "supported", "status": "final"},
                  "lesson": "沒有證據也宣稱成功。"}
        with self.assertRaisesRegex(ValueError, "重算"):
            book.sync_research_case(self.path, self.case, [review])

    def test_final_verified_result_becomes_lesson_but_pending_does_not(self):
        book.import_methods(self.path)
        later = dict(self.source, id="s2", published_at="2024-04-01T00:00:00Z", available_at="2024-04-01T00:00:00Z",
                     text="Revenue was 110 USD for FY24.")
        observation = {"target": "WMT", "metric": "revenue", "value": 110, "unit": "USD", "period": "FY24",
                       "source_ids": ["s2"], "evidence_quote": "Revenue was 110 USD for FY24."}
        review = {"id": "r1", "observed_at": "2024-04-02T00:00:00Z", "source_snapshots": [later],
                  "observations": [observation], "lesson": "此同口徑收入門檻成立，不能直接推導股價便宜。"}
        saved = book.sync_research_case(self.path, self.case, [review])
        note = self.store.memory_detail(saved["review_memory_ids"][0])["memory"]
        self.assertIn("成立條件", note["title"])
        self.assertIn("非事前預測", note["text"])
        pending = dict(review, id="r2", observations=[], lesson="不應採用的成功故事")
        saved = book.sync_research_case(self.path, self.case, [pending])
        note = self.store.memory_detail(saved["review_memory_ids"][0])["memory"]
        self.assertIn("待驗證追蹤", note["title"])
        self.assertNotIn("不應採用的成功故事", note["text"])

    def test_summary_retains_previous_synthesis_and_replays_without_write(self):
        # All baseline memories need an understanding before they can be cited.
        old = self.store.source_detail(book.CANONICAL_SOURCE_ID)["memories"][0]
        ticket = self.store.begin_memory_learning(old["id"])
        self.store.complete_memory_learning(ticket, {"summary": "原有研究", "conditions": "原有條件", "limitations": "原有限制", "research_use": "原有用途", "source_quote": old["text"]})
        ticket = self.store.begin_source_summary(book.CANONICAL_SOURCE_ID)
        prior = {"summary": "舊研究內容仍然重要。", "limitations": "舊限制不得丟棄。", "themes": [{"title": "舊主題", "text": "舊理解。", "memory_ids": [old["id"]]}]}
        self.store.complete_source_summary(ticket, prior)
        book.import_methods(self.path)
        book.refresh_book_summary(self.path)
        summary = self.store.source_detail(book.CANONICAL_SOURCE_ID)["source"]["learning"]
        self.assertIn(prior["summary"], summary["body"]["summary"])
        self.assertEqual(prior, summary["metadata"]["research_workflow_base_summary"])
        before = self.path.read_bytes()
        self.assertTrue(book.refresh_book_summary(self.path)["reused"])
        self.assertEqual(before, self.path.read_bytes())

    def test_empty_observations_with_case_sources_remain_pending(self):
        book.import_methods(self.path)
        from early_winter.research_engine import evaluate_metrics
        review = {"id": "pending-with-baseline", "observed_at": "2024-02-01T00:00:00Z",
                  "source_snapshots": self.case["source_snapshots"], "observations": [],
                  "lesson": "不應保存為成功的聲稱"}
        review["evaluation"] = evaluate_metrics(self.case, [], review["source_snapshots"], review["observed_at"])
        self.assertEqual(review["evaluation"]["source_ids"], [])
        saved = book.sync_research_case(self.path, self.case, [review])
        note = self.store.memory_detail(saved["review_memory_ids"][0])["memory"]
        self.assertIn("待驗證追蹤", note["title"])
        self.assertNotIn("不應保存為成功的聲稱", note["text"])
        self.assertIn('"verdict": "pending"', note["text"])

    def test_empty_method_list_gets_sector_workflow_parents_without_rewriting_case(self):
        methods = book.import_methods(self.path)
        original = copy.deepcopy(self.case)
        saved = book.sync_research_case(self.path, self.case)
        self.assertEqual(self.case, original)
        self.assertEqual(saved["workflow_method_ids"], [methods["method_ids"][i] for i in (0, 2, 3)])
        self.assertEqual(saved["workflow_method_selection"], "implementation_by_sector_not_user_method_selection")
        with closing(sqlite3.connect(self.path)) as db:
            ids = [r[0] for r in db.execute("SELECT parent_note_id FROM knowledge_parents WHERE note_id=? ORDER BY parent_note_id", (saved["case_memory_id"],))]
        self.assertEqual(ids, [int(methods["method_ids"][i][1:]) for i in (0, 2, 3)])
        self.case.update(id="ai", sector="ai_infrastructure")
        saved = book.sync_research_case(self.path, self.case)
        self.assertEqual(saved["workflow_method_ids"], [methods["method_ids"][i] for i in (0, 1, 3)])

    def _price_review(self):
        from early_winter.research_prices import evaluate_price_windows
        data = []
        for day in range(220):
            current = date(2024, 1, 1) + timedelta(days=day)
            if current.weekday() < 5:
                data.append({"date": current.isoformat(), "close": 100 + day / 10,
                             "available_at": current.isoformat() + "T22:00:00Z"})
        inputs = {"stock": data, "benchmark": data, "sector_benchmark": data,
                  "publication_date": "2024-01-01", "as_of": "2024-08-01T23:00:00Z"}
        raw = self.root / "original-prices.json"
        raw.write_text(json.dumps(inputs), encoding="utf-8")
        return {"id": "price-review", "observed_at": inputs["as_of"], "source_snapshots": self.case["source_snapshots"],
                "observations": [], "lesson": "股價上漲不能補足業務證據。", "price_evaluation": {
                    "inputs": inputs, "result": evaluate_price_windows(**inputs),
                    "provenance": {"provider": "synthetic test fixture", "files": [{"path": str(raw), "sha256": hashlib.sha256(raw.read_bytes()).hexdigest()}]}}}

    def test_price_review_is_recalculated_compact_and_separate_from_business(self):
        book.import_methods(self.path)
        review = self._price_review()
        saved = book.sync_research_case(self.path, self.case, [review])
        note = self.store.memory_detail(saved["review_memory_ids"][0])["memory"]
        payload = json.loads(note["text"].split("\n", 1)[1])
        price = payload["price_evaluation"]
        self.assertEqual(price["inputs_sha256"], book._digest(review["price_evaluation"]["inputs"]))
        self.assertNotIn("inputs", price)
        self.assertEqual(payload["evaluation"]["verdict"], "pending")
        self.assertIn("待驗證追蹤", note["title"])
        self.assertLess(len(note["text"]), 24000)
        self.assertEqual(book.sync_research_case(self.path, self.case, [review])["added_count"], 0)

    def test_forged_price_result_and_changed_raw_archive_are_rejected(self):
        book.import_methods(self.path)
        review = self._price_review()
        forged = copy.deepcopy(review)
        forged["price_evaluation"]["result"]["windows"][0]["status"] = "invented"
        before = len(self.store.list_memories())
        with self.assertRaisesRegex(ValueError, "價格.*重算"):
            book.sync_research_case(self.path, self.case, [forged])
        self.assertEqual(before, len(self.store.list_memories()))
        file = Path(review["price_evaluation"]["provenance"]["files"][0]["path"])
        file.write_text("changed", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "價格檔案"):
            book.sync_research_case(self.path, self.case, [review])


if __name__ == "__main__":
    unittest.main()
