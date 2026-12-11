"""Question-led research shows decisions and sources, never internal traces."""
from contextlib import ExitStack
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
import tempfile
from types import ModuleType
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "modules/news")]
from streamlit.testing.v1 import AppTest
from early_winter.workbench.sector_ui import _public_agent_result


def page():
    from early_winter.workbench.sector_ui import render_sector_opportunities
    render_sector_opportunities("openai", "gpt-6.1-sol", "offline-test-value", True)


def fixture():
    return {"status": "completed", "answer": {
        "summary": "本輪首選電力設備，半導體列為次選。", "scope": "美股及 ETF", "horizon": "未來 1–6 個月",
        "no_opportunity_reason": "", "recommendations": [{"rank": 1, "direction": "電力設備", "instrument": "TEST",
            "action": "enter", "reason": "訂單改善與現金流支持判斷", "comparison": "相對估值較低",
            "key_evidence": ["source-1"], "counterargument": "需求增長可能放緩", "invalidation": "訂單連續兩季下降",
            "entry_condition": "當前條件已符合", "review_at": "2026-12-15", "skill_applications": "hidden-skill-detail"}],
        "method_applications": "hidden-method-detail"},
        "sources": [{"id": "source-1", "title": "Company results", "url": "https://example.com/results",
            "available_at": "2026-11-15T00:00:00Z", "text": "hidden-full-source"}],
        "tool_calls": [{"arguments": "hidden-tool-detail"}], "knowledge_receipts": [{"id": "hidden-memory-detail"}]}


class AgentUITests(unittest.TestCase):
    def environment(self, stack, folder, result=None):
        (folder / "knowledge.db").touch()
        stack.enter_context(patch.dict(os.environ, {"EARLY_WINTER_SECTOR_DB": str(folder / "sector.db"),
            "EARLY_WINTER_KNOWLEDGE_DB": str(folder / "knowledge.db")}))
        stack.enter_context(patch("early_winter.workbench.sector_ui.ROOT", folder))
        stack.enter_context(patch("early_winter.yahoo_mcp.get_yahoo_mcp_status", return_value={"available": True}))
        stack.enter_context(patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("No HTTP")))
        stack.enter_context(patch("requests.sessions.Session.request", side_effect=AssertionError("No HTTP")))
        core = ModuleType("early_winter.investment_agent")
        model = ModuleType("early_winter.investment_agent_model")

        def run(question, **kwargs):
            answer = deepcopy(result if result is not None else fixture())
            answer.update(question=question, completed_at="2026-11-15T00:00:00Z")
            (kwargs["records_dir"] / "result.json").write_text(json.dumps(answer), encoding="utf-8")
            return answer

        def load(path, **kwargs):
            return json.loads(Path(path).read_text(encoding="utf-8"))

        core.run_investment_research = Mock(side_effect=run)
        core.load_public_result = Mock(side_effect=load)
        model.ResponsesInvestmentAgentModel = Mock(return_value=object())
        stack.enter_context(patch.dict(sys.modules, {core.__name__: core, model.__name__: model}))
        return core, model

    def test_submit_is_question_led_and_rerender_does_not_resubmit_or_show_trace(self):
        with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
            folder = Path(temp)
            core, model = self.environment(stack, folder)
            app = AppTest.from_function(page, default_timeout=20).run()
            self.assertFalse(app.exception)
            self.assertEqual(app.segmented_control(key="sector_view").value, "啟動研究")
            self.assertFalse(app.button(key="sector_run").disabled)
            self.assertEqual(app.number_input(key="sector_budget").value, 3.0)
            self.assertEqual(len(app.text_input), 0)
            core.run_investment_research.assert_not_called()
            app.text_area(key="sector_agent_question").set_value("最近有甚麼好的投資方向？")
            app.button(key="sector_run").click().run()
            self.assertFalse(app.exception, [e.message for e in app.exception])
            self.assertEqual(core.run_investment_research.call_args.args[0], "最近有甚麼好的投資方向？")
            self.assertEqual(core.run_investment_research.call_args.kwargs["knowledge_db"], folder / "knowledge.db")
            self.assertEqual(core.run_investment_research.call_args.kwargs["max_steps"], 40)
            self.assertEqual(core.run_investment_research.call_args.kwargs["max_tool_calls"], 60)
            self.assertEqual(core.run_investment_research.call_args.kwargs["timeout_seconds"], 1800)
            self.assertEqual(model.ResponsesInvestmentAgentModel.call_args.args[1].limits,
                             {"max_usd": 3.0, "max_requests": 40, "timeout_seconds": 1800})
            self.assertEqual(model.ResponsesInvestmentAgentModel.call_args.kwargs["model"], "gpt-6.1-sol")
            text = "\n".join(e.value for e in app.markdown)
            self.assertIn("本輪首選電力設備", text)
            self.assertIn("現在適合參與", text)
            self.assertIn("改判條件：訂單連續兩季下降", text)
            self.assertNotIn("hidden-", text)
            self.assertEqual(len(app.json), 0)
            self.assertEqual(len(app.download_button), 0)
            self.assertEqual(len(app.get("link_button")), 1)
            self.assertNotIn("hidden-", json.dumps(app.session_state["sector_agent_last_run"]))
            app.run()
            self.assertFalse(app.exception)
            self.assertEqual(core.run_investment_research.call_count, 1)
            self.assertEqual(core.load_public_result.call_count, 1)
            self.assertEqual(len(list((folder / "investment_agent_runs").glob("*/result.json"))), 1)

    def test_user_selected_cap_reaches_budget_and_rerender_does_not_restart(self):
        with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
            core, model = self.environment(stack, Path(temp))
            app = AppTest.from_function(page, default_timeout=20).run()
            app.number_input(key="sector_budget").set_value(1.5)
            app.button(key="sector_run").click().run()
            self.assertFalse(app.exception)
            self.assertEqual(model.ResponsesInvestmentAgentModel.call_args.args[1].limits["max_usd"], 1.5)
            app.run()
            self.assertFalse(app.exception)
            self.assertEqual(app.number_input(key="sector_budget").value, 1.5)
            self.assertEqual(core.run_investment_research.call_count, 1)

    def test_incomplete_work_never_renders_a_premature_recommendation(self):
        with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
            result = fixture()
            result["status"] = "incomplete"
            core, _ = self.environment(stack, Path(temp), result)
            app = AppTest.from_function(page, default_timeout=20).run()
            app.button(key="sector_run").click().run()
            self.assertFalse(app.exception)
            self.assertEqual(app.get("status")[0].state, "error")
            self.assertTrue(any("尚未形成可交付的投資判斷" in x.value for x in app.warning))
            self.assertNotIn("本輪首選電力設備", "\n".join(e.value for e in app.markdown))
            self.assertEqual(len(app.get("link_button")), 0)
            app.run()
            self.assertEqual(core.run_investment_research.call_count, 1)

    def test_no_opportunity_conclusion_still_displays_supporting_sources(self):
        with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
            result = fixture()
            result["answer"].update(summary="本輪沒有值得推薦的方向。", recommendations=[],
                no_opportunity_reason="研究範圍內的候選已反映過高增長預期。")
            self.environment(stack, Path(temp), result)
            app = AppTest.from_function(page, default_timeout=20).run()
            app.button(key="sector_run").click().run()
            self.assertFalse(app.exception)
            self.assertIn("沒有值得推薦的方向", "\n".join(e.value for e in app.markdown))
            self.assertEqual(len(app.get("link_button")), 1)
            self.assertEqual(app.get("link_button")[0].url, "https://example.com/results")
            self.assertEqual(len(app.json), 0)

    def test_history_and_session_hide_results_after_memory_revocation(self):
        with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
            core, _ = self.environment(stack, Path(temp))
            app = AppTest.from_function(page, default_timeout=20).run()
            app.button(key="sector_run").click().run()
            core.load_public_result.side_effect = None
            core.load_public_result.return_value = None
            app.run()
            self.assertFalse(app.exception)
            self.assertTrue(any("記憶已變更" in x.value for x in app.info))
            self.assertNotIn("本輪首選電力設備", "\n".join(e.value for e in app.markdown))
            app.segmented_control(key="sector_view").set_value("機會與追蹤").run()
            self.assertFalse(app.exception)
            self.assertEqual(len(app.selectbox), 0)
            self.assertEqual(core.run_investment_research.call_count, 1)

    def test_safe_failure_does_not_reveal_provider_text_or_retry(self):
        with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
            folder = Path(temp)
            core, _ = self.environment(stack, folder)
            core.run_investment_research.side_effect = ValueError("hidden-provider-sensitive-message")
            app = AppTest.from_function(page, default_timeout=20).run()
            app.button(key="sector_run").click().run()
            self.assertFalse(app.exception)
            self.assertTrue(app.error)
            self.assertNotIn("hidden-provider", app.error[0].value)
            files = list((folder / "investment_agent_runs").glob("*/error.json"))
            self.assertEqual(len(files), 1)
            self.assertNotIn("hidden-provider", files[0].read_text(encoding="utf-8"))
            app.run()
            self.assertEqual(core.run_investment_research.call_count, 1)

    def test_missing_memory_disables_research_without_creating_files(self):
        with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
            folder = Path(temp)
            core, _ = self.environment(stack, folder)
            (folder / "knowledge.db").unlink()
            app = AppTest.from_function(page, default_timeout=20).run()
            self.assertFalse(app.exception)
            self.assertTrue(app.button(key="sector_run").disabled)
            core.run_investment_research.assert_not_called()
            self.assertFalse((folder / "sector.db").exists())
            self.assertFalse((folder / "investment_agent_runs").exists())

    def test_public_contract_drops_internal_and_unfinished_fields(self):
        public = _public_agent_result(fixture())
        self.assertNotIn("hidden-", json.dumps(public))
        self.assertEqual(public["answer"]["recommendations"][0]["action"], "enter")
        result = fixture()
        result["status"] = "incomplete"
        public = _public_agent_result(result)
        self.assertEqual(public["answer"], {})
        self.assertEqual(public["sources"], [])

    def test_old_tracking_preserves_revisions_without_exposing_method_trace(self):
        case = {"case_id": "legacy", "sector": "energy", "title": "既有投資判斷", "direction": "overweight",
            "status": "directional", "as_of": "2026-11-15", "version": 1, "hypothesis": "需求增加",
            "mechanism": "收入改善", "invalidation": "需求下降", "skill_applications": "hidden-legacy-skill",
            "method_applications": "hidden-legacy-method", "reasoning_self_check": "hidden-legacy-check"}
        store = Mock()
        store.__enter__ = Mock(return_value=store)
        store.__exit__ = Mock(return_value=False)
        store.latest.return_value = [case]
        store.history.return_value = [case]
        store.reviews.return_value = []
        store.cycles.return_value = []
        with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
            folder = Path(temp)
            core, _ = self.environment(stack, folder)
            (folder / "sector.db").touch()
            stack.enter_context(patch("early_winter.sector_opportunities.OpportunityStore", return_value=store))
            app = AppTest.from_function(page, default_timeout=20)
            app.session_state["sector_view"] = "機會與追蹤"
            app.run()
            self.assertFalse(app.exception)
            rendered = "\n".join(e.value for e in [*app.markdown, *app.json])
            self.assertIn("既有投資判斷", rendered)
            self.assertNotIn("hidden-legacy", rendered)
            self.assertTrue(any("versions" in json.loads(e.value) for e in app.json))
            self.assertEqual(len(app.download_button), 1)
            core.run_investment_research.assert_not_called()


if __name__ == "__main__":
    unittest.main()
