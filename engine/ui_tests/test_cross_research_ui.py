"""Headless research workflow interaction, using isolated local stores only."""
import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "tests"), str(ROOT / "modules/news")]
from streamlit.testing.v1 import AppTest
from early_winter.research_store import ResearchStore
from early_winter.research_workflow import register_case
from test_research_workflow import evidence, draft, model_spec


def research_app(db_path):
    from early_winter.workbench.cross_research import render_cross_research
    render_cross_research(db_path)


class CrossResearchUITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.path = self.directory / "research.db"
        for patcher in (
            patch.dict(os.environ, {"EARLY_WINTER_RESEARCH_DB": str(self.path), "EARLY_WINTER_KNOWLEDGE_DB": str(self.directory / "absent-knowledge.db")}),
            patch("dotenv.load_dotenv", return_value=False),
            patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("No network")),
            patch("requests.sessions.Session.request", side_effect=AssertionError("No network")),
            patch("early_winter_news.event_ui.analyze_event", side_effect=AssertionError("No model call")),
            patch("early_winter.workbench.chat.complete_chat", side_effect=AssertionError("No model call")),
            patch("early_winter.workbench.cross_research.read_saved_news", return_value=[]),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def text(app):
        return "\n".join(str(item.value) for kind in ("text", "caption", "info", "warning", "success", "error", "markdown") for item in app.get(kind))

    def app(self, seed=None):
        entry = self.directory / "research_test_app.py"
        entry.write_text("from early_winter.workbench.cross_research import render_cross_research\n"
                         + "render_cross_research(" + repr(str(self.path)) + ")\n", encoding="utf-8")
        app = AppTest.from_file(str(entry), default_timeout=15)
        if seed is not None:
            app.session_state["cr_seed_ai_infrastructure"] = seed
        app.run()
        self.assertFalse(app.exception)
        return app

    def seed_sources(self):
        with ResearchStore(self.path) as store:
            store.add_source(evidence())
            store.add_source(evidence("s2", text="Delivery capacity is constrained by customer acceptance."))

    def test_empty_workspace_renders_both_industries_and_saved_view(self):
        app = self.app()
        self.assertIn("請先加入", self.text(app))
        app.segmented_control(key="cr_sector").set_value("consumer_retail").run()
        self.assertFalse(app.exception)
        app.segmented_control(key="cr_view").set_value("版本與覆盤").run()
        self.assertFalse(app.exception)
        self.assertIn("尚未保存研究卡", self.text(app))

    def test_evidence_form_saves_exact_text_and_url(self):
        app = self.app()
        app.segmented_control(key="cr_view").set_value("證據與圖片").run()
        app.text_input(key="cr_source_title").set_value("Synthetic evidence")
        app.text_input(key="cr_source_url").set_value("https://example.org/disclosure")
        app.text_input(key="cr_source_published").set_value("2024-01-20T12:00:00Z")
        app.text_input(key="cr_source_entities").set_value("EXAMPLE")
        app.text_area(key="cr_source_text").set_value("Demand increased while delivery capacity remained constrained.")
        app.form_submit_button[0].click().run()
        self.assertFalse(app.exception)
        self.assertIn("來源已保存", self.text(app))
        with ResearchStore(self.path) as store:
            sources = store.list_sources()
        self.assertEqual(len(sources), 1)
        self.assertEqual(sources[0]["url"], "https://example.org/disclosure")
        self.assertEqual(sources[0]["text"], "Demand increased while delivery capacity remained constrained.")
        self.assertEqual(sources[0]["entities"], ["EXAMPLE"])

    def test_scan_candidate_is_visible_and_can_populate_draft(self):
        self.seed_sources()
        app = self.app()
        app.button(key="cr_scan").click().run()
        self.assertFalse(app.exception)
        self.assertIn("AI需求與交付容量", self.text(app))
        app.button(key="cr_take_ai_infrastructure_0").click().run()
        self.assertFalse(app.exception)
        source_widgets = [w for w in app.multiselect if w.label == "本次證據"]
        self.assertEqual(set(source_widgets[0].value), {"s1", "s2"})
        title_widgets = [w for w in app.text_input if w.label == "研究題目"]
        self.assertIn("AI需求與交付容量", title_widgets[0].value)

    def test_valid_draft_preview_and_save_keep_ledger_when_book_missing(self):
        self.seed_sources()
        seed = draft()
        seed.pop("id")
        seed["model"] = {"spec": model_spec()}
        app = self.app(seed)
        app.button(key="cr_draft_new_ai_infrastructure_calculate").click().run()
        self.assertFalse(app.exception)
        self.assertFalse(app.error)
        self.assertTrue(any(item.label == "情境收入（美元）" and item.value == "108" for item in app.metric))
        app.button(key="cr_draft_new_ai_infrastructure_save").click().run()
        self.assertFalse(app.exception)
        self.assertIn("已鎖定版本 1", self.text(app))
        self.assertIn("書籍同步尚未完成", self.text(app))
        with ResearchStore(self.path) as store:
            self.assertEqual(len(store.list_cases()), 1)
            self.assertEqual(store.list_cases()[0]["model"]["result"]["base"]["revenue"], 108)

    def test_saved_fixture_view_can_append_pending_review(self):
        self.seed_sources()
        with ResearchStore(self.path) as store:
            saved = register_case(store, draft())
        app = self.app()
        app.segmented_control(key="cr_view").set_value("版本與覆盤").run()
        self.assertFalse(app.exception)
        self.assertIn("歷史重播／開發案例", self.text(app))
        self.assertIn(saved["hypothesis"], self.text(app))
        key = f"cr_review_{saved['id']}_v{saved['version']}"
        app.text_input(key=key + "_asof").set_value("2024-03-01T12:00:00Z")
        app.button(key=key + "_save").click().run()
        self.assertFalse(app.exception)
        self.assertFalse(app.error)
        with ResearchStore(self.path) as store:
            reviews = store.list_reviews(saved["id"], 1)
        self.assertEqual(len(reviews), 1)
        self.assertEqual(reviews[0]["evaluation"]["verdict"], "pending")
        self.assertEqual(reviews[0]["status"], "provisional")

    def test_observation_widgets_do_not_carry_values_across_cases_or_versions(self):
        self.seed_sources()
        with ResearchStore(self.path) as store:
            register_case(store, draft())
            register_case(store, draft(hypothesis="A second version with a new interpretation."))
            register_case(store, draft(id="second-case", title="Another company"))
        app = self.app()
        app.segmented_control(key="cr_view").set_value("版本與覆盤").run()
        app.selectbox(key="cr_saved_case").set_value("example-case").run()
        app.selectbox(key="cr_saved_version_example-case").set_value(1).run()
        first_key = "cr_review_example-case_v1"
        app.checkbox(key=first_key + "_available_0").check().run()
        app.number_input(key=first_key + "_value_0").set_value(777)
        app.text_area(key=first_key + "_quote_0").set_value("Only version one had this observation.")
        app.text_area(key=first_key + "_lesson").set_value("Version one lesson")
        app.run()
        app.selectbox(key="cr_saved_version_example-case").set_value(2).run()
        second_key = "cr_review_example-case_v2"
        self.assertFalse(app.checkbox(key=second_key + "_available_0").value)
        self.assertEqual(app.text_area(key=second_key + "_lesson").value, "")
        app.checkbox(key=second_key + "_available_0").check().run()
        self.assertEqual(app.number_input(key=second_key + "_value_0").value, 0)
        self.assertEqual(app.text_area(key=second_key + "_quote_0").value, "")
        app.selectbox(key="cr_saved_case").set_value("second-case").run()
        other_key = "cr_review_second-case_v1"
        app.checkbox(key=other_key + "_available_0").check().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.number_input(key=other_key + "_value_0").value, 0)
        self.assertEqual(app.text_area(key=other_key + "_quote_0").value, "")
        self.assertEqual(app.text_area(key=other_key + "_lesson").value, "")

    def test_saved_historical_template_keeps_mode_and_can_append_version(self):
        self.seed_sources()
        with ResearchStore(self.path) as store:
            saved = register_case(store, draft())
        app = self.app()
        app.segmented_control(key="cr_view").set_value("版本與覆盤").run()
        app.segmented_control(key="cr_saved_action").set_value("追加版本").run()
        mode_widget = next(w for w in app.selectbox if w.label == "記錄用途")
        key = mode_widget.key.removesuffix("_mode")
        self.assertEqual(app.selectbox(key=key + "_mode").value, "historical_replay")
        self.assertEqual(app.text_input(key=key + "_asof").value, saved["as_of"])
        app.text_area(key=key + "_hypothesis").set_value("A narrower documented hypothesis.")
        app.button(key=key + "_save").click().run()
        self.assertFalse(app.exception)
        self.assertFalse(app.error)
        with ResearchStore(self.path) as store:
            latest = store.get_case(saved["id"])
            self.assertEqual(latest["version"], 2)
            self.assertEqual(latest["mode"], "historical_replay")
            self.assertEqual(store.get_case(saved["id"], 1), saved)


if __name__ == "__main__":
    unittest.main()
