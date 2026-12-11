import json
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest
from winter_agents.department_results import list_department_results


APP = Path(__file__).resolve().parents[1] / "engine/winter_app.py"


class DepartmentResultsTests(unittest.TestCase):
    def test_result_index_uses_saved_stages_and_attributed_assistant_answers(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.executescript("""CREATE TABLE conversations(id, title);
            CREATE TABLE jobs(id, question, status, conversation_id, created_at, finished_at, routing, options, result);
            INSERT INTO conversations VALUES ('c', 'Research'), ('d', 'Separate topic');""")
        def add(key, result, routing=None, options=None, cid="c"):
            db.execute("INSERT INTO jobs VALUES (?,?,'completed',?,'','',?,?,?)",
                       (key, key, cid, json.dumps(routing or {}), json.dumps(options or {}), json.dumps(result)))
        add("joint", {"a1": {"summary": "report"}, "a3": {"summary": "backtest"}})
        add("greeting", {"chat": "Hello"})
        add("metrics", {"chat": "5%"}, {"intent": "backtest_metrics"})
        add("reference", {"chat": "references"}, {"intent": "sources", "reference_job_id": "joint"})
        add("wrong-topic", {"chat": "sources"}, {"intent": "sources", "reference_job_id": "joint"}, cid="d")
        add("archived", {"chat": {"type": "archive_followup"}}, {"intent": "archive_lookup"},
            {"continue_archive_id": "report-12"})
        add("draft", {"strategy_draft": {"summary": "rules"}})
        add("partial", {"a1": {"status": "incomplete"}})
        add("comparison", {"chat": {"type": "qlib_comparison"}})
        add("empty", {})
        def index(dept):
            return {r["id"]: r["stages"] for r in list_department_results(db, dept)}
        self.assertEqual(index("research"), {"partial": ["a1"], "archived": ["chat"],
                                             "reference": ["chat"], "joint": ["a1"]})
        self.assertEqual(index("strategy"), {"comparison": ["chat"], "draft": ["strategy_draft"],
                                             "reference": ["chat"], "metrics": ["chat"], "joint": ["a3"]})
        self.assertFalse(index("risk"))

    def test_market_home_shows_questions_archives_and_actual_agent_profiles(self):
        from early_winter.analyst_roster import ANALYST_PROFILES
        from winter_agents import chat_ui
        job = dict(id="j", conversation_id="c", created_at="2026-12-01", status="completed",
                   question="Which filing?", topic="Market topic", stages=["a1"],
                   result={"a1": {"summary": "Original market answer"}, "a3": {"summary": "Other department"}})
        archive = dict(id="r", title="Prior market report", department="投資分析部", kind="已保存研報",
                       as_of="2026-12-01", summary="Archived conclusion")
        def api(path):
            if path.endswith("?department=research"):
                return [job]
            if path == "/api/v1/jobs/j":
                return job
            if path.endswith("/archives"):
                return [archive, dict(archive, id="s", title="Strategy archive", department="策略開發部")]
            if path.endswith("/archives/r"):
                return archive
            return []
        self.enterContext(patch.object(chat_ui, "_api", side_effect=api))
        self.enterContext(patch("winter_agents.vibe_decay_watch_ui.watch_tick"))
        app = AppTest.from_file(str(APP), default_timeout=45)
        app.query_params["view"] = "department-research"
        app.run()
        self.assertFalse(app.exception)
        self.assertEqual(app.title[0].value, "市場研究部")
        from early_winter.workbench.navigation import DEPARTMENT_TITLES
        for title in DEPARTMENT_TITLES:
            self.assertEqual(app.sidebar.button(key="workspace-destination-" + title).label, title)
        self.assertIn("Original market answer", [m.value for m in app.markdown])
        self.assertNotIn("Other department", [m.value for m in app.markdown])
        app.segmented_control(key="dept-results-research-mode").set_value("archives").run()
        self.assertEqual(len(app.selectbox(key="winter_archived_result").options), 1)
        self.assertIn("Archived conclusion", [m.value for m in app.markdown])
        app.segmented_control(key="market-section").set_value("team").run()
        self.assertFalse(app.exception)
        rows = app.dataframe[0].value
        self.assertEqual(list(rows.iloc[:, 1]), [p["focus"] for p in ANALYST_PROFILES.values()])
        app.selectbox(key="lang").set_value("English").run()
        self.assertEqual(list(app.dataframe[0].value.iloc[:, 1]), [p["focus_en"] for p in ANALYST_PROFILES.values()])
