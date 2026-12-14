"""Headless tests for the assistant homepage, saved results and owner settings."""
import os
from io import BytesIO
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "engine/winter_app.py"
sys.path[:0] = [str(APP.parent / sub) for sub in ("src", "vendor/ndxbots/src", "modules/news", ".")]
from streamlit.testing.v1 import AppTest
from winter_agents import chat_ui


class AssistantWorkspaceTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"WINTER_TEST_ROOT": str(folder),
                                                   "EARLY_WINTER_KNOWLEDGE_DB": str(folder/"knowledge.db"),
                                                   "EARLY_WINTER_WORKBENCH_DB": str(folder/"workbench.db")}))
        self.enterContext(patch("dotenv.load_dotenv", return_value=False))
        self.enterContext(patch("early_winter.workbench.settings.connection_values", return_value=("openai","gpt-6.2-sol","",True,False)))
        self.enterContext(patch("early_winter.workbench.providers.provider_environment_key", return_value=None))
        self.enterContext(patch("winter_agents.vibe_decay_watch_ui.watch_tick"))
        self.enterContext(patch("winter_agents.a1.list_editions", return_value=[]))
        self.enterContext(patch("winter_agents.research_budget.task_limit", return_value=1.25))
        ref = dict(id="doc-one", title="Semiconductor outlook", department="research", usage="cited",
                   locator="Section 2", page=7, version="rev-original", excerpt="Capacity utilization improved.")
        self.artifact = dict(type="report", summary="Research conclusion", department_references=[ref])
        self.jobs = [dict(id=i, conversation_id="c", question=q, as_of="2026-12-01", created_at="2026-12-01",
                          status="completed", result={"a1":dict(self.artifact, id=i)}) 
                     for i,q in (("new","Latest question"),("old","Original question"))]
        self.requests = []
        self.archive = dict(id="archive-id", title="Saved QQQ", department="策略開發部", kind="股票池研究",
                            revision="v4", as_of="2026-12-01", summary="Archived answer", detail={"period":"6m"})
        self.enterContext(patch.object(chat_ui, "_api", side_effect=self.api))

    def api(self, path, payload=None, **kwargs):
        if path == "/api/v1/conversations" and payload:
            return {"id":"new-chat"}
        if path == "/api/v1/conversations":
            return [{"id":"c","title":"Sector review"}]
        if path == "/api/v1/jobs":
            self.requests.append(payload)
            return {"id":"next"}
        if path == "/api/v1/research/archives":
            return [self.archive]
        if path == "/api/v1/research/archives/archive-id":
            return self.archive
        if path.endswith("/jobs"):
            return self.jobs
        return []

    def test_home_results_saved_version_and_followup(self):
        app = AppTest.from_file(str(APP), default_timeout=30)
        app.query_params["view"] = "assistant"
        app.run()
        self.assertFalse(app.exception)
        self.assertEqual(app.title[0].value, "助手")
        self.assertTrue(app.chat_input(key="winter_a5_prompt"))
        app.button(key="workspace-destination-研究成果").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.title[0].value, "研究成果")
        app.selectbox(key="winter_result_job").set_value("old").run()
        self.assertFalse(app.exception)
        self.assertIn("Semiconductor outlook", [el.value for el in app.text])
        self.assertTrue(any("第 7 頁" in el.value and "rev-original" in el.value for el in app.text))
        self.assertTrue(any("投資分析部" in el.value and "結果引用" in el.value for el in app.caption))
        app.button(key="winter_result_continue").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.query_params["conversation"], "c")
        app.chat_input(key="winter_a5_prompt").set_value("換成三年").run()
        self.assertFalse(app.exception)
        self.assertEqual(self.requests[-1]["options"]["continue_result_id"], "old")
        self.assertTrue(self.requests[-1]["options"]["autonomous_research"])
        self.assertFalse(self.requests[-1]["options"]["allow_paid"])
        self.assertEqual(self.requests[-1]["conversation_id"], "c")

    def test_standalone_archive_followup(self):
        app = AppTest.from_file(str(APP), default_timeout=30)
        app.query_params["view"] = "results"
        app.run()
        app.segmented_control(key="winter_results_mode").set_value("archive").run()
        self.assertFalse(app.exception)
        self.assertEqual(app.subheader[0].value, "Saved QQQ")
        app.button(key="winter_archive_continue").click().run()
        app.chat_input(key="winter_a5_prompt").set_value("比較成本").run()
        self.assertFalse(app.exception)
        self.assertEqual(self.requests[-1]["options"]["continue_archive_id"], "archive-id")

    def test_attachment_enters_only_its_own_topic_and_can_be_downloaded(self):
        from early_winter import task_documents
        file = BytesIO(b"Profit grew to 19 million.")
        file.name = "results.txt"
        submission = SimpleNamespace(text="摘要這份附件", files=[file])
        app = AppTest.from_file(str(APP), default_timeout=30)
        app.query_params["conversation"] = "c"
        with patch("streamlit.chat_input", side_effect=[submission, None]):
            app.run()
        self.assertFalse(app.exception)
        self.assertEqual(self.requests[-1]["conversation_id"], "c")
        self.assertEqual(self.requests[-1]["question"], "摘要這份附件")
        self.assertNotIn("19 million", str(self.requests[-1]))
        store = Path(os.environ["EARLY_WINTER_KNOWLEDGE_DB"])
        self.assertFalse(store.exists())
        refs = task_documents.search(store, "c", "摘要這份附件")
        self.assertEqual(refs[0]["excerpt"], "Profit grew to 19 million.")
        self.assertFalse(task_documents.search(store, "other", "摘要這份附件"))
        self.assertIn("results.txt", [w.label for w in app.get("download_button")])

    def test_settings_show_budget_and_broker_without_submitting(self):
        with patch("early_winter.workbench.settings.render_research_settings"), patch("winter_agents.research_budget.set_task_limit") as save:
            app = AppTest.from_file(str(APP), default_timeout=30)
            app.query_params["view"] = "settings"
            app.run()
            self.assertFalse(app.exception)
            self.assertEqual(app.title[0].value, "設定")
            self.assertIn(1.25, [item.value for item in app.number_input])
            app.number_input[0].set_value(0.75)
            next(b for b in app.button if b.label == "儲存研究預算").click().run()
            save.assert_called_once_with(0.75)
            app.selectbox(key="winter_settings_category").set_value("accounts").run()
            self.assertFalse(app.exception)
            self.assertTrue(app.text_input(key="ndx_host"))
            self.assertFalse(self.requests)

    def test_access_default_and_explicit_private_exception(self):
        from early_winter.department_access import get_access
        from memory_training.knowledge_store import KnowledgeStore
        path = Path(os.environ["EARLY_WINTER_KNOWLEDGE_DB"])
        source = KnowledgeStore(path).import_source("notes.txt", b"Owner notes")
        with patch("early_winter.workbench.settings.render_research_settings"):
            app = AppTest.from_file(str(APP), default_timeout=30)
            app.query_params["view"] = "settings"
            app.run()
            app.selectbox(key="winter_settings_category").set_value("access").run()
            scope = app.radio(key="winter_access_scope_" + str(source["id"]))
            self.assertEqual(scope.value, "departments")
            scope.set_value("private").run()
            app.button(key="winter_save_access").click().run()
            self.assertFalse(app.exception)
            self.assertEqual(get_access(path, source["id"])["scope"], "private")

    def test_calculation_inputs_and_numbers_are_readable(self):
        artifact = dict(type="department_analysis", detail={"tail_risk": {"var_95": 0.017}},
                        inputs={"weights": {"XLK": 0.6, "XLV": 0.4}})
        app = AppTest.from_string("from winter_agents.result_sources_ui import show_calculation\n"
                                  + f"show_calculation({artifact!r})").run()
        self.assertFalse(app.exception)
        self.assertEqual(app.dataframe[0].value.iloc[0].tolist(), ["tail_risk · var_95", "0.017"])
        self.assertIn("XLK", str(app.json[0].value))

    def test_report_download_is_bound_to_visible_revision(self):
        report = {"title":"Revised outlook", "id":"report-test", "revision":"v-id",
                  "detail":{"markdown":"Selected text", "version":2}}
        receipt = dict(type="report_command", action="export", archive_id=report["id"], revision_id="v-id",
                       conversation_id="c", export_format="md")
        code = "from winter_agents.result_sources_ui import show_report_action\n" + f"show_report_action({receipt!r}, 'pinned')"
        with patch("winter_agents.assistant_report_edits.visible_revision", return_value=report):
            app = AppTest.from_string(code).run()
            self.assertFalse(app.exception)
            self.assertTrue(app.get("download_button"))
            self.assertIn("Selected text", [el.value for el in app.markdown])
        with patch("winter_agents.assistant_report_edits.visible_revision", return_value=None):
            app.run()
            self.assertFalse(app.get("download_button"))

    def test_background_and_cited_labels_differ_and_unsafe_url_is_not_opened(self):
        ref = dict(self.artifact["department_references"][0], usage="context", department="strategy", url="file:///private")
        app = AppTest.from_string("from winter_agents.result_sources_ui import show_department_sources\n"
                                  + f"show_department_sources({{'department_references': [{ref!r}]}}, 'test')").run()
        self.assertFalse(app.exception)
        self.assertIn("策略開發部 · 查閱背景", [el.value for el in app.caption])
        self.assertFalse(app.get("link_button"))
