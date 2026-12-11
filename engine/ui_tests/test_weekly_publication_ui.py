import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from early_winter.weekly_archive import list_reports, save_report


class WeeklyPublicationUI(unittest.TestCase):
    def test_published_edition_and_topic_routes(self):
        root = Path(__file__).resolve().parents[1]
        with TemporaryDirectory() as temp, patch.dict(os.environ, {
            "EARLY_WINTER_WEEKLY_DB":str(Path(temp)/"weekly.db"),
            "EARLY_WINTER_WORKBENCH_DB":str(Path(temp)/"workbench.db"),
            "EARLY_WINTER_KNOWLEDGE_DB":str(Path(temp)/"knowledge.db"),
            "NEWS_DATA_DIR":str(Path(temp)/"news"),"LLM_PROVIDER":"deepseek",
            "OPENAI_API_KEY":"","DEEPSEEK_API_KEY":"","OPENAI_BASE_URL":""
        }), patch("dotenv.load_dotenv",return_value=False):
            obs = {"id":"W-X","label":"測試指數","symbol":"TEST","unit":"點","metric":"close",
                   "asset_class":"equity","source":"source","source_url":"https://example.test",
                   "start_date":"2026-11-06","end_date":"2026-11-13","previous":100,"value":101,
                   "change":1,"change_unit":"%","history":[{"date":"2026-11-06","value":100},{"date":"2026-11-13","value":101}]}
            save_report({"title":"測試週報","week_end":"2026-11-13","markdown":"# 測試週報\n\n歷史觀測",
                         "summary":"測試週報","coverage":{},"themes":[],"opportunities":[],
                         "packet":{"observations":[obs]},"evidence":[obs]})
            app = AppTest.from_file(str(root/"workbench_app.py"),default_timeout=30)
            app.session_state["workspace"]="每週市場研報"
            app.run()
            self.assertFalse(app.exception,[e.message for e in app.exception])
            self.assertTrue(any("歷史觀測" in m.value for m in app.markdown))
            self.assertTrue(any(b.label=="根據封存證據撰稿" and b.disabled for b in app.button))
            self.assertTrue(any(i.label=="下載圖文版" for i in app.get("download_button")))
            self.assertEqual(len(list_reports()),1)
            next(b for b in app.button if b.label=="在 Agent 對話追問").click().run()
            self.assertFalse(app.exception,[e.message for e in app.exception])
            self.assertEqual(app.session_state["workspace"],"Agent 對話")
            self.assertEqual(app.session_state["weekly_chat_report"],list_reports()[0]["id"])

