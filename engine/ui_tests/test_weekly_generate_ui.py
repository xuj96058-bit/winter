"""Click from an empty archive through an investigated issue, using test sources and a test writer."""
from datetime import date
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from early_winter.weekly_archive import list_reports, load_report, save_report


def weekly_page():
    from early_winter.workbench.weekly_ui import render_weekly
    render_weekly("deepseek", "deepseek-flash", "fixture-other-provider", True)


class GenerateWeeklyPageTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "weekly.db"
        self.enterContext(patch.dict(os.environ, {"EARLY_WINTER_WEEKLY_DB": str(self.path), "LLM_PROVIDER": "openai",
                                                  "OPENAI_BASE_URL": "", "OPENAI_API_KEY": ""}))
        self.collect = self.enterContext(patch("early_winter.weekly_workflow.generate_week", side_effect=self.base))
        self.lookups = self.enterContext(patch("early_winter.weekly_investigation._collect", return_value=([], [])))
        self.writer = self.enterContext(patch("early_winter.weekly_editor.run_analyst", side_effect=self.article))

    @staticmethod
    def base(week_end, **kwargs):
        report = {"week_end": week_end, "title": "數據觀測", "summary": "行情摘要", "markdown": "# 數據觀測",
                  "packet": {"observations": []}, "evidence": [{"id": "N", "title": "原始來源"}],
                  "themes": [], "coverage": {}, "opportunities": []}
        return load_report(save_report(report))

    @staticmethod
    def article(report, **kwargs):
        chart = {"title": "利率變動", "unit": "bp", "caption": "圖表說明", "evidence_ids": ["N"],
                 "points": [{"label": "利率", "value": 5}]}
        section = {"heading": "利率市場", "analysis": "觀察比較結果。", "charts": [chart], "evidence_ids": ["N"]}
        result = {**report, "edition_type": "analyst", "publication_format": "article-v1",
                  "title": "利率篇", "summary": "跨市場的判斷。", "parent_report_id": report["id"],
                  "weekly_editorial": {"editor": "analyst", "title": "利率篇", "sections": [section]}}
        return load_report(save_report(result)), {"estimated_upper_usd": 0.03}

    def page(self):
        app = AppTest.from_function(weekly_page, default_timeout=30)
        app.run()
        self.assertFalse(app.exception, [e.message for e in app.exception])
        return app

    @staticmethod
    def button(app, label):
        return next(b for b in app.button if b.label == label)

    def test_entered_key_generates_article_and_exact_handoff(self):
        app = self.page()
        self.assertTrue(self.button(app, "生成完整研究週報").disabled)
        self.assertFalse(self.button(app, "只生成數據版").disabled)
        app.text_input(key="weekly_openai_key").set_value("fixture-entered").run()
        self.assertFalse(self.button(app, "生成完整研究週報").disabled)
        app.date_input[0].set_value(date(2025, 4, 4))
        next(i for i in app.checkbox if i.label == "連線蒐集公開行情及同期資料").uncheck()
        self.button(app, "生成完整研究週報").click().run()
        self.assertFalse(app.exception, [e.message for e in app.exception])
        self.assertEqual(self.collect.call_args.args[0], "2025-04-04")
        self.assertFalse(self.lookups.call_args.kwargs["allow_network"])
        self.assertEqual(self.writer.call_args.kwargs["api_key"], "fixture-entered")
        final = app.selectbox(key="weekly_saved_edition").value
        self.assertEqual(load_report(final)["edition_type"], "analyst")
        self.assertTrue(any("觀察比較結果" in m.value for m in app.markdown))
        self.assertTrue(app.get("vega_lite_chart"))
        self.assertTrue(any(b.label == "下載 PDF" for b in app.get("download_button")))
        self.button(app, "到「發現機會」核查").click().run()
        self.assertEqual(app.session_state["weekly_sector_report"], final)
        self.assertEqual(self.writer.call_count, 1)
        self.assertEqual(len(list_reports()), 3)
        self.assertNotIn(b"fixture-entered", self.path.read_bytes())

    def test_isolated_server_fallback_and_recovery_on_model_failure(self):
        self.writer.side_effect = RuntimeError("fixture provider failure")
        with patch.dict(os.environ, {"OPENAI_API_KEY": "fixture-openai-server"}):
            app = self.page()
            self.assertFalse(self.button(app, "生成完整研究週報").disabled)
            self.button(app, "生成完整研究週報").click().run()
        self.assertFalse(app.exception, [e.message for e in app.exception])
        self.assertEqual(self.writer.call_args.kwargs["api_key"], "fixture-openai-server")
        saved = load_report(app.selectbox(key="weekly_saved_edition").value)
        self.assertEqual(saved["edition_type"], "research")
        self.assertTrue(any("模型撰稿未完成" in w.value for w in app.warning))
        self.assertEqual(len(list_reports()), 2)
