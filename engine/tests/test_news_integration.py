"""Unified news routing, private storage and report-to-knowledge regression tests."""
from __future__ import annotations

from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "modules/news")]

from early_winter.workbench.news import NEWS_PAGES, export_report_to_knowledge
from early_winter_news.research_store import ResearchConflictError, ResearchStore
from memory_training.knowledge_store import KnowledgeStore


def news_page(page):
    from early_winter.workbench.news import consume_news_navigation, render_news
    import streamlit as st
    if target := consume_news_navigation():
        page = target
    st.session_state["test_active_news_page"] = page
    render_news(page, "deepseek", "deepseek-v4-pro", "", False)


class NewsIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.reports = self.folder / "reports.db"
        self.knowledge = self.folder / "knowledge.db"
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch("early_winter_news.research_store.DEFAULT_DB_PATH", self.reports))
        self.stack.enter_context(patch.dict(os.environ, {"EARLY_WINTER_KNOWLEDGE_DB": str(self.knowledge),
                                                        "PYTHON_DOTENV_DISABLED": "1"}))
        self.network = self.stack.enter_context(patch(
            "requests.sessions.Session.request", side_effect=AssertionError("Unexpected network")))

    def create_report(self):
        with ResearchStore() as store:
            return store.create_report(
                topic="來源核對", title="測試研究報告", body="來源支持的研究判斷。[S1]",
                sources=[{"id": "S1", "title": "原始消息", "url": "https://example.org/source",
                          "text": "可追溯的來源快照"}],
                provider="synthetic", model="offline", as_of="2026-10-30",
                metadata={"review_status": "pending"},
            )

    def test_saved_report_imports_provenance_and_deduplicates_exact_revision(self):
        report = self.create_report()
        first = export_report_to_knowledge(report["id"], report["version"], self.knowledge)
        second = export_report_to_knowledge(report["id"], report["version"], self.knowledge)
        self.assertEqual(first["id"], second["id"])
        self.assertTrue(second["duplicate"])
        detail = KnowledgeStore(self.knowledge).source_detail(first["id"])
        text = "\n".join(row["text"] for row in detail["sections"])
        for expected in (report["id"], "保存版本：v1", report["body"], "https://example.org/source",
                         "可追溯的來源快照", "不是原始新聞"):
            self.assertIn(expected, text)
        self.network.assert_not_called()

    def test_bridge_refuses_stale_version_and_keeps_imported_snapshot_after_edit(self):
        report = self.create_report()
        old = export_report_to_knowledge(report["id"], report["version"], self.knowledge)
        with ResearchStore() as store:
            new = store.save_revision(report["id"], title="新標題", body="新研究判斷",
                                      expected_version=report["version"], note="test")
        with self.assertRaises(ResearchConflictError):
            export_report_to_knowledge(report["id"], report["version"], self.knowledge)
        imported = export_report_to_knowledge(report["id"], new["version"], self.knowledge)
        self.assertNotEqual(old["id"], imported["id"])
        old_text = "\n".join(row["text"] for row in KnowledgeStore(self.knowledge).source_detail(old["id"])["sections"])
        self.assertIn(report["body"], old_text)
        self.assertNotIn("新研究判斷", old_text)

    def test_news_storage_environment_covers_stores_service_and_sec_runtime(self):
        private = self.folder / "persistent-news"
        code = (
            "import json;from early_winter_news import news_store,research_store,chartbook,"
            "telegram_source,collector,sec_universe,news_service;"
            "from early_winter_news.paths import data_dir;"
            "print(json.dumps([str(p) for p in [news_store.DEFAULT_DB_PATH,research_store.DEFAULT_DB_PATH,"
            "chartbook.DEFAULT_CHART_DB,telegram_source.DEFAULT_DB_PATH,collector.EVENTS_FILE,"
            "sec_universe.DEFAULT_UNIVERSE,news_service.ServiceLock().path,data_dir()]]))"
        )
        environment = {**os.environ, "PYTHONPATH": str(ROOT / "modules/news"),
                       "NEWS_DATA_DIR": str(private), "PYTHON_DOTENV_DISABLED": "1"}
        result = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=environment,
                                capture_output=True, text=True, timeout=20, check=True)
        paths = json.loads(result.stdout)
        self.assertEqual(len(paths), 8)
        for value in paths:
            self.assertTrue(Path(value).is_relative_to(private), value)
        self.assertFalse(private.exists(), "Importing modules must not create data or connect")



if __name__ == "__main__":
    unittest.main()
