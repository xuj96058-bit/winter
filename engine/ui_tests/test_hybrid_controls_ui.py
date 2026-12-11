"""User-visible retrieval choice, fallback, and source-revocation receipts."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]
from memory_training.knowledge_store import KnowledgeStore
from early_winter.research_knowledge import build_research_context, knowledge_receipt
from early_winter.workbench.knowledge_vectors import VectorUnavailable
from streamlit.testing.v1 import AppTest


def search_app(path, source_id):
    from memory_training.knowledge_store import KnowledgeStore
    from early_winter.workbench.rag_controls import retrieval_choice
    from early_winter.workbench.retrieval_preview import render_retrieval_preview
    mode = retrieval_choice("test_mode")
    render_retrieval_preview(KnowledgeStore(path), [source_id], retrieval_mode=mode)


def receipt_app(payload, path):
    from early_winter.workbench.rag_controls import research_receipt
    research_receipt(payload, knowledge_db_path=path)


def research_choices_app(path):
    import streamlit as st
    from early_winter.workbench.rag_controls import research_knowledge_choices
    st.session_state["chosen_research_options"] = research_knowledge_choices(path)


def research_scan_app(sources):
    from early_winter.workbench.cross_research import _leads

    class FixtureStore:
        def list_sources(self, **kwargs):
            return sources

    _leads(FixtureStore(), "ai_infrastructure", knowledge_options={"retrieval_mode": "hybrid"})


def research_methods_app():
    import streamlit as st
    from early_winter.research_methods import select_method_plan
    from early_winter.workbench.analyst_research import method_results

    sources = [{"id": "synthetic-report", "title": "Synthetic inspection report",
                "text": "A facility awaits inspection.", "sector": "ai_infrastructure",
                "published_at": "2025-01-01T00:00:00+00:00",
                "available_at": "2025-01-01T00:00:00+00:00"}]
    plan = select_method_plan(sources, "ai_infrastructure", "2025-02-01T00:00:00+00:00",
                              retrieval_mode="hybrid")
    st.session_state["shown_method_plan"] = plan
    method_results({"plan": plan, "result": {}})


class HybridControlsUITests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "knowledge.db"
        self.knowledge = KnowledgeStore(self.path)
        self.source = self.knowledge.import_source("example.txt",
            "檢查盈利品質時，應將經營現金流與報告利潤按相同期間比較。".encode(), "測試方法")
        self.note = self.knowledge.source_detail(self.source["id"])["memories"][0]

    def test_bm25_choice_survives_disabling_knowledge_context(self):
        app = AppTest.from_function(research_choices_app, args=(str(self.path),), default_timeout=15).run()
        self.assertFalse(app.exception)
        app.segmented_control(key="cr_retrieval_mode").set_value("bm25").run()
        self.assertFalse(app.exception)
        app.checkbox(key="cr_use_knowledge").uncheck().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state["chosen_research_options"], {"retrieval_mode": "bm25"})

    def test_bm25_choice_survives_clearing_knowledge_sources(self):
        app = AppTest.from_function(research_choices_app, args=(str(self.path),), default_timeout=15).run()
        self.assertFalse(app.exception)
        app.segmented_control(key="cr_retrieval_mode").set_value("bm25").run()
        self.assertFalse(app.exception)
        app.multiselect(key="cr_knowledge_sources").set_value([]).run()
        self.assertFalse(app.exception)
        self.assertTrue(app.checkbox(key="cr_use_knowledge").value)
        self.assertEqual(app.session_state["chosen_research_options"], {"retrieval_mode": "bm25"})

    def test_cross_news_fallback_is_visible_without_knowledge_or_candidates(self):
        for rules in (False, True):
            with self.subTest(rule_candidates=rules):
                sources = [{"id": sid, "title": "Synthetic report", "text": text,
                            "sector": "ai_infrastructure", "published_at": "2025-01-01T00:00:00+00:00",
                            "available_at": "2025-01-01T00:00:00+00:00", "url": "https://example.test/" + sid,
                            "origin_id": sid, "entities": ["SYNTHETIC"] if rules else [], "drivers": []}
                           for sid, text in (("one", "Demand orders increased." if rules else "A facility awaits inspection."),
                                             ("two", "Delivery capacity is constrained." if rules else "Another facility awaits review."))]
                with patch("early_winter.workbench.cross_research._compose"), patch(
                        "early_winter.workbench.knowledge_vectors.vector_search", side_effect=VectorUnavailable("index_busy")):
                    app = AppTest.from_function(research_scan_app, args=(sources,), default_timeout=15).run()
                    self.assertFalse(app.exception)
                    app.button(key="cr_scan").click().run()
                    self.assertFalse(app.exception)
                    self.assertTrue(any("改用關鍵詞" in item.value for item in app.info))
                    self.assertEqual(bool(app.session_state["cr_candidates_ai_infrastructure"]), rules)
                    self.assertEqual(app.session_state["cr_scan_diagnostics_ai_infrastructure"]["fallback_reason"], "index_busy")

    def test_method_fallback_is_visible_without_knowledge_context(self):
        with patch("early_winter.workbench.knowledge_vectors.vector_search",
                   side_effect=VectorUnavailable("index_busy")):
            app = AppTest.from_function(research_methods_app, default_timeout=15).run()
            self.assertFalse(app.exception)
            plan = app.session_state["shown_method_plan"]
            self.assertFalse(plan["knowledge_retrieval"])
            self.assertEqual(plan["retrieval_diagnostics"]["effective_mode"], "bm25")
            self.assertEqual(plan["retrieval_diagnostics"]["fallback_reason"], "index_busy")
            self.assertTrue(any("改用關鍵詞" in item.value for item in app.info))

    def test_hybrid_failure_is_visible_and_bm25_choice_still_returns_original(self):
        with patch("early_winter.workbench.knowledge_vectors.vector_search",
                   side_effect=VectorUnavailable("index_locked")):
            app = AppTest.from_function(search_app, args=(str(self.path), self.source["id"]), default_timeout=15).run()
            app.segmented_control(key="test_mode").set_value("hybrid").run()
            app.text_input(key="chat_retrieval_question").set_value("盈利品質與現金流").run()
            app.button(key="chat_retrieval_preview").click().run()
            self.assertFalse(app.exception)
            self.assertTrue(any("改用關鍵詞" in item.value for item in app.info))
            self.assertTrue(any("相同期間" in item.value for item in app.text))
            app.segmented_control(key="test_mode").set_value("bm25").run()
            app.button(key="chat_retrieval_preview").click().run()
            self.assertFalse(app.exception)
            self.assertFalse(any("改用關鍵詞" in item.value for item in app.info))

    def test_saved_receipt_discloses_revocation_after_source_edit(self):
        context = build_research_context("盈利品質與現金流", as_of="2099-01-01T00:00:00Z",
            knowledge_store=self.knowledge, knowledge_source_ids=[self.source["id"]], retrieval_mode="bm25")
        payload = {"knowledge_retrieval": knowledge_receipt(context)}
        app = AppTest.from_function(receipt_app, args=(payload, str(self.path)), default_timeout=15).run()
        self.assertFalse(app.exception)
        self.assertTrue(any("仍然有效" in item.value for item in app.caption))
        self.knowledge.update_memory(self.note["id"], "修改後的方法內容", expected_revision=self.note["revision"])
        app.run()
        self.assertFalse(app.exception)
        self.assertTrue(any("來源已變更" in item.value for item in app.warning))


if __name__ == "__main__":
    unittest.main()
