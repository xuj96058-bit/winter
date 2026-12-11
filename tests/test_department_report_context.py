"""Desktop report actions must keep the selected report and its revision."""
import os
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parents[1]
from winter_agents import vibe_research_hub as hub

@contextmanager
def desktop_news():
    # The gateway and Streamlit normally run in separate processes. A combined
    # unittest run can otherwise select the gateway's older, same-named UI.
    def loaded():
        return {k:v for k,v in sys.modules.items() if k == "early_winter_news" or k.startswith("early_winter_news.")}
    previous = loaded()
    for key in previous:
        del sys.modules[key]
    try:
        with patch.object(sys, "path", [str(ROOT / "engine/modules/news"), *sys.path]):
            yield
    finally:
        for key in loaded():
            del sys.modules[key]
        sys.modules.update(previous)

class ReportContextTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(desktop_news())
        self.enterContext(patch.dict(os.environ, {"NEWS_DATA_DIR": str(folder), "PYTHON_DOTENV_DISABLED": "1",
            "EARLY_WINTER_KNOWLEDGE_DB": str(folder / "knowledge.db"), "EARLY_WINTER_WORKBENCH_DB": str(folder / "work.db")}))
        from early_winter_news.chartbook import ChartbookStore
        from early_winter_news.research_store import ResearchStore
        self.reports = ResearchStore
        self.enterContext(patch("early_winter_news.research_store.DEFAULT_DB_PATH", folder / "reports.db"))
        charts = folder / "charts.db"
        self.enterContext(patch("early_winter_news.chartbook_ui.ChartbookStore", side_effect=lambda: ChartbookStore(charts)))
        self.enterContext(patch("winter_agents.vibe_decay_watch_ui.watch_tick"))
        self.enterContext(patch("early_winter.workbench.settings.connection_values", return_value=("openai", "test", "", False, False)))
        self.enterContext(patch("early_winter_news.integrated_pages.render_reports"))
        self.enterContext(patch("requests.sessions.Session.request", side_effect=AssertionError("network")))
        self.enterContext(patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("network")))
        self.enterContext(patch.object(hub, "records", return_value=[]))
        with ResearchStore() as reports:
            fields = dict(topic="Quarterly", sources=[], provider="fixture", model="fixture", as_of="2026-01-01")
            self.target = reports.create_report(title="Report A", body="Sales rose 10%.", **fields)
            self.other = reports.create_report(title="Report B", body="Unrelated text", **fields)
        with ChartbookStore(charts) as store:
            self.chart = store.create_chart(dict(title="Quarterly sales", publisher="Fixture", source_url="https://example.org/data",
                metric="Sales", unit="USD", method="source_data", points=[dict(date="2025-01-01", value=1), dict(date="2026-01-01", value=2)]))
        self.app = AppTest.from_file(str(ROOT / "engine/winter_app.py"), default_timeout=30)
        self.app.session_state["workspace"] = "報告展示"
        self.app.run()
        self.app.button(key="report_gallery_read_" + self.target["id"]).click().run()
        self.assertFalse(self.app.exception)

    def test_audit_insert_and_edit_follow_selected_report(self):
        app = self.app
        self.assertEqual(app.segmented_control(key="ew_market_group").value, "研報庫")
        app.button(key="report_detail_audit").click().run()
        self.assertFalse(app.exception)
        with patch.object(hub, "sample", return_value={}) as sample:
            app.button(key="hub_extract").click().run()
            sample.assert_called_once_with(self.target["body"], self.target["title"], f"research-report:{self.target['id']}:v1")
        app.button(key="report_detail_back").click().run()
        app.button(key="report_detail_chart").click().run()
        app.button(key="chartbook_insert_saved").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state["report_gallery_selected"], self.target["id"])
        self.assertTrue(app.get("arrow_vega_lite_chart") or app.get("vega_lite_chart"))
        with self.reports() as reports:
            updated = reports.get_report(self.target["id"])
            self.assertEqual(updated["version"], 2)
            self.assertIn(self.chart["content_hash"], updated["body"])
            self.assertEqual(updated["original_body"], self.target["body"])
            self.assertEqual(reports.get_report(self.other["id"])["version"], 1)
        app.button(key="report_detail_chart").click().run()
        self.assertTrue(app.button(key="chartbook_insert_saved").disabled)
        app.button(key="report_detail_back").click().run()
        app.button(key="report_gallery_detail_edit").click().run()
        self.assertEqual(app.session_state["workspace"], "研究報告")
        self.assertEqual(app.session_state["research_active_report"], self.target["id"])
        next(b for b in app.button if b.label == "返回研報庫").click().run()
        self.assertEqual(app.session_state["report_gallery_selected"], self.target["id"])
        self.assertFalse(app.exception)

    def test_stale_insert_does_not_overwrite_concurrent_edit(self):
        app = self.app
        app.button(key="report_detail_chart").click().run()
        with self.reports() as reports:
            reports.save_revision(self.target["id"], title="Report A", body="Updated by editor", expected_version=1, note="edit")
        app.button(key="chartbook_insert_saved").click().run()
        self.assertFalse(app.exception)
        self.assertTrue(app.warning)
        with self.reports() as reports:
            self.assertEqual(reports.get_report(self.target["id"])["body"], "Updated by editor")
            self.assertEqual(reports.get_report(self.target["id"])["version"], 2)
