import unittest
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from streamlit.testing.v1 import AppTest
from winter_agents import analyst_review_ui as ui
from early_winter.analyst_track import analyst_track_report


class AnalystPageTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()))
        self.runs=self.root/"engine"/"memory_training"/"private"/"investment_agent_runs"
        self.runs.mkdir(parents=True)
        self.enterContext(patch.object(ui,"RUNS",self.runs))

    def app(self):
        return AppTest.from_string("""
from winter_agents.analyst_review_ui import show_review
show_review()
""",default_timeout=30).run()

    def test_empty_sync_and_archive(self):
        app=self.app()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.metric),5)
        app.button(key="analyst-sync").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(analyst_track_report(self.root/"engine")["counts"]["total"],0)
        app.segmented_control(key="analyst-view").set_value("archive").run()
        self.assertTrue(app.info)
        self.assertFalse(app.exception)

    def test_bilingual_cohort_views(self):
        entry=dict(analyst="damodaran",total=1,scored=0,misses=0,hits=0,hit_rate_pct=None,
                   mean_signed_excess_pp=None,sample_status="insufficient",origin="archive",confidence_band="85–100")
        record=dict(id="abc",analyst="damodaran",ticker="MSFT",origin="archive",confidence=88,
                    signal="neutral",horizon_days=63,entry_date="2025-01-02",due_date="2025-04-04",
                    completed_at="2025-01-01T02:00:00+00:00",status="observed",reason="neutral_no_direction")
        report=analyst_track_report(self.root/"engine")
        report["counts"].update(total=1,archive=1)
        report.update(records=[record],archive_analysts=[entry],by_confidence=[entry])
        self.enterContext(patch.object(ui,"analyst_track_report",return_value=report))
        for chosen in (0,1):
            with patch.object(ui,"t",side_effect=lambda *args:args[chosen]):
                app=self.app()
                self.assertFalse(app.exception)
                self.assertEqual(len(app.dataframe),2)
                app.selectbox(key="analyst-split").set_value("by_confidence").run()
                self.assertFalse(app.exception)
                self.assertIn("85–100",str(app.dataframe[0].value))
                app.selectbox(key="analyst-status").set_value("miss").run()
                self.assertEqual(len(app.dataframe),1)
                self.assertFalse(app.exception)

    def test_readonly_saved_audit(self):
        folder=self.runs/("winter-"+"b"*64)
        folder.mkdir()
        report={"status":"completed","completed_at":"2025-11-02T19:00:00+00:00",
                "question":"MSFT", "sources":[{"id":"E1"}],"finance_records":[{"kind":"multiples","actor":"A1","evidence_ids":["E1"],
                "calculation_id":"C123","values":{"symbol":"MSFT","currency":"USD","period":None,
                "multiples":{"trailingPE":23},"warnings":[]}}],
                "quality_checks":{"A1":{"status":"checked","actor":"A1","checked":1}}}
        (folder/"result.json").write_text(json.dumps(report),encoding="utf8")
        self.enterContext(patch("early_winter.investment_agent.load_public_result",return_value=report))
        self.assertRaises(ValueError,ui._recheck,report,folder)
        self.enterContext(patch.object(ui,"_verified_evidence_data",return_value={"symbol":"MSFT"}))
        app=self.app()
        app.segmented_control(key="analyst-view").set_value("archive").run()
        self.assertFalse(app.exception)
        self.assertIn("23.00",str([e.value for e in app.markdown]))
        self.assertEqual(len(app.expander),1)
