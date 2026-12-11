"""Whole-book controls only start model work after explicit user actions."""
from copy import deepcopy
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))
from memory_training.knowledge_store import KnowledgeStore

HAS_UI = importlib.util.find_spec("streamlit") is not None
if HAS_UI:
    from streamlit.testing.v1 import AppTest


@unittest.skipUnless(HAS_UI, "Optional Streamlit dependency is not installed")
class BookLearningUITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="book-learning-ui-", dir=ROOT / "tests")
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name) / "knowledge.db"
        self.store = KnowledgeStore(self.db)
        self.source = self.store.import_source("book.txt", "第一段研究資料。".encode("utf-8"), "合成書籍")
        original = self.store.source_detail(self.source["id"])["memories"][0]
        self.second = self.store.add_memory(self.source["id"], "第二段使用者補充。")
        self.store.add_derived_memory("尚待驗證的衍生研究假設。", parent_memory_ids=[original["id"]])
        ticket = self.store.begin_memory_learning(original["id"])
        self.store.complete_memory_learning(ticket, {"summary": "合成理解", "conditions": "研究用途",
            "limitations": "尚待驗證", "research_use": "實驗設計", "source_quote": "第一段研究資料。"})
        self.job = None
        self.get = self.start_patch(patch("early_winter.workbench.book_learning.get_learning", side_effect=lambda *_: deepcopy(self.job)))
        self.start = self.start_patch(patch("early_winter.workbench.book_learning.start_learning", side_effect=self.start_job))
        self.stop = self.start_patch(patch("early_winter.workbench.book_learning.stop_learning", side_effect=self.stop_job))
        self.resume = self.start_patch(patch("early_winter.workbench.book_learning.resume_learning", side_effect=self.resume_job))
        self.network = self.start_patch(patch("early_winter.workbench.chat._post_json", side_effect=AssertionError("No API calls allowed in UI tests")))

    def start_patch(self, patcher):
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def status(self, state="running", include_derived=False):
        return {"job_id": "learning-job", "source_id": self.source["id"], "status": state, "phase": "memories",
                "source_status": "ready", "provider": "openai", "model": "synthetic-model", "include_derived": include_derived,
                "total_count": 2, "ready_count": 1, "pending_count": 1, "initial_pending_count": 1,
                "completed_count": 0, "current_memory_id": self.second["id"], "calls_reserved": 0,
                "calls_completed": 0, "calls_failed": 0, "remaining_calls": 17, "max_calls": 17,
                "usage": {}, "error": None, "can_resume": state in {"paused", "failed", "interrupted", "cancelled"},
                "can_stop": state == "running"}

    def start_job(self, *args, **kwargs):
        self.job = self.status(include_derived=kwargs.get("include_derived", False))
        return deepcopy(self.job)

    def stop_job(self, *args):
        self.job.update(status="paused", can_stop=False, can_resume=True)
        return deepcopy(self.job)

    def resume_job(self, *args, **kwargs):
        self.job.update(status="running", can_stop=True, can_resume=False)
        if "max_calls" in kwargs:
            self.job["max_calls"] = kwargs["max_calls"]
            self.job["remaining_calls"] = kwargs["max_calls"] - self.job["calls_reserved"]
        return deepcopy(self.job)

    def app(self, ready=True):
        script = f'''
import sys
sys.path.insert(0, {str(ROOT)!r})
sys.path.insert(0, {str(ROOT / "src")!r})
import streamlit as st
from memory_training.knowledge_store import KnowledgeStore
from early_winter.workbench.book_learning_ui import show_learning_panel
store = KnowledgeStore({str(self.db)!r})
show_learning_panel(store, {self.source['id']!r}, ("openai", "synthetic-model", {"synthetic-ui-key" if ready else ""!r}, {ready!r}), key_prefix="test-learning")
'''
        app = AppTest.from_string(script, default_timeout=15)
        app.run()
        self.clean(app)
        return app

    def key(self, suffix):
        return f"test-learning-{self.source['id']}-{suffix}"

    def clean(self, app):
        self.assertFalse(app.exception, [row.message for row in app.exception])
        self.assertFalse(app.error, [row.value for row in app.error])
        self.network.assert_not_called()

    def text(self, app):
        return "\n".join(str(row.value) for group in (app.markdown, app.caption, app.info, app.success, app.warning) for row in group)

    def test_render_and_refresh_only_read_status_and_show_original_coverage(self):
        app = self.app(ready=False)
        self.assertEqual({row.label: row.value for row in app.metric}["原始記憶理解"], "1／2")
        self.assertFalse(app.checkbox(key=self.key("include-derived")).value)
        self.assertTrue(app.button(key=self.key("start")).disabled)
        app.button(key=self.key("refresh")).click().run()
        self.clean(app)
        self.start.assert_not_called()
        self.resume.assert_not_called()

    def test_start_is_one_explicit_action_and_key_is_not_persisted(self):
        app = self.app()
        self.start.assert_not_called()
        app.button(key=self.key("start")).click().run()
        self.clean(app)
        self.assertEqual(self.start.call_count, 1)
        self.assertFalse(self.start.call_args.kwargs["include_derived"])
        self.assertTrue(app.button(key=self.key("start")).disabled)
        self.assertFalse(app.button(key=self.key("stop")).disabled)
        app.run()
        self.clean(app)
        self.assertEqual(self.start.call_count, 1)
        self.assertNotIn(b"synthetic-ui-key", self.db.read_bytes())

    def test_stop_and_resume_are_explicit_and_keep_one_job(self):
        self.job = self.status()
        app = self.app()
        app.button(key=self.key("stop")).click().run()
        self.clean(app)
        self.stop.assert_called_once()
        self.assertFalse(app.button(key=self.key("resume")).disabled)
        app.button(key=self.key("resume")).click().run()
        self.clean(app)
        self.resume.assert_called_once()
        self.assertEqual(self.resume.call_args.args[1], "learning-job")
        self.start.assert_not_called()

    def test_scope_opt_in_and_exhausted_budget_need_explicit_action(self):
        app = self.app()
        app.checkbox(key=self.key("include-derived")).check().run()
        self.assertEqual({row.label: row.value for row in app.metric}["本次範圍待更新"], "2")
        app.button(key=self.key("start")).click().run()
        self.assertTrue(self.start.call_args.kwargs["include_derived"])
        self.job.update(status="failed", can_resume=False, can_stop=False, remaining_calls=0, calls_reserved=17,
                        error="已達請求上限，請明確設定新上限。")
        app.run()
        self.clean(app)
        self.assertTrue(app.button(key=self.key("resume")).disabled)
        self.resume.assert_not_called()
        app.button(key=self.key("extend")).click().run()
        self.clean(app)
        self.assertGreater(self.resume.call_args.kwargs["max_calls"], 17)

    def test_summary_phase_and_orphan_status_are_visible_without_api(self):
        self.job = self.status("interrupted")
        self.job.update(phase="summary", completed_count=1, current_memory_id=None,
                        usage={"prompt_tokens": 100, "completion_tokens": 30, "total_tokens": 130})
        app = self.app()
        self.assertIn("整合書籍摘要", self.text(app))
        self.assertIn("程序已停止", self.text(app))
        self.assertIn("合計 130 tokens", self.text(app))
        self.start.assert_not_called()
        self.resume.assert_not_called()

    def test_deleted_source_has_no_start_resume_or_stale_title(self):
        self.store.delete_source(self.source["id"])
        self.job = self.status("cancelled")
        self.job.update(source_status="deleted", can_resume=False, can_stop=False)
        app = self.app()
        self.assertIn("來源已刪除", self.text(app))
        self.assertNotIn("合成書籍", self.text(app))
        self.assertFalse(any(button.label in {"開始整本學習", "繼續整本學習"} for button in app.button))
        self.start.assert_not_called()
        self.resume.assert_not_called()


if __name__ == "__main__":
    unittest.main()
