"""Verify shared-page searches and previously rendered downloads after withdrawal."""
import unittest
from unittest.mock import patch

from ui_tests import test_knowledge_ui as fixtures


def render_search(path, scope):
    from early_winter.workbench.document_search_ui import show_pdf_search
    show_pdf_search(path, scope=scope)


@unittest.skipUnless(fixtures.HAS_UI, "Optional Streamlit dependency is not installed")
class SharedDocumentSearchTests(unittest.TestCase):
    setUp = fixtures.KnowledgeUITests.setUp

    def test_three_departments_stop_returning_withdrawn_page(self):
        import streamlit as st

        source = self.store.import_source("orchid.pdf", fixtures._two_page_pdf())
        doc_id = self.store.shared_pdf(source["id"])
        sessions = []
        with patch.object(st, "download_button", wraps=st.download_button) as downloads:
            for scope in ("實時新聞", "投資分析", "策略版本"):
                app = fixtures.AppTest.from_function(render_search, args=(str(self.db), scope)).run()
                query = app.text_input(key=f"ew_pdf_query_{scope}")
                self.assertEqual(query.label, "查共享文件")
                query.set_value("Orchid").run()
                self.assertFalse(app.exception)
                self.assertIn("orchid.pdf · 第 2 頁", [text.value for text in app.text])
                download = downloads.call_args
                self.assertEqual(download.kwargs["key"], f"ew_pdf_hit_{scope}_{doc_id}_2")
                original_page = download.args[1]
                self.assertTrue(original_page().startswith(b"%PDF-"))
                sessions.append((app, original_page))

        self.store.delete_source(source["id"])
        for app, original_page in sessions:
            with self.assertRaises(ValueError):
                original_page()
            app.session_state["lang"] = "English"
            app.run()
            self.assertFalse(app.exception)
            self.assertEqual(app.text_input[0].label, "Search shared documents")
            self.assertEqual(app.text_input[0].value, "Orchid")
            self.assertFalse(app.get("download_button"))
            self.assertFalse(app.text)
            self.assertTrue(app.info)
