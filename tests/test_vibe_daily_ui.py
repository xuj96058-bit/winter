"""Daily research UI never fetches feeds, calls a model or enables a schedule on render."""
import unittest
from unittest.mock import Mock, patch

from streamlit.testing.v1 import AppTest

from winter_agents import vibe_daily_ui as ui


EVENT = dict(id="VN-1", title="Example company filing", publisher="Example newsroom", url="https://example.org/article",
             publication_date="2026-11-10", publication_precision="day", published_at="2026-11-10T23:59:59Z",
             available_at="2026-11-11T03:00:00Z", reference="fixture-1", captured_after_cutoff=True,
             excerpt="Example issuer released a quarterly filing.", matches=[dict(symbol="TEST", sector_etf="XLK", term="Example")])
BRIEF = dict(id="VD-test", day="2026-11-11", mode="retrospective", as_of="2026-11-11T00:00:00Z",
             evidence=[EVENT], candidates=[dict(symbol="TEST", sector_etf="XLK", evidence_ids=["VN-1"])],
             coverage={}, analysis=[dict(symbol="TEST", sector_etf="XLK", question="核對公布",
                                         question_en="Review filing", evidence_ids=["VN-1"])],
             strategy=[dict(factor_id="academic_high52w", sector_etf="XLK", question="比較排名",
                            question_en="Compare rankings", evidence_ids=["VN-1"])],
             cloud=dict(status="blocked"), model=dict(status="not_requested"))
SAVED = dict(id=BRIEF["id"], day=BRIEF["day"], mode=BRIEF["mode"], evidence_count=1, candidate_count=1)
STATUS = dict(enabled=False, feed_enabled=False, next_day=None, model=dict(available=False, model=""),
              latest_available_at="2026-11-11T03:00:00Z", cutoff_hour=8, today="2026-11-11")


SCRIPT = """
import streamlit as st
from winter_agents.vibe_daily_ui import show_daily
show_daily(department=st.session_state.get("dept", "news"))
"""


class DailyWorkbenchTests(unittest.TestCase):
    def setUp(self):
        self.records = [SAVED]
        self.service = Mock()
        self.service.history.side_effect = lambda: list(self.records)
        self.service.load.return_value = BRIEF
        self.service.linked.return_value = []
        self.service.status.return_value = STATUS
        self.enterContext(patch.object(ui, "_service", return_value=self.service))

    def app(self, dept="news"):
        app = AppTest.from_string(SCRIPT, default_timeout=15)
        app.session_state["dept"] = dept
        app.session_state["lang"] = "English"
        app.run()
        self.assertFalse(app.exception)
        return app

    def test_render_is_readonly_and_mentions_availability(self):
        app = self.app()
        self.service.status.assert_not_called()
        self.service.run.assert_not_called()
        self.service.refresh_feeds.assert_not_called()
        self.service.set_settings.assert_not_called()
        self.assertTrue(any("after" in w.value for w in app.warning))
        self.assertTrue(any("Archived 2026-11-11 11:00 HKT" in c.value and "Published 2026-11-10 ·" in c.value for c in app.caption))
        self.assertEqual([v.url for v in app.get("link_button")], ["https://example.org/article"])
        self.assertFalse(app.exception)
        self.assertIsNone(ui._public_link("javascript:alert(1)"))
        self.assertIsNone(ui._public_link("http://127.0.0.1/fixture"))
        self.assertIsNone(ui._public_link("https://user@www.example.com"))
        self.assertIsNone(ui._public_link("https://news.example.org/anything\n"))

    def test_manual_topic_review_keeps_original_label_and_requires_save(self):
        self.service.load.return_value = dict(BRIEF,model={"status":"completed","labels":[{"evidence_id":"VN-1","topic":"market"}]})
        self.service.reviewed.return_value = {}
        app = self.app()
        suffix = BRIEF["id"]+"VN-1"
        app.toggle(key="vd_edit_"+suffix).set_value(True).run()
        app.selectbox(key="vd_choice_"+suffix).set_value("company").run()
        self.service.review_topic.assert_not_called()
        app.button(key="vd_save_review_"+suffix).click().run()
        self.service.review_topic.assert_called_once_with(BRIEF["id"],"VN-1","company")
        self.assertEqual(self.service.load.return_value["model"]["labels"][0]["topic"],"market")
        self.assertFalse(app.exception)

    def test_create_saves_and_switches_to_result(self):
        self.records.clear()
        app = self.app()
        self.assertEqual(app.segmented_control(key="vd_news_view").value, "create")
        self.assertTrue(app.checkbox(key="vd_use_model").disabled)
        def run(day, *, mode, use_model):
            self.records.append(SAVED)
            self.assertEqual(mode, "retrospective")
            self.assertFalse(use_model)
            return BRIEF
        self.service.run.side_effect = run
        app.segmented_control(key="vd_mode").set_value("retrospective")
        app.button(key="vd_build").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.segmented_control(key="vd_news_view").value, "read")
        self.assertEqual(app.selectbox(key="vd_saved_news").value, BRIEF["id"])
        self.service.run.assert_called_once()
        self.service.run_now.assert_not_called()
        self.service.refresh_feeds.assert_not_called()

    def test_settings_explicit_and_refresh_error_does_not_reuse_old_counts(self):
        app = self.app()
        app.segmented_control(key="vd_news_view").set_value("settings").run()
        self.service.set_settings.assert_not_called()
        app.checkbox(key="vd_sched_enabled").set_value(True)
        app.checkbox(key="vd_sched_feeds").set_value(True)
        app.button(key="vd_save_settings").click().run()
        self.service.set_settings.assert_called_once_with(True, feed_enabled=True, model_enabled=False)
        self.service.refresh_feeds.assert_not_called()
        self.service.refresh_feeds.side_effect = [dict(added=1, sources=[dict(name="Public feed", status="ok", added=1)]),
                                                 OSError("Offline")]
        app.button(key="vd_refresh").click().run()
        self.assertTrue(any("added 1" in x.value for x in app.caption))
        app.button(key="vd_refresh").click().run()
        self.assertFalse(app.exception)
        self.assertTrue(app.error)
        self.assertFalse(any("added 1" in x.value for x in app.caption))
        self.service.run.assert_not_called()

    def test_snapshot_does_not_reuse_retro_mode_and_handoff_tracks_specific_record(self):
        self.service.run_now.return_value = BRIEF
        app = self.app()
        app.segmented_control(key="vd_news_view").set_value("create").run()
        app.segmented_control(key="vd_mode").set_value("retrospective")
        app.button(key="vd_now").click().run()
        self.service.run_now.assert_called_once_with(use_model=False)
        self.service.run.assert_not_called()
        app.button(key="vd_nav_newsanalysis").click().run()
        self.assertEqual(app.session_state["workspace"], "投資分析")
        app.session_state["dept"] = "analysis"
        app.run()
        self.assertTrue(any(v.value == "Review filing" for v in app.text))
        app.button(key="vd_ref_analysisVD-test_open").click().run()
        self.assertEqual(app.session_state["workspace"], "每日簡報")
        self.assertEqual(app.session_state["vd_requested_source"], "VN-1")
        app.session_state["dept"] = "strategy"
        app.run()
        app.button(key="vd_factor_VD-test").click().run()
        self.assertEqual(app.session_state["vibe_daily_factor_origin"],
                         dict(brief_id=BRIEF["id"], factor_id="academic_high52w", sector_etf="XLK"))
        self.assertEqual(app.session_state["workspace"], "Vibe 因子研究")
        self.assertEqual(app.session_state["winter_factor_request"], "academic_high52w")

    def test_no_brief_in_analysis_and_silent_closed_entry(self):
        self.records.clear()
        app = self.app("analysis")
        self.assertTrue(any("No saved brief" in i.value for i in app.info))
        self.assertFalse(app.checkbox)
        self.service.reset_mock()
        closed = AppTest.from_string("from winter_agents.vibe_daily_ui import daily_entry; daily_entry('analysis')").run()
        self.assertFalse(closed.exception)
        self.service.history.assert_not_called()

    def test_scheduled_model_requires_explicit_save_and_completed_comparison_can_reopen(self):
        self.service.status.return_value = dict(STATUS, enabled=True, model=dict(available=True, model="winter-rules-v1"),
                                                model_enabled=False)
        app = self.app()
        app.segmented_control(key="vd_news_view").set_value("settings").run()
        self.assertFalse(app.checkbox(key="vd_sched_model").value)
        app.checkbox(key="vd_sched_model").set_value(True)
        app.button(key="vd_save_settings").click().run()
        self.service.set_settings.assert_called_once_with(True, feed_enabled=False, model_enabled=True)
        self.service.linked.return_value = [{"factor_report":"VF-example", "sector":"XLK",
                                            "created":"2026-11-11T12:00:00+00:00"}]
        app.session_state["dept"] = "strategy"
        app.run()
        app.button(key="vd_receipt_open_VD-test").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state["zoo_view"], "history")
        self.assertEqual(app.session_state["zoo_history_id"], "VF-example")

    def test_stale_market_and_archived_model_queue(self):
        self.service.load.return_value = dict(BRIEF,
            market_context=[dict(symbol="XLK", status="stale", last_session="2026-10-31", days_old=11,
                                 close=165.20, change_5_sessions_pct=0.2, volume_to_prior20=None)],
            cloud=dict(tasks=[dict(symbol="TEST", evidence_ids=[EVENT["id"]], question="需要原文",
                                   question_en="Read the filing", state="needs_second_source")]))
        app = self.app("analysis")
        self.assertTrue(any("XLK · 2026-10-31" in w.value for w in app.warning))
        app.toggle(key="vd_audit_VD-test").set_value(True).run()
        self.assertFalse(app.exception)
        self.assertTrue(any("Read the filing" in df.value.to_string() for df in app.dataframe))
