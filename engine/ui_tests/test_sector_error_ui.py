"""Research preflight failures remain actionable without storing credentials."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "modules/news")]
from streamlit.testing.v1 import AppTest
from early_winter.workbench.sector_ui import _record_run_failure


def page():
    from early_winter.workbench.sector_ui import render_sector_opportunities
    render_sector_opportunities("openai", "gpt-6.1-sol", "offline-test-value", True)


class SectorErrorUITests(unittest.TestCase):
    def test_oversize_preflight_explains_cause_and_does_not_retry_on_rerun(self):
        with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
            folder = Path(temp)
            (folder / "knowledge.db").touch()
            for patcher in (
                patch.dict(os.environ, {"EARLY_WINTER_SECTOR_DB": str(folder / "sector.db"),
                    "EARLY_WINTER_KNOWLEDGE_DB": str(folder / "knowledge.db")}),
                patch("early_winter.workbench.sector_ui.ROOT", folder),
                patch("early_winter_news.paths.data_dir", return_value=folder),
                patch("early_winter.news_evidence.get_news_provider_status",
                    return_value={"yahoo": {"available": True}, "search": {"available": False}}),
                patch("early_winter.investment_agent_model.ResponsesInvestmentAgentModel", return_value=object()),
                patch("early_winter.yahoo_mcp.get_yahoo_mcp_status", return_value={"available": True}),
                patch("early_winter.investment_data.fetch_investment_prices", return_value=({}, {})),
                patch("early_winter.sector_pricing.record_matured_reviews", return_value=0),
                patch("requests.sessions.Session.request", side_effect=AssertionError("No HTTP")),
                patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("No HTTP")),
            ):
                stack.enter_context(patcher)
            dispatch = stack.enter_context(patch("early_winter.investment_agent.run_investment_research",
                side_effect=ValueError("required_investment_context_exceeds_budget")))
            app = AppTest.from_function(page, default_timeout=20)
            app.session_state["sector_view"] = "啟動研究"
            app.run()
            dispatch.assert_not_called()
            app.button(key="sector_run").click().run()
            self.assertFalse(app.exception, [e.message for e in app.exception])
            message = app.error[0].value
            self.assertIn("資料容量上限", message)
            self.assertIn("尚未送出研究模型請求", message)
            self.assertIn("不會自動重送", message)
            receipts = list((folder / "investment_agent_runs").glob("*/error.json"))
            self.assertEqual(len(receipts), 1)
            receipt = json.loads(receipts[0].read_text(encoding="utf-8"))
            self.assertEqual(receipt["error_code"], "required_investment_context_exceeds_budget")
            self.assertEqual(receipt["stage"], "research")
            self.assertEqual(receipt["budget"]["requests"], 0)
            self.assertTrue(receipt["frames"])
            app.run()
            self.assertEqual(dispatch.call_count, 1)

    def test_unrecognized_error_text_and_locals_are_never_saved(self):
        with tempfile.TemporaryDirectory() as temp:
            secret = "synthetic-sensitive-provider-response"
            try:
                raise ValueError(secret)
            except ValueError as error:
                message = _record_run_failure(Path(temp), error, stage="research")
            saved = (Path(temp) / "error.json").read_text(encoding="utf-8")
            self.assertNotIn(secret, message + saved)
            self.assertEqual(json.loads(saved)["error_code"], "unexpected_error")


if __name__ == "__main__":
    unittest.main()
