"""Automatic mode is selected explicitly, then can be inspected without dispatching work."""
from copy import deepcopy
from pathlib import Path
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest
from winter_agents import auto_run_ui as ui

APP = Path(__file__).resolve().parents[1] / "engine" / "winter_app.py"
DAILY_NEWS = "/api/v1/research/daily-news"


class AutoRunView(unittest.TestCase):
    def setUp(self):
        self.state = {"enabled": False, "state": "manual", "heartbeat_at": "2026-12-05T03:00:00Z",
                      "next_due_at": None, "last_error": None, "current_stage": None, "last_cycle": {
                          "finished_at": "2026-12-04T01:00:00Z", "run_id": "NR-demo",
                          "market": {"status": "ready", "latest_session": "2026-12-03", "calendar_through": "2027-12-31",
                                     "expected_session": "2026-12-03", "provider": "Yahoo Finance",
                                     "calendar": "XNYS", "symbols": ["COST"]},
                          "channels": {"sources": [{"name": "issuer feed", "status": "ok", "added": 1},
                                                  {"name": "BLS", "status": "reference_only", "reason": "release_feed_unavailable",
                                                   "reference": {"title": "Monthly series", "period": "2026-10", "value": "102",
                                                                 "unit": "index", "observed_at": "2026-12-04T00:31:00Z"}}],
                                       "added": 1, "updated": 0, "duplicates": 2},
                          "analysis": {"model": "Qwen3-4B", "reviewed": 1, "failed": 0,
                                       "routes": {"verify_increase": 1}},
                          "counts": {"events": 1, "signals": 1, "intents": 1, "blocked": 0, "no_action": 0}
                      }}
        self.daily = {"enabled": False, "state": "paused", "worker_online": True}
        self.writes = []

        def api(path, payload=None, **kwargs):
            if payload is not None:
                self.writes.append((path, deepcopy(payload)))
            if path == "/api/health":
                return {"service": "winter-commander", "status": "ready", "paper_automation": 1,
                        "daily_news_worker": True, "forward_workers": {
                            worker: {"online": True, "delayed": False, "error": None}
                            for worker in ("ndxbots", "vibe_factor", "macro", "macro_news", "macro_research")
                        }}
            if path == DAILY_NEWS:
                if payload is not None:
                    self.daily.update(enabled=payload["enabled"], state="queued" if payload["enabled"] else "paused")
                return deepcopy(self.daily)
            if path == ui.API:
                return deepcopy(self.state)
            if path == "/api/v1/news-signal-replay":
                return {"runs": [], "schedule": {}}
            if path == "/api/v1/news-signal-replay/NR-demo":
                return dict(id="NR-demo", scope="auto_run", start_date="2026-12-02", end_date="2026-12-04",
                            capital=100000, records=[], reserved_cash=0, remaining_cash=100000,
                            counts=dict(events=0, signals=0, intents=0, blocked=0, no_action=0))
            return []
        self.enterContext(patch.object(ui.chat_ui, "_api", side_effect=api))
        self.enterContext(patch("dotenv.load_dotenv", return_value=False))
        self.enterContext(patch("early_winter.workbench.settings.connection_values", return_value=("openai", "", "", False, False)))
        self.enterContext(patch("winter_agents.vibe_decay_watch_ui.watch_tick"))
        self.enterContext(patch("winter_agents.a1.list_editions", return_value=[]))

    def test_sector_review_displays_evidence_receipts(self):
        evidence = [dict(title="Official release", publisher="Issuer", available_at="2025-05-01T20:15:00Z",
                         url="https://example.org/release"),
                    dict(title="Second release", publisher="Other issuer", available_at="2025-05-02T14:00:00Z",
                         url="invalid")]
        self.state["last_cycle"]["sector"] = dict(status="selected", target="XLK", reason="Cloud demand",
                                                cutoff="2025-05-02T20:15:00Z", evidence=evidence)
        page = AppTest.from_string("from winter_agents.auto_run_ui import show_auto_run\nshow_auto_run()").run()
        self.assertFalse(page.exception)
        self.assertTrue(any("XLK" in row.value for row in page.text))
        self.assertTrue(any(row.value == "Cloud demand" for row in page.text))
        self.assertTrue(any("Second release" in str(item.value) for item in page.dataframe))
        self.assertEqual(self.writes, [])

    def test_entry_and_controls(self):
        page = AppTest.from_file(str(APP), default_timeout=45).run()
        self.assertFalse(page.exception)
        page.sidebar.button(key="workspace-destination-Agent 對話").click().run()
        self.assertTrue(page.button(key="winter_auto_launcher"))
        self.assertTrue(page.sidebar.button(key="workspace-destination-自動運行"))
        self.assertEqual(self.writes, [])
        page.sidebar.button(key="workspace-destination-自動運行").click().run()
        self.assertFalse(page.exception)
        self.assertEqual(page.title[0].value, "自動運行")
        self.assertFalse(any(button.key in ("auto_change_mode", "auto_run_cycle") for button in page.button))
        self.assertIn("2026-12-03", [item.value for item in page.metric])
        self.assertEqual(len(page.dataframe[0].value), 2)
        self.assertTrue(any("2026-10" in str(row) for row in page.dataframe[1].value.values))
        self.assertEqual(self.writes, [])

        page.sidebar.button(key="workspace-destination-Agent 對話").click().run()
        page.button(key="winter_auto_launcher").click().run()
        self.assertFalse(page.exception)
        self.assertEqual(page.title[0].value, "自動運行")
        self.assertEqual(self.writes, [])

        for _ in range(2):
            page.button(key="auto_start_all").click().run()
            self.assertFalse(page.exception)
            self.assertTrue(self.daily["enabled"])
            self.assertEqual(self.writes, [(DAILY_NEWS, {"enabled": True})])

    def test_execution_prefers_latest_run_with_proposals(self):
        state = dict(start_date="2026-12-01", end_date="2026-12-05", capital=100000, records=[],
                     reserved_cash=0, remaining_cash=100000)
        no_intents = dict(events=1, signals=0, intents=0, blocked=0, no_action=1)
        summaries = [dict(state, id="new", counts=no_intents),
                     dict(state, id="with-proposal", counts=dict(no_intents, signals=1, intents=1))]
        def read(path):
            if path == "/api/v1/news-signal-replay":
                return {"runs": summaries}
            return next(row for row in summaries if row["id"] == path.rsplit("/", 1)[1])
        with patch.object(ui.chat_ui, "_api", side_effect=read):
            page = AppTest.from_string("from winter_agents.news_signal_replay_ui import show_intent_history\nshow_intent_history()").run()
        self.assertFalse(page.exception)
        self.assertEqual(page.selectbox(key="execution_news_run").value, "with-proposal")

    def test_direct_link_and_managed_forms_are_read_only(self):
        page = AppTest.from_file(str(APP), default_timeout=45)
        page.query_params["view"] = "auto-run"
        page.run()
        self.assertFalse(page.exception)
        self.assertEqual(page.title[0].value, "自動運行")
        self.assertEqual(self.writes, [])
        page.button(key="auto_open_intents").click().run()
        self.assertFalse(page.exception)
        self.assertEqual(page.query_params["view"], "news-intent-history")
        self.assertEqual(page.title[0].value, "新聞收集部")
        self.assertEqual(page.segmented_control(key="news_department_section").value, "intents")
        self.assertEqual(page.selectbox(key="execution_news_run").value, "NR-demo")
        page.sidebar.button(key="workspace-destination-自動運行").click().run()
        page.button(key="auto_open_decisions").click().run()
        self.assertFalse(page.exception)
        self.assertEqual(page.query_params["view"], "news-signal-replay")
        self.assertEqual(page.selectbox(key="news_signal_run").value, "NR-demo")
        self.assertEqual(self.writes, [])
        managed = AppTest.from_string(
            'from winter_agents.news_signal_replay_ui import _schedule\n'
            'from winter_agents.vibe_daily_ui import _settings\n'
            '_schedule({"auto_managed":True})\n'
            '_settings(None,{"auto_managed":True})'
        ).run()
        self.assertFalse(managed.exception)
        self.assertFalse(managed.toggle or managed.checkbox)
        self.assertTrue(managed.button(key="replay_auto_managed") and managed.button(key="vd_auto_managed"))

    def test_futu_deep_link_opens_futu_without_local_agent_controls(self):
        page = AppTest.from_file(str(APP), default_timeout=45)
        page.query_params["view"] = "futu-paper"
        page.run()
        self.assertFalse(page.exception)
        self.assertEqual(page.title[0].value, "模擬執行部")
        self.assertEqual(page.segmented_control(key="sim_venue").value, "Futu")
        self.assertEqual(page.segmented_control(key="futu_workspace").value, "account")
        self.assertTrue(page.button(key="ndx_paper_query").disabled)
        self.assertFalse(any(t.label == "風控部門監管" for t in page.toggle))
        self.assertEqual(self.writes, [])
        self.assertEqual(self.writes, [])
