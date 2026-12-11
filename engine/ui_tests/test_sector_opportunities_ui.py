"""Real workbench routing; browsing cannot start research or mutate the KB."""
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


def _sector_page():
    from early_winter.workbench.sector_ui import render_sector_opportunities
    render_sector_opportunities("openai", "gpt-6.1-sol", "offline-test-value", True)


class _ReadOnlyStore:
    def __init__(self, path):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def latest(self):
        return [{"case_id": "test-case", "sector": "energy", "title": "測試研究",
                 "direction": "overweight", "status": "directional", "as_of": "2022-02-01",
                 "hypothesis": "需求改變", "mechanism": "收入傳導", "invalidation": "需求逆轉"}]

    def history(self, identifier):
        return [{**self.latest()[0], "version": 1}]

    def reviews(self, identifier):
        return [{"case_id": identifier, "version": 1, "review_kind": "analyst_failure_reflection",
                 "lesson": "核對需求是否轉成現金", "outcome": {"price_return_pct": -5.25},
                 "sources": [{"id": "dated-evidence"}]}]

    def cycles(self):
        return []


class SectorOpportunityUITests(unittest.TestCase):
    def test_v2_recommendation_and_trigger_history_render_from_real_ledger(self):
        # The persisted fixture goes through the real research and condition pipeline.
        # Only the model response is deterministic; rendering may not call any model.
        from copy import deepcopy
        sys.path.insert(0, str(ROOT / "tests"))
        from test_investment_advice import ASOF, CATALOG, METHODS, candidate, condition, output, prices, source
        from early_winter.sector_opportunities import OpportunityStore, run_cycle
        from early_winter.sector_conditions import collect_due_reviews, condition_history
        from early_winter.investment_data import instrument_price_context, price_observations

        with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
            folder = Path(temp)
            database = folder / "sector.db"
            with OpportunityStore(database) as store:
                first_item = candidate(conditions=[condition()])
                first = run_cycle(news=[source()], as_of=ASOF,
                    model=lambda **kwargs: deepcopy(output(first_item)), method_context=METHODS,
                    method_validator=lambda context: context == METHODS, store=store,
                    pricing=instrument_price_context(prices(), ASOF, CATALOG),
                    observations=price_observations(prices(), ASOF, CATALOG),
                    instrument_catalog=CATALOG, research_profile="investment_v2")
                self.assertEqual(first["status"], "completed", first)
                self.assertEqual(first["candidates"][0]["action"], "wait")
                identifier = first["candidates"][0]["case_id"]
                later = "2022-03-03T00:00:00Z"
                series = prices(94, "2022-03-02")
                observations = price_observations(series, later, CATALOG)
                due = collect_due_reviews(store, observations, later, {o["source_id"] for o in observations})
                self.assertEqual(len(due), 1)
                due[0].update(sector="industrials", topic_key=first_item["topic_key"])
                next_item = candidate(conditions=[condition()], pricing={**first_item["pricing"],
                    "source_ids": [observations[0]["source_id"]]})
                second = run_cycle(news=[source()], as_of=later,
                    model=lambda **kwargs: deepcopy(output(next_item)), method_context=METHODS,
                    method_validator=lambda context: context == METHODS, store=store,
                    pricing=instrument_price_context(series, later, CATALOG), observations=observations,
                    instrument_catalog=CATALOG, research_profile="investment_v2", due_reviews=due)
                self.assertEqual(second["status"], "completed", second)
                before = {"versions": store.history(identifier), "checks": condition_history(store, identifier)}
                self.assertEqual([row["action"] for row in before["versions"]], ["wait", "enter_probe"])
            for patcher in (
                patch.dict(os.environ, {"EARLY_WINTER_SECTOR_DB": str(database),
                    "EARLY_WINTER_KNOWLEDGE_DB": str(folder / "knowledge.db"),
                    "NEWS_DATA_DIR": str(folder / "news"), "PYTHON_DOTENV_DISABLED": "1"}),
                patch("early_winter.sector_service.SectorModel.__call__", side_effect=AssertionError("No paid request on render")),
                patch("early_winter.sector_service.dispatch_inbox", side_effect=AssertionError("No research dispatch on render")),
                patch("early_winter.investment_data.fetch_investment_prices", side_effect=AssertionError("No price fetch on render")),
                patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("No network")),
                patch("requests.sessions.Session.request", side_effect=AssertionError("No network")),
            ):
                stack.enter_context(patcher)
            app = AppTest.from_function(_sector_page, default_timeout=15)
            app.session_state["sector_view"] = "機會與追蹤"
            app.run()
            self.assertFalse(app.exception, [e.message for e in app.exception])
            rendered = "\n".join(element.value for element in app.markdown)
            self.assertIn("目前建議：分階段開始配置", rendered)
            self.assertIn("本輪比較排序 1 · XLI · 偏多", rendered)
            self.assertIn("候選取捨：", rendered)
            self.assertIn("工具匹配：", rendered)
            panels = [json.loads(element.value) for element in app.json]
            tracking = next(panel for panel in panels if "conditions" in panel and "checks" in panel)
            self.assertEqual(tracking["conditions"][0]["id"], "entry-price")
            self.assertEqual(tracking["checks"][0]["condition_results"][0]["status"], "met")
            self.assertIn("P-XLI-2022-03-02", tracking["checks"][0]["source_ids"])
            revisions = next(panel["versions"] for panel in panels if "versions" in panel)
            self.assertEqual([row["action"] for row in revisions], ["wait", "enter_probe"])
            app.run()
            self.assertFalse(app.exception, [e.message for e in app.exception])
            with OpportunityStore(database) as store:
                after = {"versions": store.history(identifier), "checks": condition_history(store, identifier)}
            self.assertEqual(before, after)

    def test_workbench_route_is_readonly_and_research_requires_connection(self):
        with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
            folder = Path(temp)
            for patcher in (
                patch.dict(os.environ, {"EARLY_WINTER_SECTOR_DB": str(folder / "sector.db"),
                    "EARLY_WINTER_KNOWLEDGE_DB": str(folder / "knowledge.db"),
                    "EARLY_WINTER_WORKBENCH_DB": str(folder / "workbench.db"),
                    "NEWS_DATA_DIR": str(folder / "news"), "PYTHON_DOTENV_DISABLED": "1"}),
                patch("dotenv.load_dotenv", return_value=False),
                patch("early_winter.workbench.providers.provider_environment_key", return_value=""),
                patch("early_winter.workbench.data.list_experiments", return_value=[]),
                patch("early_winter.sector_service.SectorModel.__call__", side_effect=AssertionError("No paid request on render")),
                patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("No network")),
                patch("requests.sessions.Session.request", side_effect=AssertionError("No network")),
            ):
                stack.enter_context(patcher)
            app = AppTest.from_file(str(ROOT / "workbench_app.py"), default_timeout=30)
            app.session_state["workspace"] = "板塊機會"
            app.run()
            self.assertFalse(app.exception, [e.message for e in app.exception])
            self.assertEqual(app.segmented_control(key="ew_market_group").value, "機會")
            self.assertEqual(app.session_state["workspace"], "板塊機會")
            app.segmented_control(key="sector_view").set_value("啟動研究").run()
            self.assertFalse(app.exception, [e.message for e in app.exception])
            self.assertTrue(app.button(key="sector_run").disabled)
            self.assertFalse((folder / "knowledge.db").exists())
            self.assertFalse((folder / "sector.db").exists())

    def test_returned_failure_is_not_presented_as_completed(self):
        with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
            folder = Path(temp)
            (folder / "knowledge.db").touch()
            (folder / "news.sqlite3").touch()
            for patcher in (
                patch.dict(os.environ, {"EARLY_WINTER_SECTOR_DB": str(folder / "sector.db"),
                    "EARLY_WINTER_KNOWLEDGE_DB": str(folder / "knowledge.db"),
                    "PYTHON_DOTENV_DISABLED": "1"}),
                patch("early_winter_news.paths.data_dir", return_value=folder),
                patch("early_winter.sector_opportunities.OpportunityStore", _ReadOnlyStore),
                patch("early_winter.investment_agent_model.ResponsesInvestmentAgentModel", return_value=object()),
                patch("early_winter.yahoo_mcp.get_yahoo_mcp_status", return_value={"available": True}),
                patch("early_winter.investment_agent.run_investment_research", return_value={"status": "incomplete", "answer": None, "sources": []}),
                patch("early_winter.investment_data.fetch_investment_prices", return_value=({}, {})),
                patch("early_winter.investment_data.instrument_price_context", return_value={}),
                patch("early_winter.sector_pricing.record_matured_reviews", return_value=0),
                patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("No network")),
                patch("requests.sessions.Session.request", side_effect=AssertionError("No network")),
            ):
                stack.enter_context(patcher)
            app = AppTest.from_function(_sector_page, default_timeout=30)
            app.session_state["sector_view"] = "啟動研究"
            app.run()
            self.assertFalse(app.exception, [e.message for e in app.exception])
            self.assertFalse(app.button(key="sector_run").disabled)
            app.button(key="sector_run").click().run()
            self.assertFalse(app.exception, [e.message for e in app.exception])
            self.assertEqual(app.session_state["sector_agent_last_run"]["status"], "incomplete")
            statuses = app.get("status")
            self.assertEqual(len(statuses), 1)
            self.assertEqual(statuses[0].state, "error")
            self.assertIn("未完成", statuses[0].label)
            self.assertTrue(any("研究未完成" in message.value for message in app.warning))

    def test_download_includes_outcome_and_failure_review_evidence(self):
        import streamlit as st
        download = st.download_button
        exports = []

        def capture_download(label, data, **kwargs):
            exports.append(json.loads(data))
            return download(label, data, **kwargs)

        with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
            folder = Path(temp)
            (folder / "sector.db").touch()
            for patcher in (
                patch.dict(os.environ, {"EARLY_WINTER_SECTOR_DB": str(folder / "sector.db"),
                    "EARLY_WINTER_KNOWLEDGE_DB": str(folder / "knowledge.db"),
                    "PYTHON_DOTENV_DISABLED": "1"}),
                patch("early_winter.sector_opportunities.OpportunityStore", _ReadOnlyStore),
                patch("early_winter.sector_service.SectorModel.__call__", side_effect=AssertionError("No paid request")),
                patch("streamlit.download_button", side_effect=capture_download),
                patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("No network")),
                patch("requests.sessions.Session.request", side_effect=AssertionError("No network")),
            ):
                stack.enter_context(patcher)
            app = AppTest.from_function(_sector_page, default_timeout=30)
            app.session_state["sector_view"] = "機會與追蹤"
            app.run()
            self.assertFalse(app.exception, [e.message for e in app.exception])
            self.assertEqual(len(app.download_button), 1)
            self.assertEqual(len(exports), 1)
            review = exports[0]["reviews"][0]
            self.assertEqual(review["lesson"], "核對需求是否轉成現金")
            self.assertEqual(review["outcome"]["price_return_pct"], -5.25)
            self.assertEqual(review["sources"], [{"id": "dated-evidence"}])


if __name__ == "__main__":
    unittest.main()
