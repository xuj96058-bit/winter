"""Atomic model-inferred links, migration and lifecycle; no provider calls."""
from contextlib import closing
import hashlib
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
from early_winter.workbench.knowledge_chat import capture_source_snapshot, load_book_chat_message, save_book_chat_message


class SemanticGraphTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "semantic.db"
        self.store = KnowledgeStore(self.path)
        self.graph = KnowledgeGraph(self.store)
        self.notes, self.sources = [], []
        with patch.object(memory, "utc_now", return_value="2020-01-01T00:00:00Z"):
            for index, text in enumerate(("僅在下行走勢出現的形態有效。", "趨勢反轉訊號必須有前段跌勢。", "一朵花開放了。")):
                source = self.store.import_source(f"source{index}.txt", text.encode())
                self.sources.append(source["id"])
                self.notes.append(self.store.source_detail(source["id"])["memories"][0])

    def read(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        return db

    def item(self, left=0, right=1, **updates):
        a, b = self.notes[left], self.notes[right]
        result = dict(from_id=a["id"], to_id=b["id"], from_revision=a["revision"], to_revision=b["revision"],
                      kind="supports", reason="兩段文字表達相同的走勢前提。", from_quote=a["text"], to_quote=b["text"],
                      conditions="只依提供的原文判斷，尚未實驗驗證。", confidence=.92)
        result.update(updates)
        return result

    def expected(self):
        return [dict(id=note["id"], revision=note["revision"], source_ids=note["source_ids"],
                     text_hash=hashlib.sha256(note["text"].encode()).hexdigest()) for note in self.notes]

    def save(self, items=None, **kwargs):
        return self.graph.add_inferred_relations(items if items is not None else [self.item()],
            provider="deepseek", model="deepseek-test", source_ids=self.sources, **kwargs)

    def fingerprint(self):
        with closing(self.read()) as db:
            return graph_fingerprint(db, self.sources)

    def test_inferred_links_have_provenance_complete_scope_and_time(self):
        before = self.fingerprint()
        with patch.object(memory, "utc_now", return_value="2020-03-01T00:00:00Z"):
            edge = self.save(expected_memories=self.expected())[0]
        self.assertEqual(edge["status"], "inferred")
        self.assertEqual(edge["origin"], "agent")
        self.assertIsNone(edge["confirmed_at"])
        self.assertEqual(edge["inference"]["provider"], "deepseek")
        self.assertEqual(edge["inference"]["prompt_version"], "semantic-relations-v1")
        self.assertNotEqual(before, self.fingerprint())
        with closing(self.read()) as db:
            self.assertEqual(scoped_relations(db, self.sources)[0]["id"], edge["id"])
            self.assertEqual(scoped_relations(db, self.sources[:1]), [])
            self.assertEqual(scoped_relations(db, self.sources, as_of="2020-02-01T00:00:00Z"), [])
        accepted = self.graph.confirm_relation(edge["id"])
        self.assertEqual(accepted["status"], "confirmed")
        self.assertTrue(accepted["confirmed_at"])
        self.assertEqual(accepted["inference"], edge["inference"])

    def test_confidence_is_candidate_policy_and_review_only_is_honored(self):
        before = self.fingerprint()
        self.assertEqual(self.save([self.item(confidence=.49)]), [])
        candidate = self.save([self.item(confidence=.7)])[0]
        self.assertEqual(candidate["status"], "candidate")
        self.assertEqual(before, self.fingerprint())
        self.assertEqual(self.save()[0]["status"], "candidate")  # rerun cannot silently approve
        other = self.save([self.item(0, 2)], auto_link=False)[0]
        self.assertEqual(other["status"], "candidate")
        self.assertEqual(before, self.fingerprint())

    def test_all_results_validate_before_any_edge_is_saved(self):
        with self.assertRaisesRegex(ValueError, "引文"):
            self.save([self.item(), self.item(0, 2, to_quote="invented quote")])
        self.assertEqual(self.graph.list_relations(), [])
        for update in ({"kind": "supersedes"}, {"confidence": True}, {"confidence": float("nan")},
                       {"confidence": 1.1}, {"from_revision": 99}, {"conditions": ""}, {"to_id": True}):
            with self.subTest(update=update), self.assertRaises(ValueError):
                self.save([self.item(**update)])
        with self.assertRaisesRegex(ValueError, "欄位"):
            self.save([dict(self.item(), injected_field="not allowed")])
        self.assertEqual(self.graph.list_relations(), [])

    def test_every_input_is_fenced_including_unused_memory_and_empty_output(self):
        expected = self.expected()
        self.store.update_memory(self.notes[2]["id"], "後來改寫的內容。")
        for rows in ([], [self.item()]):
            with self.subTest(rows=rows), self.assertRaisesRegex(ValueError, "修改|變更"):
                self.save(rows, expected_memories=expected)
        self.assertEqual(self.graph.list_relations(), [])

    def test_snapshot_hash_and_complete_sources_are_checked(self):
        expected = self.expected()
        with closing(self.read()) as db, db:
            db.execute("UPDATE notes SET raw=raw || 'direct change' WHERE id=?", (self.notes[2]["id"],))
        with self.assertRaisesRegex(ValueError, "變更"):
            self.save([], expected_memories=expected)
        expected = self.expected()[:2]
        expected[0]["source_ids"] = []
        with self.assertRaisesRegex(ValueError, "變更"):
            self.save(expected_memories=expected)
        with self.assertRaisesRegex(ValueError, "未提供"):
            self.save(expected_memories=self.expected()[:1])

    def test_existing_human_decisions_and_tombstones_survive_model_reruns(self):
        human = self.graph.add_relation(self.notes[0]["id"], self.notes[1]["id"], "supports", "使用者理由", status="candidate")
        self.assertEqual(self.save()[0]["reason"], "使用者理由")
        self.assertEqual(self.save()[0]["origin"], "user")
        self.graph.remove_relation(human["id"])
        self.assertEqual(self.save(), [])
        self.store.update_memory(self.notes[1]["id"], "修訂：趨勢反轉訊號必須有前段跌勢。")
        self.notes[1] = self.store.memory_detail(self.notes[1]["id"])["memory"]
        self.assertEqual(self.save()[0]["status"], "inferred")

    def test_symmetric_endpoints_canonicalize_quotes_and_duplicate_results(self):
        reverse = self.item(1, 0, kind="contradicts")
        edges = self.save([reverse, self.item(kind="contradicts")])
        self.assertEqual(len(edges), 1)
        edge = edges[0]
        self.assertEqual(edge["from_id"], self.notes[0]["id"])
        self.assertEqual(edge["inference"]["from_quote"], self.notes[0]["text"])
        self.assertEqual(edge["inference"]["to_quote"], self.notes[1]["text"])

    def test_revision_invalidation_scrubs_model_metadata(self):
        edge = self.save()[0]
        self.store.update_memory(self.notes[0]["id"], "更新的知識內容。")
        self.assertEqual(self.graph.list_relations(), [])
        inactive = self.graph.list_relations(include_inactive=True)[0]
        self.assertEqual(inactive["status"], "invalidated")
        self.assertEqual(inactive["inference"], {})
        self.assertEqual(inactive["reason"], "")
        with closing(self.read()) as db:
            self.assertEqual(db.execute("SELECT inference_json FROM knowledge_relations WHERE id=?", (edge["id"],)).fetchone()[0], "{}")

    def test_deletion_scrubs_quotes_conditions_and_saved_chat(self):
        edge = self.save()[0]
        snapshot = capture_source_snapshot(self.store, self.sources)
        reference = save_book_chat_message(self.store, snapshot, "回答包含模型推論")
        self.graph.remove_relation(edge["id"])
        self.assertEqual(load_book_chat_message(self.store, reference["run_id"])["status"], "stale")
        with closing(self.read()) as db:
            row = db.execute("SELECT * FROM knowledge_relations WHERE id=?", (edge["id"],)).fetchone()
            self.assertEqual(row["reason"], "")
            self.assertEqual(row["inference_json"], "{}")
        # Inactive/candidate metadata is also scrubbed when an endpoint is deleted.
        candidate = self.save([self.item(0, 2, confidence=.7)])[0]
        self.store.delete_memory(self.notes[2]["id"])
        with closing(self.read()) as db:
            row = db.execute("SELECT * FROM knowledge_relations WHERE id=?", (candidate["id"],)).fetchone()
            self.assertEqual((row["status"], row["reason"], row["inference_json"]), ("deleted", "", "{}"))

    def test_graph_fence_rejects_late_analysis_even_with_no_edges(self):
        before = self.fingerprint()
        self.graph.add_relation(self.notes[0]["id"], self.notes[1]["id"], "related", "new manual edge")
        with self.assertRaisesRegex(ValueError, "關係已變更"):
            self.save([], expected_fingerprint=before)

    def test_migration_keeps_ids_sources_and_prior_snapshots_with_foreign_keys(self):
        old = self.graph.add_relation(self.notes[0]["id"], self.notes[1]["id"], "supports", "legacy relation")
        before = self.fingerprint()
        # Reconstruct the published v1 relation table, including its CHECKs.
        with closing(self.read()) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            links = db.execute("SELECT * FROM knowledge_relation_sources").fetchall()
            row = db.execute("SELECT * FROM knowledge_relations").fetchone()
            columns = [key for key in row.keys() if key != "inference_json"]
            db.execute("DROP TABLE knowledge_relation_sources")
            db.execute("DROP TABLE knowledge_relations")
            db.execute("""CREATE TABLE knowledge_relations (
                id INTEGER PRIMARY KEY,from_id INTEGER NOT NULL REFERENCES notes(id),to_id INTEGER NOT NULL REFERENCES notes(id),
                from_revision INTEGER NOT NULL,to_revision INTEGER NOT NULL,kind TEXT NOT NULL,reason TEXT NOT NULL,
                origin TEXT NOT NULL CHECK(origin IN ('user','keyword')),
                status TEXT NOT NULL CHECK(status IN ('candidate','confirmed','invalidated','deleted')),
                known_at TEXT NOT NULL,confirmed_at TEXT,updated_at TEXT NOT NULL)""")
            db.execute(f"INSERT INTO knowledge_relations VALUES({','.join('?' for _ in columns)})", [row[key] for key in columns])
            db.execute("""CREATE TABLE knowledge_relation_sources (
                relation_id INTEGER NOT NULL REFERENCES knowledge_relations(id),
                source_id TEXT NOT NULL REFERENCES knowledge_sources(id),PRIMARY KEY(relation_id,source_id))""")
            db.executemany("INSERT INTO knowledge_relation_sources VALUES(?,?)", links)
        self.store = KnowledgeStore(self.path)
        self.graph = KnowledgeGraph(self.store)
        self.assertEqual(self.graph.list_relations()[0]["id"], old["id"])
        self.assertEqual(self.graph.list_relations()[0]["source_ids"], sorted(self.sources[:2]))
        self.assertEqual(self.fingerprint(), before)
        self.assertEqual(self.save([self.item(0, 2)])[0]["status"], "inferred")
        KnowledgeStore(self.path)
        with closing(self.read()) as db:
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(db.execute("SELECT count(*) FROM knowledge_relations").fetchone()[0], 2)


if __name__ == "__main__":
    unittest.main()
