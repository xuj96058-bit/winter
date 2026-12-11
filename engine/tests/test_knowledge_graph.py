"""Source-backed relation lifecycle and historical cutoff; no API/network use."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]
from memory_training import memory_agent as memory
from memory_training.knowledge_graph import KnowledgeGraph, graph_fingerprint, scoped_relations
from memory_training.knowledge_store import KnowledgeStore
from early_winter.workbench.knowledge_chat import (
    capture_source_snapshot, load_book_chat_message, save_book_chat_message)


class KnowledgeGraphTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.path = Path(self.temp.name) / "graph.db"
        self.store = KnowledgeStore(self.path)
        self.graph = KnowledgeGraph(self.store)
        with patch.object(memory, "utc_now", return_value="2020-01-01T00:00:00+00:00"):
            self.a, self.left = self.source("alpha.txt", "突破交易依賴成交量確認。 risk breakout alpha")
            self.b, self.right = self.source("beta.txt", "成交量不足時突破可能失敗。 risk breakout beta")
            self.c, self.third = self.source("gamma.txt", "完全獨立的天氣資訊。 weather forecast")
        self.sources = [self.a["id"], self.b["id"]]

    def tearDown(self):
        self.temp.cleanup()

    def source(self, name, text):
        source = self.store.import_source(name, text.encode(), title=name)
        return source, self.store.source_detail(source["id"])["memories"][0]

    def add(self, kind="related", **kwargs):
        return self.graph.add_relation(self.left["id"], self.right["id"], kind, "兩者討論突破條件。", **kwargs)

    def read(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        return db

    def save_chat(self, content="copied relation reasoning", *, sources=None, legacy=False):
        snapshot = capture_source_snapshot(self.store, sources if sources is not None else self.sources)
        if legacy:
            snapshot = {"version": 1, "sources": snapshot["sources"], "memories": snapshot["memories"]}
            encoded = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            snapshot["fingerprint"] = hashlib.sha256(encoded.encode()).hexdigest()
        return save_book_chat_message(self.store, snapshot, content)

    def test_relation_records_endpoint_versions_and_complete_scope(self):
        relation = self.add("supports")
        self.assertEqual(relation["status"], "confirmed")
        self.assertEqual((relation["from_revision"], relation["to_revision"]), (1, 1))
        self.assertEqual(set(relation["source_ids"]), set(self.sources))
        self.assertEqual(self.graph.list_relations(source_ids=[self.a["id"]]), [])
        self.assertEqual(self.graph.list_relations(source_ids=[]), [])
        self.assertEqual(self.graph.list_relations(source_ids=self.sources)[0]["id"], relation["id"])
        with closing(self.read()) as db:
            self.assertEqual(scoped_relations(db, [self.b["id"]]), [])
            self.assertEqual(len(scoped_relations(db, self.sources)), 1)
            with self.assertRaises(ValueError):
                scoped_relations(db, None)

    def test_symmetric_duplicates_are_one_record_and_not_silently_promoted(self):
        candidate = self.add(status="candidate", origin="keyword")
        duplicate = self.graph.add_relation(self.right["id"], self.left["id"], "related", "另一個理由")
        self.assertEqual(duplicate["id"], candidate["id"])
        self.assertEqual(duplicate["status"], "candidate")
        self.assertEqual(duplicate["reason"], candidate["reason"])
        contradiction = self.add("contradicts")
        reverse = self.graph.add_relation(self.right["id"], self.left["id"], "contradicts", "反方向同一關係")
        self.assertEqual(contradiction["id"], reverse["id"])
        self.assertEqual(len(self.graph.list_relations()), 2)

    def test_directed_relations_and_supersedes_cycle_checks(self):
        self.add("supports")
        self.graph.add_relation(self.right["id"], self.left["id"], "supports", "方向不同")
        self.assertEqual(len(self.graph.list_relations()), 2)
        self.add("supersedes")
        self.graph.add_relation(self.right["id"], self.third["id"], "supersedes", "新舊順序")
        with self.assertRaisesRegex(ValueError, "循環"):
            self.graph.add_relation(self.third["id"], self.left["id"], "supersedes", "形成循環")
        candidate = self.graph.add_relation(self.third["id"], self.left["id"], "supersedes", "待檢查循環", status="candidate")
        with self.assertRaisesRegex(ValueError, "循環"):
            self.graph.confirm_relation(candidate["id"])
        self.assertEqual(self.store.memory_detail(self.right["id"])["memory"]["status"], "active")

    def test_invalid_input_and_forged_provenance_rejected(self):
        for left, right, kind, reason in [
                (self.left["id"], self.left["id"], "related", "self"),
                (True, self.right["id"], "related", "bool"),
                (self.left["id"], self.right["id"], "derived_from", "fabricated"),
                (self.left["id"], self.right["id"], "related", " "),
                (self.left["id"], self.right["id"], "related", "x" * 2001)]:
            with self.assertRaises(ValueError):
                self.graph.add_relation(left, right, kind, reason)
        with self.assertRaises(ValueError):
            self.add(origin="untrusted arbitrary metadata")
        with self.assertRaises(ValueError):
            self.add(status="proven")
        with self.assertRaises(ValueError):
            self.add(origin="keyword")
        with self.assertRaises(ValueError):
            self.add("supports", status="candidate", origin="keyword")
        with self.assertRaises(ValueError):
            self.graph.list_relations(source_ids="not a source list")

    def test_known_and_confirmation_time_cannot_leak_into_earlier_snapshot(self):
        with patch.object(memory, "utc_now", return_value="2020-03-01T00:00:00+00:00"):
            candidate = self.add(status="candidate")
        self.assertEqual(self.graph.list_relations(as_of="2020-02-01T00:00:00Z"), [])
        with closing(self.read()) as db:
            self.assertEqual(scoped_relations(db, self.sources, as_of="2020-03-02T00:00:00Z"), [])
        with patch.object(memory, "utc_now", return_value="2020-04-01T00:00:00+00:00"):
            confirmed = self.graph.confirm_relation(candidate["id"])
        self.assertEqual(confirmed["known_at"], "2020-03-01T00:00:00+00:00")
        self.assertEqual(confirmed["confirmed_at"], "2020-04-01T00:00:00+00:00")
        with closing(self.read()) as db:
            self.assertEqual(scoped_relations(db, self.sources, as_of="2020-03-02T00:00:00Z"), [])
            self.assertEqual(len(scoped_relations(db, self.sources, as_of="2020-04-02T00:00:00Z")), 1)
        with self.assertRaises(ValueError):
            self.graph.list_relations(as_of="2020-04-02")

    def test_edit_invalidates_relation_and_late_confirmation_or_add(self):
        relation = self.add(status="candidate")
        self.store.update_memory(self.left["id"], "最新的突破研究內容。", expected_revision=1)
        self.assertEqual(self.graph.list_relations(), [])
        self.assertEqual(self.graph.list_relations(include_inactive=True)[0]["status"], "invalidated")
        with self.assertRaisesRegex(ValueError, "失效"):
            self.graph.confirm_relation(relation["id"])
        with self.assertRaisesRegex(ValueError, "修改"):
            self.add(expected_from_revision=1, expected_to_revision=1)
        fresh = self.add(expected_from_revision=2, expected_to_revision=1)
        self.assertNotEqual(relation["id"], fresh["id"])

    def test_endpoint_availability_is_checked_independently_of_edge_time(self):
        self.add()
        with closing(self.read()) as db, db:
            db.execute("INSERT INTO event_imports VALUES(?,?,?,?,?)", (
                "delayed-event", self.left["id"], "{}", "2020-01-01T00:00:00Z", "2099-01-01T00:00:00Z"))
        self.assertEqual(self.graph.list_relations(), [])
        self.assertEqual(len(self.graph.list_relations(as_of="2099-01-02T00:00:00Z")), 1)
        with self.assertRaisesRegex(ValueError, "可用時間"):
            self.add("supports")

    def test_source_delete_scrubs_confirmed_candidate_and_invalidated_reasons(self):
        secret = "sensitive-graph-reason-27182"
        first = self.graph.add_relation(self.left["id"], self.right["id"], "related", secret)
        self.graph.add_relation(self.left["id"], self.third["id"], "qualifies", secret, status="candidate")
        self.store.update_memory(self.left["id"], "edited")
        self.graph.add_relation(self.left["id"], self.right["id"], "contradicts", secret, status="candidate")
        self.store.delete_source(self.a["id"])
        self.assertEqual(self.graph.list_relations(), [])
        rows = self.graph.list_relations(include_inactive=True)
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(row["status"] == "deleted" and row["reason"] == "" for row in rows))
        with closing(self.read()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM knowledge_relations WHERE reason!=''").fetchone()[0], 0)
        self.assertNotIn(secret.encode(), self.path.read_bytes())
        with self.assertRaises(ValueError):
            self.graph.confirm_relation(first["id"])

    def test_delete_memory_scrubs_relations_without_deleting_other_endpoint(self):
        self.add()
        self.store.delete_memory(self.left["id"])
        self.assertEqual(self.graph.list_relations(include_inactive=True)[0]["reason"], "")
        self.assertEqual(self.store.memory_detail(self.right["id"])["memory"]["text"], self.right["text"])

    def test_existing_parent_links_are_readonly_scoped_and_invalidated_with_descendants(self):
        child = self.store.add_derived_memory("綜合兩份原文的假設", parent_memory_ids=[self.left["id"], self.right["id"]])
        rows = self.graph.list_relations(child["id"])
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(item["synthetic"] and item["kind"] == "derived_from" for item in rows))
        self.assertEqual(self.graph.list_relations(child["id"], source_ids=[self.a["id"]]), [])
        for method in (self.graph.remove_relation, self.graph.confirm_relation):
            with self.assertRaises(ValueError):
                method(rows[0]["id"])
        self.store.update_memory(self.left["id"], "原文已修訂")
        self.assertEqual(self.graph.list_relations(child["id"]), [])
        self.assertTrue(all(item["status"] == "invalidated" for item in self.graph.list_relations(child["id"], include_inactive=True)))

    def test_read_revalidates_endpoints_when_lifecycle_hook_is_missed(self):
        self.add()
        with closing(self.read()) as db, db:
            db.execute("UPDATE knowledge_memory_state SET revision=revision+1 WHERE note_id=?", (self.left["id"],))
        self.assertEqual(self.graph.list_relations(), [])
        fresh = self.add(expected_from_revision=2)
        self.assertEqual(fresh["from_revision"], 2)
        with closing(self.read()) as db, db:
            db.execute("UPDATE notes SET deleted_at=? WHERE id=?", (memory.utc_now(), self.left["id"]))
        self.assertEqual(self.graph.list_relations(), [])
        self.assertTrue(all(item["reason"] == "" for item in self.graph.list_relations(include_inactive=True)))

    def test_suggestions_are_readonly_related_and_require_complete_source_scope(self):
        before = self.path.read_bytes()
        self.assertEqual(self.graph.suggest_relations(self.left["id"], source_ids=[self.a["id"]]), [])
        rows = self.graph.suggest_relations(self.left["id"], source_ids=self.sources)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["to_id"], self.right["id"])
        self.assertEqual(rows[0]["kind"], "related")
        self.assertEqual(rows[0]["status"], "candidate")
        self.assertIn("尚未確認", rows[0]["reason"])
        self.assertTrue(rows[0]["shared_terms"])
        self.assertEqual(self.graph.list_relations(), [])
        self.assertEqual(before, self.path.read_bytes())
        self.add(status="candidate")
        self.assertEqual(self.graph.suggest_relations(self.left["id"], source_ids=self.sources), [])

    def test_fingerprints_change_on_confirmation_removal_and_edit(self):
        def fingerprint():
            with closing(self.read()) as db:
                return graph_fingerprint(db, self.sources)
        before = fingerprint()
        candidate = self.add(status="candidate")
        pending = fingerprint()
        self.assertEqual(before, pending)
        self.graph.confirm_relation(candidate["id"])
        accepted = fingerprint()
        self.assertNotEqual(pending, accepted)
        self.graph.remove_relation(candidate["id"])
        self.assertNotEqual(fingerprint(), accepted)
        self.assertEqual(self.graph.list_relations(include_inactive=True)[0]["reason"], "")
        self.add()
        accepted = fingerprint()
        self.store.update_memory(self.right["id"], "new content")
        self.assertNotEqual(fingerprint(), accepted)

    def test_relation_changes_scrub_managed_chat_copies_but_not_originals(self):
        relation = self.add()
        reference = self.save_chat()
        run_id = reference["run_id"]
        self.graph.remove_relation(relation["id"])
        with closing(self.read()) as db:
            body = db.execute("SELECT body FROM runs WHERE id=?", (run_id,)).fetchone()[0]
            self.assertNotIn("copied relation reasoning", body)
            self.assertIn("knowledge_relation_changed", body)
        self.assertEqual(self.store.memory_detail(self.left["id"])["memory"]["text"], self.left["text"])

    def test_candidates_preserve_valid_chat_snapshots_and_late_responses(self):
        reference = self.save_chat()
        candidate = self.add(status="candidate", origin="keyword")
        self.assertEqual(load_book_chat_message(self.store, reference["run_id"])["status"], "ready")
        late = save_book_chat_message(self.store, reference["snapshot"], "answer after candidate saved")
        self.graph.remove_relation(candidate["id"])
        self.assertEqual(load_book_chat_message(self.store, reference["run_id"])["status"], "ready")
        self.assertEqual(load_book_chat_message(self.store, late["run_id"])["status"], "ready")

    def test_graph_changes_preserve_api_research_policy_and_graph_free_chats(self):
        legacy = self.save_chat("legacy source-only chat", legacy=True)
        partial = self.save_chat("only selected source A", sources=[self.a["id"]])
        current = self.save_chat("current graph-aware chat")
        with closing(self.store._open()) as db, db:
            api_id = memory.log(db, "api", {"response": "independent source response", "source_ids": self.sources})
            research_id = memory.log(db, "improve", {"promoted": True, "source_ids": self.sources, "proposal": "independent policy"})
            memory.set_state(db, "raw_weight", .75)
            revision = memory.knowledge_revision(db)
        with closing(self.read()) as db:
            before = {row["id"]: row["body"] for row in db.execute("SELECT id,body FROM runs WHERE id IN (?,?)", (api_id, research_id))}
        candidate = self.add(status="candidate")
        self.assertEqual(load_book_chat_message(self.store, current["run_id"])["status"], "ready")
        self.graph.confirm_relation(candidate["id"])
        self.assertEqual(load_book_chat_message(self.store, current["run_id"])["status"], "stale")
        used = self.save_chat("accepted graph connection")
        self.graph.remove_relation(candidate["id"])
        self.assertEqual(load_book_chat_message(self.store, used["run_id"])["status"], "stale")
        self.assertEqual(load_book_chat_message(self.store, legacy["run_id"])["status"], "ready")
        self.assertEqual(load_book_chat_message(self.store, partial["run_id"])["status"], "ready")
        with closing(self.read()) as db:
            after = {row["id"]: row["body"] for row in db.execute("SELECT id,body FROM runs WHERE id IN (?,?)", (api_id, research_id))}
            self.assertEqual(before, after)
            self.assertEqual(memory.get_state(db, "raw_weight"), .75)
            self.assertEqual(memory.knowledge_revision(db), revision)

    def test_transaction_helpers_do_not_commit_and_time_does_not_forget(self):
        with patch.object(memory, "utc_now", return_value="2020-03-01T00:00:00+00:00"):
            relation = self.add()
        with closing(self.read()) as db:
            db.execute("BEGIN")
            db.execute("UPDATE knowledge_relations SET status='candidate' WHERE id=?", (relation["id"],))
            before = db.total_changes
            graph_fingerprint(db, self.sources)
            self.assertEqual(scoped_relations(db, self.sources), [])
            self.assertTrue(db.in_transaction)
            self.assertEqual(db.total_changes, before)
            db.rollback()
        self.assertEqual(self.graph.list_relations()[0]["status"], "confirmed")
        distant = self.graph.list_relations(as_of="2099-01-01T00:00:00Z")
        self.assertEqual(distant[0]["id"], relation["id"])
        self.assertEqual(self.store.memory_detail(self.left["id"])["memory"]["text"], self.left["text"])


if __name__ == "__main__":
    unittest.main()
