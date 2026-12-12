"""Offline orchestration and canonical-book integration contracts."""
import copy
from contextlib import closing
from datetime import date, timedelta
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "modules/news")]
from early_winter.research_store import ResearchStore
from early_winter import research_workflow as workflow
from early_winter import research_book as book
from memory_training.knowledge_store import KnowledgeStore

AS_OF = "2024-02-01T12:00:00+00:00"


def evidence(sid="s1", **changes):
    result = {"id": sid, "title": "Synthetic company disclosure", "url": "https://example.org/" + sid,
              "published_at": "2024-01-20T12:00:00Z", "sector": "ai_infrastructure",
              "entities": ["EXAMPLE"], "drivers": ["compute_delivery"],
              "text": "Base revenue was 100 USD. Demand increased; orders are growing.", "attachments": []}
    result.update(changes)
    return result


def model_spec():
    values = {"base_revenue": (100.0, "USD"), "exposed_share": (.5, "ratio"),
              "demand_growth": (.2, "ratio"), "realization_rate": (.8, "ratio"),
              "incremental_margin": (.4, "ratio"), "incremental_opex": (1.0, "USD"),
              "incremental_capex": (1.5, "USD"), "incremental_working_capital": (.3, "USD")}
    inputs = {name: {"value": value, "unit": unit, "period": "FY2023" if name in {"base_revenue", "exposed_share"} else "FY2024",
                     "assumption": True, "reason": "Explicit synthetic sensitivity assumption", "source_ids": []}
              for name, (value, unit) in values.items()}
    inputs["base_revenue"].update(assumption=False, reason="", source_ids=["s1"], evidence_quote="Base revenue was 100 USD.")
    return {"kind": "ai_capacity", "currency": "USD", "base_period": "FY2023", "period": "FY2024", "inputs": inputs}


def draft(**changes):
    result = {"id": "example-case", "title": "Synthetic demand and delivery", "sector": "ai_infrastructure",
              "mode": "historical_replay", "as_of": AS_OF, "source_ids": ["s1", "s2"],
              "hypothesis": "Capacity can realize part of the incremental demand.",
              "counterargument": "Delivery and acceptance may be late.", "invalidation": "Revenue below 105 USD.",
              "deadline": "2024-05-01", "metrics": [{"target": "EXAMPLE", "metric": "revenue", "operator": "gte", "value": 105,
                                                          "unit": "USD", "period": "FY2024"}],
              "model": model_spec(), "method_ids": [], "status": "research_lead"}
    result.update(changes)
    return result


class ResearchWorkflowTests(unittest.TestCase):
    def setUp(self):
        # Exercise URI escaping in both saved-news and book-sync read-only SQLite opens.
        self.temp = tempfile.TemporaryDirectory(prefix="research #資料 ", dir=ROOT / "tests")
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.store = ResearchStore(self.directory / "research.db")
        self.addCleanup(self.store.close)
        self.store.add_source(evidence())
        self.store.add_source(evidence("s2", text="Delivery capacity is constrained by customer acceptance."))
        for patcher in (patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("No network")),
                        patch("requests.sessions.Session.request", side_effect=AssertionError("No network"))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def make_book(self):
        path = self.directory / "knowledge.db"
        knowledge = KnowledgeStore(path)
        with patch("memory_training.knowledge_store.uuid.uuid4", return_value=book.CANONICAL_SOURCE_ID):
            knowledge.import_source("original.txt", "原有方法及來源。".encode(), title="固定研究書籍")
        policy = self.directory / "policy.json"
        policy.write_text(json.dumps({"canonical_source_id": book.CANONICAL_SOURCE_ID}), encoding="utf-8")
        return path, knowledge, policy

    def test_register_recomputes_claimed_results_and_preserves_versions(self):
        payload = draft(model={"spec": model_spec(), "result": {"base": {"revenue": 999999}}})
        first = workflow.register_case(self.store, payload)
        self.assertEqual(first["model"]["result"]["base"]["revenue"], 108)
        self.assertAlmostEqual(first["model"]["result"]["base"]["fcf_proxy_delta"], .4)
        self.assertEqual(payload["model"]["result"]["base"]["revenue"], 999999)
        second = workflow.register_case(self.store, draft(hypothesis="Delivery may be slower than initially assumed."))
        self.assertEqual(second["version"], 2)
        self.assertEqual(self.store.get_case(first["id"], 1), first)
        exported = workflow.export_case(self.store, first["id"], 1)
        self.assertEqual(exported["case"]["version"], 1)

    def test_future_model_evidence_is_rejected_before_any_case_write(self):
        self.store.add_source(evidence("future", published_at="2024-04-01T12:00:00Z", text="Base revenue was 100 USD."))
        spec = model_spec()
        spec["inputs"]["base_revenue"]["source_ids"] = ["future"]
        with self.assertRaises(ValueError):
            workflow.register_case(self.store, draft(source_ids=["s1", "future"], model=spec))
        self.assertEqual(self.store.list_cases(), [])

    def test_registration_requires_at_least_one_measurable_metric(self):
        with self.assertRaisesRegex(ValueError, "指標"):
            workflow.register_case(self.store, draft(metrics=[]))
        self.assertEqual(self.store.list_cases(), [])

    def test_candidate_list_links_two_sources_and_excludes_future(self):
        candidates = workflow.candidate_list(self.store, "ai_infrastructure", AS_OF)
        self.assertTrue(candidates)
        self.assertEqual(set(candidates[0]["source_ids"]), {"s1", "s2"})
        self.assertEqual(candidates[0]["independent_source_count"], 2)
        self.assertTrue(candidates[0]["requires_review"])
        self.store.add_source(evidence("future", published_at="2024-04-01T12:00:00Z", text="Capacity and demand later improved."))
        self.assertTrue(all("future" not in c["source_ids"] for c in workflow.candidate_list(self.store, "ai_infrastructure", AS_OF)))

    def test_review_with_no_observations_is_saved_pending(self):
        case = workflow.register_case(self.store, draft())
        review = workflow.review_case(self.store, case["id"], 1, observations=[], observed_at="2024-03-01T12:00:00Z", lesson="Waiting for the next disclosure.")
        self.assertEqual(review["evaluation"]["verdict"], "pending")
        self.assertEqual(review["status"], "provisional")
        self.assertEqual(len(self.store.list_reviews(case["id"])), 1)

    def test_outcome_is_recomputed_against_exact_period_and_recorded_version(self):
        case = workflow.register_case(self.store, draft())
        self.store.add_source(evidence("outcome", published_at="2024-05-03T12:00:00Z", text="FY2024 revenue was 106 USD."))
        observation = {"target": "EXAMPLE", "metric": "revenue", "period": "FY2024", "unit": "USD", "value": 106,
                       "source_ids": ["outcome"], "evidence_quote": "FY2024 revenue was 106 USD."}
        pending = workflow.review_case(self.store, case["id"], 1, observations=[dict(observation, period="FY2025")],
                                       observed_at="2024-05-04T12:00:00Z")
        self.assertEqual(pending["evaluation"]["verdict"], "pending")
        final = workflow.review_case(self.store, case["id"], 1, observations=[observation], observed_at="2024-05-04T12:00:00Z", lesson="Revenue threshold was met; causality remains uncertain.")
        self.assertEqual(final["evaluation"]["verdict"], "supported")
        self.assertEqual(final["status"], "final")
        self.assertEqual(self.store.get_case(case["id"], 1), case)

    def test_review_maturity_matches_engine_at_deadline_day_boundary(self):
        case = workflow.register_case(self.store, draft())
        self.store.add_source(evidence("outcome", published_at="2024-04-30T12:00:00Z", text="FY2024 revenue was 106 USD."))
        observation = {"target": "EXAMPLE", "metric": "revenue", "period": "FY2024", "unit": "USD", "value": 106,
                       "source_ids": ["outcome"], "evidence_quote": "FY2024 revenue was 106 USD."}
        review = workflow.review_case(self.store, case["id"], 1, observations=[observation], observed_at="2024-05-01T12:00:00Z")
        self.assertEqual(review["status"], review["evaluation"]["status"])
        self.assertEqual(review["status"], "provisional")

    def test_saved_news_uses_persisted_evidence_without_collecting(self):
        path = self.directory / "news.db"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE articles (id TEXT, metadata_json TEXT, canonical_url TEXT, first_seen TEXT, published_sort TEXT, updated_at TEXT)")
            for sid, at in (("valid", "2024-01-20T12:00:00Z"), ("unknown", "2024-01-20")):
                article = {"title": "Demand and capacity", "content": "Demand and delivery capacity changed.", "published_at": at, "tickers": ["EXAMPLE"]}
                db.execute("INSERT INTO articles VALUES(?,?,?,?,?,?)", (sid, json.dumps(article), "https://example.org/" + sid, "2026-11-01T00:00:00Z", at, "2026-11-01T00:00:00Z"))
        before = path.read_bytes()
        result = workflow.read_saved_news(path, "ai_infrastructure")
        self.assertEqual(len(result), 1)
        self.assertTrue(result[0]["id"].startswith("news-"))
        self.assertEqual(result[0]["url"], "https://example.org/valid")
        self.assertEqual(result[0]["captured_at"].replace("Z", "+00:00"), "2026-11-01T00:00:00+00:00")
        self.assertEqual(path.read_bytes(), before)

    def test_saved_news_identity_preserves_sector_and_content_versions(self):
        path = self.directory / "news.db"
        article = {"title": "Cloud and retail", "content": "Demand and capacity changed.",
                   "published_at": "2024-01-20T12:00:00Z", "tickers": ["EXAMPLE"]}
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE articles (id TEXT, metadata_json TEXT, canonical_url TEXT, first_seen TEXT, published_sort TEXT, updated_at TEXT)")
            db.execute("INSERT INTO articles VALUES(?,?,?,?,?,?)", ("shared", json.dumps(article), "https://example.org/shared", "2026-11-01T00:00:00Z", article["published_at"], "2026-11-01T00:00:00Z"))
        ai = workflow.read_saved_news(path, "ai_infrastructure")[0]
        retail = workflow.read_saved_news(path, "consumer_retail")[0]
        self.assertNotEqual(ai["id"], retail["id"])
        self.assertEqual(ai["origin_id"], retail["origin_id"])
        self.store.add_source(ai)
        self.store.add_source(retail)
        article["content"] += " The company later corrected the delivery wording."
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE articles SET metadata_json=?, updated_at=?", (json.dumps(article), "2026-11-02T00:00:00Z"))
        corrected = workflow.read_saved_news(path, "ai_infrastructure")[0]
        self.assertNotEqual(corrected["id"], ai["id"])
        self.assertEqual(corrected["origin_id"], ai["origin_id"])
        self.store.add_source(corrected)
        self.assertEqual(self.store.get_source(ai["id"])["text"], "Demand and capacity changed.")
        visible = {s["id"] for s in self.store.list_sources(as_of="2026-11-01T12:00:00Z")}
        self.assertIn(ai["id"], visible)
        self.assertNotIn(corrected["id"], visible)

    def test_book_sync_stages_replays_and_does_not_change_original_memory(self):
        path = self.directory / "knowledge.db"
        knowledge = KnowledgeStore(path)
        with patch("memory_training.knowledge_store.uuid.uuid4", return_value=book.CANONICAL_SOURCE_ID):
            knowledge.import_source("original.txt", "原有方法及來源。".encode(), title="固定研究書籍")
        original = knowledge.source_detail(book.CANONICAL_SOURCE_ID)["memories"][0]
        ticket = knowledge.begin_memory_learning(original["id"])
        knowledge.complete_memory_learning(ticket, {"summary": "原有方法", "conditions": "原有條件", "limitations": "原有限制", "research_use": "原有用途", "source_quote": original["text"]})
        original = knowledge.memory_detail(original["id"])
        policy = self.directory / "policy.json"
        policy.write_text(json.dumps({"canonical_source_id": book.CANONICAL_SOURCE_ID}), encoding="utf-8")
        case = workflow.register_case(self.store, draft())
        with patch.object(book, "POLICY", policy):
            receipt = workflow.sync_to_book(self.store, case["id"], 1, db_path=path)
            self.assertTrue(receipt["stage_verified"])
            self.assertFalse(receipt["summary_needs_refresh"])
            self.assertEqual(knowledge.source_detail(book.CANONICAL_SOURCE_ID)["source"]["learning"]["status"], "ready")
            self.assertTrue(Path(receipt["backup"]).is_file())
            digest = workflow._digest(path)
            second = workflow.sync_to_book(self.store, case["id"], 1, db_path=path)
            self.assertTrue(second["stage_verified"])
            self.assertEqual(workflow._digest(path), digest)
        latest = knowledge.memory_detail(original["memory"]["id"])
        # Linked book metadata legitimately gains a memory_count and a new
        # summary revision; the original note and its understanding must not.
        self.assertEqual({k: v for k, v in latest["memory"].items() if k != "sources"},
                         {k: v for k, v in original["memory"].items() if k != "sources"})
        for field in ("parents", "evidence", "experiments"):
            self.assertEqual(latest[field], original[field])
        self.assertEqual(len(knowledge.list_sources()), 1)

    def test_initial_pending_at_exact_case_cutoff_survives_reload_and_real_book_sync(self):
        case = workflow.register_case(self.store, draft())
        review = workflow.review_case(self.store, case["id"], 1, observations=[],
            observed_at="2024-02-01T20:00:00+08:00", lesson="Unverified success must not become a lesson.")
        self.assertEqual(review["observed_at"], case["as_of"])
        self.assertEqual(review["evaluation"]["observed_at"], review["observed_at"])
        self.assertEqual(review["evaluation"]["verdict"], "pending")
        self.assertEqual(review["status"], "provisional")
        path, knowledge, policy = self.make_book()
        with patch.object(book, "POLICY", policy):
            receipt = workflow.sync_to_book(self.store, case["id"], 1, db_path=path)
            self.assertTrue(receipt["stage_verified"])
            mid = receipt["case"]["review_memory_ids"][0]
            note = knowledge.memory_detail(mid)["memory"]
            self.assertIn("待驗證追蹤", note["title"])
            self.assertNotIn("Unverified success", note["text"])
            payload = json.loads(note["text"].split("\n", 1)[1])
            self.assertEqual(payload["evaluation"], review["evaluation"])
            baseline = workflow._digest(path)
            workflow.sync_to_book(self.store, case["id"], 1, db_path=path)
            self.assertEqual(workflow._digest(path), baseline)
        self.assertEqual(self.store.list_reviews(case["id"], 1)[0], review)

    def test_final_offset_timestamp_and_csv_prices_save_reload_sync_without_losing_inputs(self):
        case = workflow.register_case(self.store, draft())
        self.store.add_source(evidence("outcome", published_at="2024-05-03T12:00:00Z", text="FY2024 revenue was 106 USD."))
        observation = {"target": "EXAMPLE", "metric": "revenue", "period": "FY2024", "unit": "USD", "value": 106,
                       "source_ids": ["outcome"], "evidence_quote": "FY2024 revenue was 106 USD."}
        inputs = {"publication_date": "2024-02-01", "as_of": "2024-09-16T12:00:00Z", "windows": [7, 21, 90, 180]}
        provenance = {}
        for series, multiplier in (("stock", 1.0), ("benchmark", .5), ("sector_benchmark", .75)):
            rows = []
            for index in range(220):
                day = date(2024, 2, 1) + timedelta(days=index)
                if day.weekday() < 5:
                    rows.append({"date": day.isoformat(), "close": 100 + index * .1 * multiplier})
            raw = pd.DataFrame(rows).to_csv(index=False).encode("utf-8")
            path = self.directory / (series + ".csv")
            path.write_bytes(raw)
            inputs[series] = workflow.price_csv_rows(pd.read_csv(io.BytesIO(raw)))
            provenance[series] = {"source_url": "https://example.org/prices/" + series,
                                  "path": str(path), "sha256": hashlib.sha256(raw).hexdigest(),
                                  "provider": "synthetic test fixture", "captured_at": "2024-09-16T12:00:00Z"}
        packet = {"inputs": inputs, "provenance": provenance, "result": {"forged": "must be recalculated"}}
        original_packet = copy.deepcopy(packet)
        review = workflow.review_case(self.store, case["id"], 1, observations=[observation],
            observed_at="2024-09-16T20:00:00+08:00", lesson="Revenue met the recorded threshold; the price path does not prove the mechanism.",
            price_evidence=packet)
        self.assertEqual(packet, original_packet)
        self.assertEqual(review["observed_at"], "2024-09-16T12:00:00.000000+00:00")
        self.assertEqual(review["evaluation"]["observed_at"], review["observed_at"])
        self.assertEqual(review["price_evaluation"]["inputs"]["as_of"], review["observed_at"])
        self.assertEqual(review["evaluation"]["verdict"], "supported")
        self.assertEqual(review["price_evaluation"]["result"]["status"], "final")
        self.assertNotIn("forged", review["price_evaluation"]["result"])
        self.assertEqual(self.store.list_reviews(case["id"], 1)[0], review)
        path, knowledge, policy = self.make_book()
        with patch.object(book, "POLICY", policy):
            receipt = workflow.sync_to_book(self.store, case["id"], 1, db_path=path)
            self.assertTrue(receipt["stage_verified"])
            note = knowledge.memory_detail(receipt["case"]["review_memory_ids"][0])["memory"]
            self.assertIn("成立條件", note["title"])
            body = json.loads(note["text"].split("\n", 1)[1])
            compact = body["price_evaluation"]
            self.assertNotIn("inputs", compact)
            self.assertEqual(compact["inputs_sha256"], book._digest(review["price_evaluation"]["inputs"]))
            self.assertEqual(compact["provenance"], provenance)
            self.assertEqual(compact["result"], review["price_evaluation"]["result"])
            self.assertLess(len(note["text"]), 24000)
            baseline = workflow._digest(path)
            workflow.sync_to_book(self.store, case["id"], 1, db_path=path)
            self.assertEqual(workflow._digest(path), baseline)
        # Full dated input series and original CSV provenance remain in the
        # immutable ledger even though the book stores only the compact view.
        reloaded = self.store.list_reviews(case["id"], 1)[0]
        self.assertEqual(reloaded["price_evaluation"], review["price_evaluation"])
        self.assertGreater(len(reloaded["price_evaluation"]["inputs"]["stock"]), 150)
        for item in provenance.values():
            self.assertEqual(hashlib.sha256(Path(item["path"]).read_bytes()).hexdigest(), item["sha256"])


if __name__ == "__main__":
    unittest.main()
