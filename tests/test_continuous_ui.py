"""Native Streamlit button and inspection flows, isolated from the desktop supervisor."""
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from tests.test_continuous_research import Fixture
from winter_agents.continuous import store, controller, insights


class ConsoleTests(Fixture):
    def open(self):
        # Do not reconfigure the process's app-data paths in a test suite that also owns other tasks.
        return AppTest.from_string("from winter_agents.continuous.ui import show\nshow(standalone=True)",default_timeout=18).run()

    def good(self,app):
        self.assertFalse(app.exception,[x.value for x in app.exception])
        self.assertFalse(app.error,[x.value for x in app.error])

    def test_open_inspect_and_settings_never_start_without_explicit_action(self):
        app=self.open()
        self.good(app)
        self.assertEqual(app.button(key="cr_action_start").label,"啟動長期研究")
        for page in ("topics","history","reports","sources","settings"):
            app.pills(key="cr_page").set_value(page).run()
            self.good(app)
        app.text_area[0].set_value("檢查隔夜跳空與日線方向。")
        app.button(key="cr_save").click().run()
        self.good(app)
        self.assertIn("跳空",store.status()["config"]["goal"])
        self.assertFalse(store.active())
        self.assertFalse(store.status()["grant_id"])
        self.send.assert_not_called()

    def test_start_pause_resume_stop_are_distinct_and_persist_on_new_sessions(self):
        with patch.object(controller,"ensure",return_value=True) as spawn:
            app=self.open()
            app.button(key="cr_action_start").click().run()
            self.good(app)
            self.assertEqual(store.status()["intent"],"run")
            self.assertEqual(spawn.call_count,1)
            app=self.open()
            app.button(key="cr_action_pause").click().run()
            self.assertEqual(store.status()["intent"],"pause")
            app.button(key="cr_action_resume").click().run()
            self.assertEqual(store.status()["intent"],"run")
            app.button(key="cr_action_stop").click().run()
            self.assertEqual(store.status()["intent"],"off")
            self.good(app)
        self.send.assert_not_called()

    def test_completed_rejected_study_has_source_review_events_and_download(self):
        rid=self.new()
        self.run_job()
        app=self.open()
        self.good(app)
        app.button(key="cr_current_detail").click().run()
        self.good(app)
        self.assertTrue(any("def strategy" in x.value for x in app.code))
        self.assertEqual(len(app.dataframe[0].value),8)
        for label in ("資料與驗證","整輪復盤","研究過程","下載研究包"):
            app.segmented_control(key="cr_detail_"+rid).set_value(label).run()
            self.good(app)
        self.assertEqual(len(app.get("download_button")),3)
        for p in ("topics","reports","sources","settings"):
            app.pills(key="cr_page").set_value(p).run()
            self.good(app)
            if p=="reports":
                for q in ("研究方法","問研究紀錄","前瞻觀察","每日報告"):
                    app.segmented_control[0].set_value(q).run()
                    self.good(app)
        text,refs=insights.answer("為什麼失敗？")
        self.assertIn(rid,refs)
        self.assertIn(rid[-8:],text)
        text,refs=insights.answer("下一題是甚麼")
        self.assertIn("題",text)
        self.send.assert_not_called()

    def test_no_keys_in_inspection_or_exports(self):
        rid,w=self.writer()
        store.command("stop")
        self.run_job()
        state=insights.panel()
        from tests.test_strategy_rsi_workflow import KEY
        self.assertNotIn(KEY,str(state))
        app=self.open()
        self.assertNotIn(KEY,str(app.text))
        self.assertNotIn(KEY,str(app.caption))
        self.send.assert_not_called()

    def test_managed_job_is_read_only_in_old_studio(self):
        rid=self.new()
        app=AppTest.from_string(f"from winter_agents.strategy_rsi.ui import _record\n_record({rid!r})",default_timeout=15).run()
        self.good(app)
        self.assertFalse(set(b.label for b in app.button)&{"恢復研究","暫停","結束本題"})
        self.assertTrue(any("長期研究" in x.value for x in app.info))
        self.send.assert_not_called()
