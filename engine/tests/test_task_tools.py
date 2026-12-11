"""Real tool integration with isolated data; remote services are injected."""
from copy import deepcopy
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "modules" / "news")]
from memory_training.knowledge_store import KnowledgeStore
from early_winter.workbench.task_tools import ResearchTools

ASOF = "2099-01-01T00:00:00+00:00"
BODY = "Demand supports delivery. Price competition offsets margin. Revenue 100. Gross profit 40."


class ResearchToolTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = KnowledgeStore(self.root / "knowledge.db")
        self.source = self.store.import_source("original.txt", BODY.encode(), title="Market evidence")
        self.news = self.root / "news.db"

    def tools(self, **kwargs):
        return ResearchTools(self.store, source_ids=[self.source["id"]], as_of=ASOF,
                             retrieval_mode="bm25", **kwargs)

    def discover(self, tools):
        result = tools.execute("search_knowledge", {"query": "Demand delivery competition revenue", "limit": 2})
        self.assertTrue(result["evidence"])
        return result["evidence"][0]["id"]

    def article(self, identifier="one", text=BODY, **overrides):
        with closing(sqlite3.connect(self.news)) as db:
            db.execute("CREATE TABLE IF NOT EXISTS articles (id TEXT PRIMARY KEY, metadata_json TEXT, canonical_url TEXT, first_seen TEXT, updated_at TEXT, published_sort TEXT)")
            payload = {"title": "TEST demand revenue", "content": text,
                       "published_at": "2026-01-01T00:00:00+00:00", "content_scope": "full_text", **overrides}
            db.execute("INSERT OR REPLACE INTO articles VALUES(?,?,?,?,?,?)", (identifier, json.dumps(payload),
                "https://www.sec.gov/test/" + identifier, "2026-01-02T00:00:00+00:00",
                "2026-01-02T00:00:00+00:00", payload.get("published_at")))
            db.commit()

    @staticmethod
    def check_args(mid, ids, case=None):
        return {"mode": "execute", "sector": "ai_infrastructure", "method_ids": [mid],
                "evidence_ids": ids, "inputs_json": json.dumps(case or {})}

    def test_definitions_are_strict_and_search_is_absent_without_opt_in(self):
        definitions = self.tools().definitions()
        self.assertEqual({d["name"] for d in definitions}, {"search_knowledge", "search_saved_news", "read_source", "run_method_checks", "save_research_result"})
        for definition in definitions:
            self.assertTrue(definition["strict"])
            schema = definition["parameters"]
            self.assertFalse(schema["additionalProperties"])
            self.assertEqual(set(schema["required"]), set(schema["properties"]))
        self.assertIn("search_external_evidence", [d["name"] for d in self.tools(search_enabled=True).definitions()])

    def test_unknown_or_malformed_tool_arguments_never_execute(self):
        tools = self.tools()
        for name, args in [("shell", {"command": "echo nope"}),
                           ("search_external_evidence", {"query": "test"}),
                           ("search_knowledge", {"query": "test", "limit": True}),
                           ("search_knowledge", {"query": "test", "limit": 2, "path": "elsewhere"}),
                           ("search_knowledge", {"query": "test"})]:
            with self.assertRaises(ValueError):
                tools.execute(name, args)
        self.assertFalse(tools.state["evidence"])

    def test_knowledge_scope_and_real_source_read(self):
        other = self.store.import_source("private.txt", b"Private unselected demand secret", title="Other")
        tools = self.tools()
        identifier = self.discover(tools)
        self.assertEqual(tools.state["evidence"][identifier]["source_ids"], [self.source["id"]])
        result = tools.execute("read_source", {"evidence_id": identifier, "offset": 0, "max_chars": 1000, "fetch_original": False})
        self.assertEqual(result["text"], BODY)
        self.assertEqual(result["kind"], "original")
        other_id = self.store.source_detail(other["id"])["memories"][0]["id"]
        with self.assertRaises(ValueError):
            tools.execute("read_source", {"evidence_id": "K" + str(other_id), "offset": 0, "max_chars": 1000, "fetch_original": False})

    def test_source_update_and_deletion_revoke_previous_tool_state(self):
        tools = self.tools()
        identifier = self.discover(tools)
        note = self.store.source_detail(self.source["id"])["memories"][0]
        self.assertTrue(tools.validate_state())
        self.store.update_memory(note["id"], "New unrelated text", expected_revision=note["revision"])
        self.assertFalse(tools.validate_state())
        with self.assertRaises(ValueError):
            tools.execute("read_source", {"evidence_id": identifier, "offset": 0, "max_chars": 500, "fetch_original": False})

    def test_news_search_filters_future_unknown_dates_and_revalidates_revision(self):
        self.article()
        self.article("future", published_at="2100-01-01T00:00:00+00:00")
        self.article("undated", published_at=None)
        tools = self.tools(news_db_path=self.news)
        result = tools.execute("search_saved_news", {"query": "TEST revenue", "limit": 6})
        self.assertEqual(len(result["evidence"]), 1)
        self.assertEqual(result["evidence"][0]["kind"], "original")
        identifier = result["evidence"][0]["id"]
        self.assertTrue(tools.validate_state())
        self.article(text="Revenue revised 200")
        self.assertFalse(tools.validate_state())
        self.assertEqual(tools.state["evidence"][identifier]["text"], BODY)

    def test_missing_news_database_stays_missing(self):
        tools = self.tools(news_db_path=self.news)
        result = tools.execute("search_saved_news", {"query": "TEST", "limit": 2})
        self.assertFalse(result["evidence"])
        self.assertFalse(self.news.exists())

    def test_external_search_is_bounded_cached_as_summary_and_failure_is_sanitized(self):
        calls = []
        def searcher(query, **kwargs):
            calls.append(query)
            return {"sources": [{"title": "Revenue filing", "url": "https://www.sec.gov/test",
                                 "content": "Revenue 100."}], "usage": {"total_tokens": 12, "arbitrary": "private"}}
        tools = self.tools(search_enabled=True, search_api_key="test-credential", searcher=searcher)
        first = tools.execute("search_external_evidence", {"query": "TEST revenue"})
        self.assertEqual(first["evidence"][0]["kind"], "search_summary")
        self.assertEqual(first["usage"], {"total_tokens": 12})
        self.assertFalse(tools.execute("search_external_evidence", {"query": "TEST revenue"})["evidence"])
        tools.execute("search_external_evidence", {"query": "TEST debt"})
        self.assertFalse(tools.execute("search_external_evidence", {"query": "TEST cash"})["evidence"])
        self.assertEqual(len(calls), 2)
        self.assertNotIn("test-credential", json.dumps(tools.state))
        def failing(*args, **kwargs):
            raise RuntimeError("test-credential upstream raw body")
        failed = self.tools(search_enabled=True, search_api_key="test-credential", searcher=failing)
        outcome = failed.execute("search_external_evidence", {"query": "TEST"})
        self.assertTrue(outcome["search_failed"])
        self.assertNotIn("test-credential", json.dumps(outcome))
        self.assertEqual(failed.state["search_count"], 1)

    def test_read_external_original_uses_allowlisted_existing_reader(self):
        def searcher(*args, **kwargs):
            return {"sources": [{"title": "Revenue filing", "url": "https://www.sec.gov/test", "content": "Revenue 100."}]}
        calls = []
        def fetcher(source, topic, get):
            calls.append(source["url"])
            return {"content": "Actual original revenue filing " * 12, "retrieved_at": "2026-11-09T00:00:00+00:00"}, {"status": "ok"}
        tools = self.tools(search_enabled=True, search_api_key="test-only", searcher=searcher, evidence_fetcher=fetcher)
        identifier = tools.execute("search_external_evidence", {"query": "TEST"})["evidence"][0]["id"]
        result = tools.execute("read_source", {"evidence_id": identifier, "offset": 0, "max_chars": 1000, "fetch_original": True})
        self.assertEqual(result["kind"], "original_unverified_date")
        self.assertIn("Actual original", result["text"])
        self.assertEqual(len(calls), 1)
        repeated = tools.execute("search_external_evidence", {"query": "TEST next gap"})
        self.assertEqual(repeated["evidence"][0]["kind"], "original_unverified_date")
        tools.execute("read_source", {"evidence_id": identifier, "offset": 0, "max_chars": 1000, "fetch_original": True})
        self.assertEqual(len(calls), 1)

    def test_original_fetch_attempts_are_deduplicated_and_bounded_across_restore(self):
        def searcher(query, **kwargs):
            indices = range(6) if query.startswith("first") else [0, 6]
            return {"sources": [{"title": "Filing", "url": "https://www.sec.gov/test/" + str(i),
                                 "content": query + str(i)} for i in indices]}
        calls = []
        def fetcher(source, topic, get):
            calls.append(source["url"])
            return {}, {"status": "failed"}
        tools = self.tools(search_enabled=True, search_api_key="test-only", searcher=searcher, evidence_fetcher=fetcher)
        entries = tools.execute("search_external_evidence", {"query": "first"})["evidence"]
        entries += tools.execute("search_external_evidence", {"query": "second"})["evidence"]
        for entry in entries:
            result = tools.execute("read_source", {"evidence_id": entry["id"], "offset": 0, "max_chars": 1000, "fetch_original": True})
            self.assertEqual(result["kind"], "search_summary")
        self.assertEqual(len(calls), 6)
        self.assertEqual(len(set(calls)), 6)
        self.assertEqual(tools.state["fetch_count"], 6)
        restored = self.tools(search_enabled=True, search_api_key="test-only", state=tools.state, evidence_fetcher=fetcher)
        restored.execute("read_source", {"evidence_id": entries[-1]["id"], "offset": 0, "max_chars": 1000, "fetch_original": True})
        self.assertEqual(len(calls), 6)

    def test_original_fetch_rejects_unapproved_url_before_reader(self):
        calls = []
        tools = self.tools(search_enabled=True, search_api_key="test-only", searcher=lambda *a, **kw: {
            "sources": [{"title": "Summary", "url": "https://127.0.0.1/private", "content": BODY}]},
            evidence_fetcher=lambda *a: calls.append(a))
        identifier = tools.execute("search_external_evidence", {"query": "TEST"})["evidence"][0]["id"]
        result = tools.execute("read_source", {"evidence_id": identifier, "offset": 0, "max_chars": 1000, "fetch_original": True})
        self.assertEqual(result["kind"], "search_summary")
        self.assertIn("gap", result)
        self.assertEqual(calls, [])
        self.assertEqual(tools.state["fetch_count"], 0)

    def test_oversized_results_rollback_evidence_but_preserve_remote_reservations(self):
        tools = self.tools()
        initial = deepcopy(tools.state)
        with patch("early_winter.workbench.task_tools.MAX_STATE_CHARS", 10):
            with self.assertRaises(ValueError):
                self.discover(tools)
        self.assertEqual(tools.state, initial)
        calls = []
        def searcher(*args, **kwargs):
            calls.append(args)
            return {"sources": [{"title": "Filing", "url": "https://www.sec.gov/test", "content": BODY}]}
        remote = self.tools(search_enabled=True, search_api_key="test-only", searcher=searcher)
        with patch("early_winter.workbench.task_tools.MAX_STATE_CHARS", 10):
            with self.assertRaises(ValueError):
                remote.execute("search_external_evidence", {"query": "TEST"})
        self.assertFalse(remote.state["evidence"])
        self.assertEqual(remote.state["search_count"], 1)
        remote.execute("search_external_evidence", {"query": "TEST"})
        self.assertEqual(len(calls), 1)

    def test_oversized_original_result_keeps_fetch_attempt_consumed(self):
        calls = []
        def fetcher(*args):
            calls.append(args)
            return {"content": BODY, "retrieved_at": "x" * 60000}, {"status": "ok"}
        tools = self.tools(search_enabled=True, search_api_key="test-only", evidence_fetcher=fetcher,
            searcher=lambda *a, **kw: {"sources": [{"title": "Filing", "url": "https://www.sec.gov/test", "content": BODY}]})
        identifier = tools.execute("search_external_evidence", {"query": "TEST"})["evidence"][0]["id"]
        args = {"evidence_id": identifier, "offset": 0, "max_chars": 1000, "fetch_original": True}
        with self.assertRaises(ValueError):
            tools.execute("read_source", args)
        self.assertEqual(tools.state["evidence"][identifier]["kind"], "search_summary")
        self.assertTrue(tools.state["evidence"][identifier]["fetch_attempted"])
        self.assertEqual(tools.state["fetch_count"], 1)
        tools.execute("read_source", args)
        self.assertEqual(len(calls), 1)

    def test_method_calls_perform_actual_checks_and_return_missing_evidence(self):
        tools = self.tools()
        identifier = self.discover(tools)
        catalog = tools.execute("run_method_checks", {"mode": "catalog", "sector": "ai_infrastructure",
            "method_ids": [], "evidence_ids": [], "inputs_json": "{}"})
        self.assertEqual(len(catalog["methods"]), 11)
        self.assertEqual(tools.state["method_runs"], [])
        links = [{"from": "demand", "to": "delivery", "direction": "positive", "lag_days": 30,
                  "alternative": "capacity constraint", "source_ids": [identifier], "evidence_quote": "Demand supports delivery."},
                 {"from": "competition", "to": "delivery", "direction": "negative", "lag_days": 5,
                  "alternative": "demand offsets prices", "source_ids": [identifier], "evidence_quote": "Price competition offsets margin."}]
        args = self.check_args("wk02", [identifier], {"method_evidence": {"wk02": {"links": links}}})
        result = tools.execute("run_method_checks", args)
        self.assertEqual(result["status"], "ready_for_review")
        self.assertEqual(result["results"][0]["output"]["nodes"], 3)
        self.assertTrue(any(a["action"] == "calculate" for a in result["actions"]))
        receipt = tools.state["evidence"][result["method_run_id"]]
        self.assertEqual(receipt["kind"], "method_result")
        self.assertEqual(receipt["evidence_ids"], [identifier])
        self.assertEqual(receipt["status"], "ready_for_review")
        self.assertTrue(tools.validate_state())
        read = tools.execute("read_source", {"evidence_id": result["method_run_id"], "offset": 0,
            "max_chars": 6000, "fetch_original": False})
        self.assertIn('"calculate"', read["text"])
        misuse = tools.execute("run_method_checks", self.check_args("wk02", [receipt["id"]]))
        self.assertEqual(misuse["status"], "needs_evidence")
        self.assertEqual(misuse["excluded_evidence"][0]["id"], receipt["id"])
        links[0]["evidence_quote"] = "Invented quotation"
        args["inputs_json"] = json.dumps({"method_evidence": {"wk02": {"links": links}}})
        self.assertEqual(tools.execute("run_method_checks", args)["status"], "blocked")
        missing = tools.execute("run_method_checks", self.check_args("wk05", [identifier]))
        self.assertEqual(missing["status"], "needs_evidence")
        self.assertIn("company_model", missing["results"][0]["checks"][0]["label"])

    def test_method_recomputes_instead_of_trusting_company_model_result(self):
        tools = self.tools()
        identifier = self.discover(tools)
        args = self.check_args("wk04", [identifier], {"company_model": {
            "status": "pass", "result": {"status": "pass", "trace": [{"value": 999999}], "base": {"cash": 999999}}}})
        result = tools.execute("run_method_checks", args)
        self.assertEqual(result["status"], "blocked")
        self.assertIsNone(result["results"][0]["output"])
        self.assertFalse(any(a["action"] == "recompute_company_model" for a in result["actions"]))

    def test_method_cannot_use_search_summary_as_original_numeric_evidence(self):
        tools = self.tools(search_enabled=True, search_api_key="test", searcher=lambda *a, **kw: {
            "sources": [{"title": "Revenue", "url": "https://www.sec.gov/test", "content": BODY}]})
        identifier = tools.execute("search_external_evidence", {"query": "revenue"})["evidence"][0]["id"]
        result = tools.execute("run_method_checks", self.check_args("wk02", [identifier]))
        self.assertEqual(result["status"], "needs_evidence")
        self.assertEqual(result["excluded_evidence"][0]["id"], identifier)

    def test_saved_tool_state_restores_without_credentials_or_fabricated_results(self):
        tools = self.tools()
        identifier = self.discover(tools)
        restored = self.tools(state=json.loads(json.dumps(tools.state)))
        self.assertTrue(restored.validate_state())
        result = restored.execute("read_source", {"evidence_id": identifier, "offset": 0, "max_chars": 1000, "fetch_original": False})
        self.assertEqual(result["text"], BODY)
        args = self.check_args("wk02", [identifier], {"result": {"status": "pass"}})
        with self.assertRaises(ValueError):
            restored.execute("run_method_checks", args)


if __name__ == "__main__":
    unittest.main()
