"""The real workbench entrypoint routes both sectors to the isolated ledger."""
from contextlib import ExitStack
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
from test_research_workflow import evidence, draft


class CrossResearchShellTests(unittest.TestCase):
    def test_real_entrypoint_routes_saved_ai_and_retail_without_api_or_live_database(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as temporary, ExitStack() as stack:
            folder = Path(temporary)
            path = folder / "research.db"
            with ResearchStore(path) as store:
                store.add_source(evidence())
                store.add_source(evidence("s2", text="Delivery capacity is constrained by customer acceptance."))
                first = register_case(store, draft())
                register_case(store, draft(id="second-ai", title="Second AI case", hypothesis="Second AI hypothesis."))
                store.add_source(evidence("retail", sector="consumer_retail", text="Retail comparable sales and inventory changed."))
                retail = register_case(store, draft(id="retail-case", title="Retail case", sector="consumer_retail",
                    source_ids=["retail"], model={}, hypothesis="Retail hypothesis with preserved source."))
            for patcher in (
                patch.dict(os.environ, {"EARLY_WINTER_RESEARCH_DB": str(path),
                    "EARLY_WINTER_KNOWLEDGE_DB": str(folder / "knowledge.db"),
                    "EARLY_WINTER_WORKBENCH_DB": str(folder / "workbench.db"), "PYTHON_DOTENV_DISABLED": "1"}),
                patch("dotenv.load_dotenv", return_value=False),
                patch("early_winter.workbench.providers.provider_environment_key", return_value=""),
                patch("early_winter.workbench.data.list_experiments", return_value=[]),
                patch("early_winter.workbench.chat.complete_chat", side_effect=AssertionError("No model call")),
                patch("early_winter_news.event_ui.analyze_event", side_effect=AssertionError("No model call")),
                patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("No network")),
                patch("requests.sessions.Session.request", side_effect=AssertionError("No network")),
            ):
                stack.enter_context(patcher)
            app = AppTest.from_file(str(ROOT / "workbench_app.py"), default_timeout=30)
            app.session_state["workspace"] = "跨新聞研究"
            app.run()
            self.assertFalse(app.exception, [e.message for e in app.exception])
            self.assertFalse(app.error)
            self.assertIn("跨新聞研究", app.segmented_control(key="ew_leaf").options)
            self.assertEqual(app.session_state["workspace"], "跨新聞研究")
            self.assertTrue(any("跨新聞線索" in c.value for c in app.caption))
            app.segmented_control(key="cr_view").set_value("版本與覆盤").run()
            self.assertFalse(app.exception)
            self.assertEqual(len(app.selectbox(key="cr_saved_case").options), 2)
            app.selectbox(key="cr_saved_case").set_value(first["id"]).run()
            self.assertTrue(any(first["hypothesis"] == item.value for item in app.text))
            app.segmented_control(key="cr_sector").set_value("consumer_retail").run()
            self.assertFalse(app.exception)
            self.assertFalse(app.error)
            self.assertEqual(len(app.selectbox(key="cr_saved_case").options), 1)
            self.assertTrue(any(retail["hypothesis"] == item.value for item in app.text))
            self.assertEqual(app.session_state["workspace"], "跨新聞研究")
            with ResearchStore(path) as store:
                self.assertEqual(len(store.list_cases()), 3)
            self.assertFalse((folder / "knowledge.db").exists())


if __name__ == "__main__":
    unittest.main()
