"""Isolation and source revocation with real SQLite/tools and offline model stubs."""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "modules/news")]
from memory_training.knowledge_store import KnowledgeStore
from early_winter.workbench import research_experiment_store as store
from early_winter.workbench import task_runner
from early_winter.workbench.task_store import TaskLedger
from early_winter.workbench.task_tools import ResearchTools


class ExperimentStoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=ROOT / "tests", prefix="experiment-store-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.knowledge = KnowledgeStore(self.root / "origin.db")
        self.source = self.knowledge.import_source("method.txt", b"Demand revenue evidence. Revenue 100. Gross profit 40.", "Method")
        self.other = self.knowledge.import_source("private.txt", b"UNSELECTED-PRIVATE-MARKER", "Private")
        self.note = self.knowledge.source_detail(self.source["id"])["memories"][0]
        self.asof = datetime.now(timezone.utc).isoformat()
        self.network = patch("socket.socket.connect", side_effect=AssertionError("network forbidden"))
        self.network.start()
        self.addCleanup(self.network.stop)

    def snapshot(self, **changes):
        return store.create_snapshot(self.root / "fixtures", self.knowledge, [self.source["id"]],
            **{**dict(as_of=self.asof, case_id="case1", objective="Research demand revenue."), **changes})

    def digest(self, path):
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()

    def test_snapshot_is_scoped_readonly_and_rollouts_are_independent(self):
        with closing(self.knowledge._open()) as db, db:
            db.execute("INSERT INTO runs(kind,body) VALUES('private','OLD-RUN-SECRET')")
            db.execute("INSERT INTO state(key,value) VALUES('api_key','SECRET-CREDENTIAL')")
            db.execute("UPDATE knowledge_memory_learning SET metadata=?,token=? WHERE note_id=?",
                       ('{"api_key":"LEARNING-SECRET"}', "PRIVATE-TOKEN", self.note["id"]))
        original_hash = self.digest(self.knowledge.path)
        manifest = self.snapshot()
        directory = Path(manifest["snapshot_dir"])
        self.assertEqual(manifest["snapshot_id"], manifest["fingerprint"])
        self.assertEqual(store.load_manifest(directory)["snapshot_id"], manifest["snapshot_id"])
        self.assertNotIn("snapshot_id", json.loads((directory / "manifest.json").read_text(encoding="utf-8")))
        all_bytes = b"".join(path.read_bytes() for path in directory.iterdir())
        for marker in (b"UNSELECTED-PRIVATE-MARKER", b"OLD-RUN-SECRET", b"SECRET-CREDENTIAL", b"LEARNING-SECRET", b"PRIVATE-TOKEN"):
            self.assertNotIn(marker, all_bytes)
        one, _ = store.clone_rollout(directory, self.root / "one")
        two, _ = store.clone_rollout(directory, self.root / "two")
        tools = ResearchTools(one, source_ids=manifest["source_ids"], as_of=self.asof, retrieval_mode="bm25")
        found = tools.execute("search_knowledge", {"query": "Demand revenue", "limit": 3})
        self.assertTrue(found["evidence"])
        self.assertNotIn("search_external_evidence", [d["name"] for d in tools.definitions()])
        one.update_memory(self.note["id"], "isolated change", expected_revision=1)
        self.assertIn("Revenue 100", two.memory_detail(self.note["id"])["memory"]["text"])
        self.assertEqual(original_hash, self.digest(self.knowledge.path))
        self.assertTrue(store.validate_origin(directory))

    def test_mixed_provenance_memories_do_not_leak_into_fixture(self):
        with closing(self.knowledge._open()) as db, db:
            db.execute("INSERT INTO knowledge_memory_sources VALUES(?,?)", (self.note["id"], self.other["id"]))
        manifest = self.snapshot()
        clone, _ = store.clone_rollout(manifest["snapshot_dir"], self.root / "rollout")
        self.assertEqual(clone.list_memories(), [])
        self.assertEqual([s["id"] for s in clone.list_sources()], [self.source["id"]])

    def test_news_projection_has_cutoff_and_excludes_connector_secrets(self):
        news = self.root / "news.db"
        with closing(sqlite3.connect(news)) as db, db:
            db.execute("CREATE TABLE articles (id TEXT PRIMARY KEY,metadata_json TEXT,canonical_url TEXT,first_seen TEXT,updated_at TEXT,published_sort TEXT)")
            for identifier, when in (("old", "2025-01-01T00:00:00+00:00"), ("future", "2099-01-01T00:00:00+00:00")):
                db.execute("INSERT INTO articles VALUES(?,?,?,?,?,?)", (identifier, json.dumps({"title": "Revenue", "content": identifier + " revenue 120",
                    "published_at": when, "content_scope": "full_text", "api_key": "NEWS-CONNECTOR-SECRET"}),
                    "https://example.org/" + identifier, when, when, when))
            db.execute("CREATE TABLE credentials (value TEXT)")
            db.execute("INSERT INTO credentials VALUES('NEWS-SECRET-TABLE')")
        original_hash = self.digest(news)
        manifest = self.snapshot(news_db_path=news)
        clone, copied = store.clone_rollout(manifest["snapshot_dir"], self.root / "rollout")
        self.assertEqual(original_hash, self.digest(news))
        raw = copied.read_bytes()
        for marker in (b"NEWS-CONNECTOR-SECRET", b"NEWS-SECRET-TABLE", b"future revenue"):
            self.assertNotIn(marker, raw)
        result = ResearchTools(clone, source_ids=manifest["source_ids"], as_of=self.asof,
            news_db_path=copied, retrieval_mode="bm25").execute("search_saved_news", {"query": "Revenue", "limit": 2})
        self.assertEqual(len(result["evidence"]), 1)
        with closing(sqlite3.connect(news)) as db, db:
            db.execute("DELETE FROM articles WHERE id='old'")
        self.assertFalse(store.validate_origin(manifest["snapshot_dir"]))

    def test_changed_deleted_missing_and_tampered_sources_fail_closed(self):
        manifest = self.snapshot()
        directory = manifest["snapshot_dir"]
        self.knowledge.update_memory(self.note["id"], "changed", expected_revision=1)
        self.assertFalse(store.validate_origin(directory))
        with self.assertRaises(ValueError):
            store.clone_rollout(directory, self.root / "revoked")
        self.assertFalse((self.root / "revoked").exists())
        fresh = self.snapshot(case_id="fresh", as_of=datetime.now(timezone.utc).isoformat())
        self.knowledge.delete_source(self.source["id"])
        self.assertFalse(store.validate_origin(fresh["snapshot_dir"]))
        self.knowledge.path.unlink()
        self.assertFalse(store.validate_origin(fresh["snapshot_dir"]))

    def test_snapshot_hash_and_exclusive_paths(self):
        manifest = self.snapshot()
        with self.assertRaises(FileExistsError):
            self.snapshot()
        for name in ("../escape", "a/b", "a\\b", ""):
            with self.assertRaises(ValueError):
                self.snapshot(case_id=name)
        store.clone_rollout(manifest["snapshot_dir"], self.root / "run")
        with self.assertRaises(FileExistsError):
            store.clone_rollout(manifest["snapshot_dir"], self.root / "run")
        with self.assertRaises(ValueError):
            store.clone_rollout(manifest["snapshot_dir"], Path(manifest["snapshot_dir"]) / "nested")
        with (Path(manifest["snapshot_dir"]) / "knowledge.sqlite3").open("ab") as handle:
            handle.write(b"tampering")
        self.assertFalse(store.validate_origin(manifest["snapshot_dir"]))

    def test_trace_has_full_actions_receipts_and_usage_without_protocol_secrets(self):
        manifest = self.snapshot()
        clone, news = store.clone_rollout(manifest["snapshot_dir"], self.root / "run")
        long_text = "Evidence explanation " * 600
        responses = iter([
            {"kind": "tool", "name": "search_knowledge", "arguments": {"query": "Demand revenue", "limit": 2}, "call_id": "find", "usage": {"input_tokens": 100, "output_tokens": 20}},
            {"kind": "tool", "name": "save_research_result", "arguments": {"title": "Research", "text": long_text + " [K1]", "citations": ["K1"], "gaps": ["Latest company figures missing"]}, "call_id": "save", "usage": {"input_tokens": 200, "output_tokens": 30}},
        ])
        result = task_runner.start_task(clone, manifest["objective"], provider_id="openai", model="gpt-6.1-sol",
            api_key="offline-placeholder", source_ids=manifest["source_ids"], as_of=self.asof,
            retrieval_mode="bm25", news_db_path=news, search_enabled=False,
            background=False, model_step=lambda *args: next(responses))
        self.assertEqual(result["status"], "completed", result)
        ledger = TaskLedger(clone)
        def add_protocol(row, body):
            body["messages"][1]["provider_state"] = {"encrypted_content": "OPAQUE-SECRET"}
            body["messages"][1]["continuation"] = "CONTINUATION-SECRET"
            body["result"]["gaps"].append("echo MY-SECRET-KEY")
        ledger.mutate(result["id"], add_protocol)
        trace = store.export_trace(clone, result["id"], secrets=("MY-SECRET-KEY",))
        encoded = json.dumps(trace)
        for secret in ("MY-SECRET-KEY", "OPAQUE-SECRET", "CONTINUATION-SECRET", "provider_state"):
            self.assertNotIn(secret, encoded)
        self.assertEqual(trace["deliverable"]["text"], long_text + " [K1]")
        self.assertEqual(trace["usage"], {"input_tokens": 300, "output_tokens": 50})
        self.assertEqual([a["action"] for a in trace["actions"]], ["search_knowledge", "save_research_result"])
        self.assertEqual(trace["actions"][1]["observations"][0]["status"], "saved")
        self.assertEqual(trace["citations"], ["K1"])
        self.assertFalse(trace["export_truncated"])
        self.assertEqual(trace["lineage"]["case_id"], "case1")
        self.knowledge.delete_source(self.source["id"])
        with self.assertRaises(ValueError):
            store.export_trace(clone, result["id"])

    def test_failed_trace_reports_failure_and_read_does_not_modify_database(self):
        manifest = self.snapshot()
        clone, _ = store.clone_rollout(manifest["snapshot_dir"], self.root / "run")
        def failed(*args):
            raise RuntimeError("offline simulated failure")
        result = task_runner.start_task(clone, manifest["objective"], provider_id="openai", model="gpt-6.1-sol",
            api_key="offline-placeholder", source_ids=manifest["source_ids"], as_of=self.asof,
            retrieval_mode="bm25", search_enabled=False, background=False, model_step=failed)
        before = self.digest(clone.path)
        trace = store.export_trace(clone, result["id"])
        self.assertEqual(trace["status"], "failed")
        self.assertEqual(trace["errors"]["code"], "model_error")
        self.assertTrue(trace["errors"]["uncertain_request"])
        self.assertIsNone(trace["deliverable"])
        self.assertEqual(before, self.digest(clone.path))

    def test_symlink_destination_is_rejected_if_supported(self):
        link = self.root / "link"
        try:
            link.symlink_to(self.root / "elsewhere", target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlink privileges unavailable")
        with self.assertRaises(ValueError):
            store.create_snapshot(link, self.knowledge, [self.source["id"]], as_of=self.asof, case_id="case", objective="test")


if __name__ == "__main__":
    unittest.main()
