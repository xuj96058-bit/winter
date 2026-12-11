"""Exercise the execution page and its actual background handoffs in a temporary account."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest
from winter_agents import forward_monitor, macro_news, macro_paper, macro_research, macro_research_model, macro_worker
from winter_agents import execution_status_ui, vibe_paper_desk as desk


class MacroIntegration(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(desk, "_db", return_value=root / "ledger.sqlite3"))
        self.enterContext(patch.object(macro_worker, "NEWS_DB", root / "news.sqlite3"))
        self.enterContext(patch.dict(macro_research._connections, {}, clear=True))
        self.now = datetime(2026, 12, 7, 16, 0, tzinfo=timezone.utc)
        self.enterContext(patch.object(desk, "_now", side_effect=lambda: self.now))

    def test_execution_switch_and_controls(self):
        from winter_agents import vibe_reports
        self.enterContext(patch.object(vibe_reports, "history", return_value=[]))
        self.enterContext(patch.object(execution_status_ui, "worker_status", return_value={}))
        eren = desk.create_ndxbots_agent("eren")
        page = AppTest.from_string("from winter_agents.simulation_department_page import show_simulation_department\nshow_simulation_department()",
                                   default_timeout=30).run()
        page.button(key="sim_add_agent").click().run()
        page.segmented_control(key="sim_strategy_source").set_value("macro").run()
        page.button(key="sim_create_macro").click().run()
        row, = [r for r in desk.realtime_records() if r["strategy_kind"] == "macro"]
        key = "sim_run_" + row["id"]
        page.toggle(key=key).set_value(True).run()
        self.assertFalse(page.exception)
        self.assertEqual(desk.get(row["id"])["account"]["cash"], macro_paper.INITIAL_CASH)
        self.assertEqual(desk.get(eren["id"]), eren)
        self.assertTrue(page.toggle(key=key).value)
        self.assertFalse(any(b.key == "sim_switch_start" for b in page.button))
        page.segmented_control(key="macro_view_" + row["id"]).set_value("ledger").run()
        self.assertTrue(any("尚無模擬成交" in el.value for el in page.caption))
        page.toggle(key=key).set_value(False).run()
        self.assertFalse(page.exception)
        self.assertEqual(desk.get(row["id"])["state"], "paused")
        page.toggle(key=key).set_value(True).run()
        self.assertEqual(desk.get(row["id"])["state"], "active")
        self.assertEqual(len(desk.realtime_records()), 2)

    def test_worker_handoff_and_exit_while_cloud_offline(self):
        configured = macro_paper.create()
        key = configured["id"]
        macro_paper.start(key, configured["revision"], confirmed=True)
        paper = lambda: forward_monitor.run_once(strategy_kind="macro")
        research = lambda: forward_monitor.run_once(strategy_kind="macro_research")
        evidence = dict(id="event-v1", symbols=["TLT"], source_id="fed_monetary", provider="winter",
                        publisher="Test official release", quote="A new policy was announced.", title="Policy change",
                        url="https://example.org/official", published_at=self.now.isoformat(),
                        available_at=self.now.isoformat(), event_type="macro", content_scope="excerpt")
        self.enterContext(patch.object(macro_news, "evidence", return_value=[evidence]))
        self.enterContext(patch.object(macro_research.research_budget, "task_limit", return_value=3.0))
        self.enterContext(patch.object(macro_paper, "reference", return_value=dict(symbol="TLT", price=100.,
                                   as_of=self.now.isoformat(), atr14=2., price_basis="regular_session_minute")))
        research()
        self.assertEqual(macro_research.status(key)["state"], "waiting_cloud")
        macro_research.set_connection("test-tab", "openai", "gpt-6.2-sol", "fixture-only-credential-345")
        idea = dict(action="investigate", symbol="TLT", thesis="Review duration exposure", invalidation="Revised release",
                    evidence_ids=["event-v1"])
        plan = dict(action="buy", entry_limit=99., take_profit=105., valid_hours=8, rationale="Enter on a pullback")
        with patch.object(macro_research_model, "send", side_effect=[(idea, {}), (plan, {})]) as send:
            research()
            self.assertEqual(send.call_count, 2)
        self.assertEqual(macro_research.status(key)["state"], "plan_ready")
        self.assertEqual(desk.get(key)["macro_plans"][0]["status"], "pending")
        macro_research.set_connection("test-tab", "", "", "")
        for op, low, high, close in ((99., 98., 101., 100.), (103., 102., 106., 105.)):
            self.now += timedelta(minutes=1)
            bar = dict(at=(self.now-timedelta(minutes=1)).isoformat(), open=op, low=low, high=high, close=close, volume=20000)
            with patch.object(macro_paper, "_market", return_value=([bar], {})):
                paper()
                paper()
        record = desk.get(key)
        self.assertEqual([r["reason"] for r in record["journal"]], ["entry_limit", "take_profit"])
        self.assertEqual(record["account"]["positions"], {})
        self.assertGreater(record["account"]["cash"], macro_paper.INITIAL_CASH)
        self.assertIsNone(forward_monitor.status(key)["error"])

    def test_investat_session_and_cloud_session_are_independent(self):
        macro_research.set_connection("news", "", "", "", investat_token="news-fixture")
        self.assertIsNone(macro_research._connection())
        self.assertEqual(macro_research.investat_connection(), "news-fixture")
        macro_research.set_connection("cloud", "openai", "gpt-6.2-sol", "cloud-fixture")
        self.assertEqual(macro_research._connection(), ("gpt-6.2-sol", "cloud-fixture"))
        macro_research.set_connection("news", "", "", "")
        self.assertIsNone(macro_research.investat_connection())
        self.assertIsNotNone(macro_research._connection())
        with patch.object(macro_research, "monotonic", return_value=10**12):
            self.assertIsNone(macro_research._connection())
