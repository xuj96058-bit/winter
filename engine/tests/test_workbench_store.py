"""Persistence, isolation, deletion and input validation for local notes/chat."""
from pathlib import Path
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
import sqlite3
import tempfile
from threading import Barrier
import unittest

from early_winter.workbench.store import WorkbenchStore


class WorkbenchStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / ".local/workbench.sqlite3"
        self.store = WorkbenchStore(self.path)

    def test_annotations_persist_without_changing_other_experiments(self):
        self.store.save_annotation("runs/a", True, ["因子", "因子", "風控"], "待驗證", "待驗證")
        self.store.save_annotation("runs/b", False, "對照，基準", "已封存", "另一份")
        fresh = WorkbenchStore(self.path)
        note = fresh.get_annotation("runs/a")
        self.assertEqual(note["tags"], ["因子", "風控"])
        self.assertTrue(note["favorite"])
        self.assertEqual(note["note"], "待驗證")
        self.assertEqual(fresh.get_annotation("runs/b")["tags"], ["對照", "基準"])
        self.assertEqual(fresh.get_annotation("runs/missing")["status"], "未整理")

    def test_chat_round_trip_and_snapshot_metadata(self):
        with self.store as store:
            chat = store.create_chat("回撤原因", "runs/a")
            store.add_message(chat, "user", "為甚麼回撤？")
            store.add_message(chat, "assistant", "待驗證的解釋", "deepseek", "example-model", '{"source":"runs/a/summary.json"}')
        fresh = WorkbenchStore(self.path)
        self.assertEqual(fresh.list_chats()[0]["message_count"], 2)
        messages = fresh.get_messages(chat)
        self.assertEqual([m["role"] for m in messages], ["user", "assistant"])
        self.assertEqual(messages[1]["provider"], "deepseek")
        self.assertEqual(messages[1]["context"], '{"source":"runs/a/summary.json"}')
        self.assertEqual(fresh.get_messages(chat, limit=1)[0]["role"], "assistant")

    def test_rename_and_delete_only_selected_chat_cascade_messages(self):
        first, second = self.store.create_chat(), self.store.create_chat()
        self.store.add_message(first, "user", "a")
        self.store.add_message(second, "user", "b")
        self.store.rename_chat(first, "新標題")
        self.assertEqual(next(c for c in self.store.list_chats() if c["id"] == first)["title"], "新標題")
        self.store.delete_chat(first)
        self.assertEqual(self.store.get_messages(first), [])
        self.assertEqual(len(self.store.get_messages(second)), 1)
        self.assertEqual(len(self.store.list_chats()), 1)

    def test_uploads_survive_restart_and_are_isolated_to_each_chat(self):
        chat = self.store.create_chat(upload_source_ids=["first", "second", "first"])
        other = self.store.create_chat()
        reopened = WorkbenchStore(self.path)
        self.assertEqual(reopened.get_chat_uploads(chat), ["first", "second"])
        self.assertEqual(reopened.get_chat_uploads(other), [])
        reopened.remove_chat_upload(chat, "first")
        self.assertEqual(self.store.get_chat_uploads(chat), ["second"])
        self.store.add_chat_uploads(other, ["second"])
        self.store.delete_chat(chat)
        self.assertEqual(reopened.get_chat_uploads(chat), [])
        self.assertEqual(reopened.get_chat_uploads(other), ["second"])

    def test_concurrent_uploads_fill_the_last_slot_once_and_prune_deleted_sources(self):
        seeds = [str(n) for n in range(7)]
        chat = self.store.create_chat(upload_source_ids=seeds)
        gate = Barrier(2)

        def attach(source):
            gate.wait(timeout=5)
            try:
                self.store.add_chat_uploads(chat, [source])
            except ValueError:
                return False
            return True

        with ThreadPoolExecutor(max_workers=2) as workers:
            self.assertCountEqual(workers.map(attach, ["eight", "nine"]), [True, False])
        current = self.store.get_chat_uploads(chat)
        self.assertEqual(current[:7], seeds)
        self.assertEqual(len(current), 8)
        live = [*current[1:], "replacement"]
        self.assertEqual(self.store.add_chat_uploads(chat, ["replacement"], eligible_source_ids=lambda: live), live)
        with self.assertRaises(ValueError):
            self.store.add_chat_uploads(chat, ["removed"], eligible_source_ids=lambda: live)
        self.assertEqual(self.store.get_chat_uploads(chat), live)

    def test_invalid_write_rolls_back_and_schema_has_no_key_field(self):
        chat = self.store.create_chat()
        for args in ((chat, "system", "bad"), ("missing", "user", "bad"), (chat, "user", "")):
            with self.assertRaises(ValueError):
                self.store.add_message(*args)
        with self.assertRaises(ValueError):
            self.store.save_annotation("runs/a", status="unsupported")
        self.assertEqual(self.store.get_messages(chat), [])
        with closing(sqlite3.connect(self.path)) as connection:
            for table in ("annotations", "chats", "messages"):
                columns = [row[1] for row in connection.execute(f"PRAGMA table_info({table})")]
                self.assertFalse(any("api_key" in c or "credential" in c for c in columns))


if __name__ == "__main__":
    unittest.main()
