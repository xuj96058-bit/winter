"""News controls reach the scan only on click; rendering never performs lookup."""
from contextlib import ExitStack
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/"src"),str(ROOT/"modules/news")]
from streamlit.testing.v1 import AppTest


def page():
    from early_winter.workbench.sector_ui import render_sector_opportunities
    render_sector_opportunities("openai","gpt-6.1-sol","offline-test-value",True)


class SectorLiveNewsUITests(unittest.TestCase):
    def test_yahoo_connection_enables_question_led_research_only_on_submit(self):
        with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
            folder = Path(temp)
            (folder / "knowledge.db").touch()
            result = {"status": "completed", "answer": {"summary": "本輪首選半導體設備", "scope": "美股", "horizon": "1–6 個月",
                "no_opportunity_reason": "", "recommendations": [{"rank": 1, "direction": "半導體設備", "instrument": "TEST",
                    "action": "wait", "reason": "盈利改善", "comparison": "優於替代方向", "key_evidence": ["Y1"],
                    "counterargument": "估值偏高", "invalidation": "盈利下修", "entry_condition": "估值回到指定範圍", "review_at": "2026-12-01"}]},
                "sources": [{"id": "Y1", "title": "Test Yahoo headline", "url": "https://example.com/news",
                    "published_at": "2026-11-15T00:00:00Z", "available_at": "2026-11-15T01:00:00Z"}]}
            for patcher in (
                patch.dict(os.environ, {"EARLY_WINTER_SECTOR_DB": str(folder / "sector.db"),
                    "EARLY_WINTER_KNOWLEDGE_DB": str(folder / "knowledge.db")}),
                patch("early_winter.workbench.sector_ui.ROOT", folder),
                patch("early_winter.yahoo_mcp.get_yahoo_mcp_status", return_value={"available": True}),
                patch("early_winter.news_evidence.search_research_news", side_effect=AssertionError("No lookup on render")),
                patch("early_winter.investment_agent_model.ResponsesInvestmentAgentModel", return_value=object()),
                patch("early_winter.investment_agent.load_public_result", return_value=result),
                patch("requests.sessions.Session.request", side_effect=AssertionError("No HTTP")),
                patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("No HTTP")),
            ):
                stack.enter_context(patcher)
            dispatch = stack.enter_context(patch("early_winter.investment_agent.run_investment_research", return_value=result))
            app = AppTest.from_function(page, default_timeout=20).run()
            self.assertFalse(app.exception, [e.message for e in app.exception])
            self.assertFalse(app.button(key="sector_run").disabled)
            dispatch.assert_not_called()
            self.assertEqual(len(app.text_input), 0)
            app.text_area(key="sector_agent_question").set_value("半導體最近有哪些投資機會？")
            app.button(key="sector_run").click().run()
            self.assertFalse(app.exception, [e.message for e in app.exception])
            self.assertEqual(dispatch.call_args.args[0], "半導體最近有哪些投資機會？")
            self.assertNotIn("news_symbols", dispatch.call_args.kwargs)
            self.assertEqual(app.session_state["sector_agent_last_run"]["sources"][0]["id"], "Y1")
            self.assertEqual(len(app.get("link_button")), 1)
            app.run()
            self.assertEqual(dispatch.call_count, 1)


def credential_pages():
    import streamlit as st
    from early_winter.workbench.news_controls import render_news_search_credential
    selected=st.segmented_control("頁面",["sector","chat","task"],default="sector",key="credential_page")
    keys={"sector":"sector_news_search_key","chat":"chat_news_search_key","task":"research_task_search_key"}
    effective=render_news_search_credential("openai","synthetic-openai-never-use-for-search",widget_key=keys[selected],environment_key=lambda _: "")
    st.session_state["observed_effective_key"]=effective


class SharedNewsCredentialUITests(unittest.TestCase):
    def test_masked_key_survives_page_widget_cleanup_and_can_be_cleared(self):
        with patch("urllib.request.OpenerDirector.open",side_effect=AssertionError("No HTTP")),patch("requests.sessions.Session.request",side_effect=AssertionError("No HTTP")):
            app=AppTest.from_function(credential_pages,default_timeout=15).run()
            self.assertEqual(app.session_state["observed_effective_key"],"")
            app.text_input(key="sector_news_search_key").set_value("synthetic-shared-session-secret").run()
            for page_name,key in (("chat","chat_news_search_key"),("task","research_task_search_key"),("sector","sector_news_search_key")):
                app.segmented_control(key="credential_page").set_value(page_name).run()
                self.assertFalse(app.exception,[e.message for e in app.exception])
                self.assertEqual(app.text_input(key=key).value,"synthetic-shared-session-secret")
                self.assertEqual(app.session_state["observed_effective_key"],"synthetic-shared-session-secret")
            app.text_input(key="sector_news_search_key").set_value("").run()
            app.segmented_control(key="credential_page").set_value("task").run()
            self.assertEqual(app.text_input(key="research_task_search_key").value,"")
            self.assertEqual(app.session_state["observed_effective_key"],"")


if __name__=="__main__":
    unittest.main()
