"""Native trace interactions with real catalog/store code and isolated artifacts."""
import csv
from datetime import date
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))
HAS_UI = all(importlib.util.find_spec(name) is not None for name in ("streamlit", "plotly"))
if HAS_UI:
    from streamlit.testing.v1 import AppTest
    from early_winter.workbench.trace import selection_interval
from memory_training.knowledge_store import KnowledgeStore


def write_csv(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


@unittest.skipUnless(HAS_UI, "Optional workbench UI dependencies are not installed")
class TraceUITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="trace-ui-", dir=ROOT / "tests")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.ident = "runs/replay/primary"
        self.account = self.root / self.ident
        write_csv(self.account / "curve.csv", [
            {"date": "2025-01-01", "equity": 100, "candidate_id": "h001"},
            {"date": "2025-01-02", "equity": 120, "candidate_id": "h001"},
            {"date": "2025-01-03", "equity": 90, "candidate_id": "h002"},
            {"date": "2025-01-06", "equity": 96, "candidate_id": "h002"},
        ])
        write_csv(self.account / "holdings.csv", [
            {"date": "2025-01-02", "code": "US.A", "quantity": 1},
            {"date": "2025-01-03", "code": "US.B", "quantity": 2},
        ])
        write_csv(self.account / "decisions.csv", [
            {"date": "2025-01-02", "reason": "previous signal", "candidate_id": "h001"},
            {"date": "2025-01-03", "reason": "next signal", "candidate_id": "h002"},
        ])
        write_csv(self.account / "fills.csv", [
            {"date": "2025-01-03", "code": "US.B", "signal_date": "2025-01-02", "quantity": 2},
        ])
        (self.account / "validation_metrics.json").write_text(json.dumps({"total_return": .06667}), encoding="utf-8")
        self.db = self.root / "knowledge.db"
        self.store = KnowledgeStore(self.db)

    def app(self):
        script = f'''
import sys
from pathlib import Path
sys.path.insert(0, {str(ROOT)!r})
sys.path.insert(0, {str(ROOT / "src")!r})
import streamlit as st
from early_winter.workbench.trace import show_trace
from memory_training.experiment_catalog import ExperimentCatalog
from memory_training.knowledge_store import KnowledgeStore
def navigate(page, **state):
    st.session_state["last_navigation"] = {{"page": page, **state}}
show_trace(ExperimentCatalog(Path({str(self.root)!r})), KnowledgeStore(Path({str(self.db)!r})), navigate)
'''
        app = AppTest.from_string(script, default_timeout=30).run()
        self.clean(app)
        return app

    def clean(self, app):
        self.assertFalse(app.exception, [item.message for item in app.exception])

    def test_saved_validation_and_full_curve_remain_distinct(self):
        app = self.app()
        metrics = {item.label: item.value for item in app.metric}
        self.assertEqual(metrics["完整曲線累計報酬"], "-4.00%")
        self.assertEqual(metrics["完整曲線最大回撤"], "-25.00%")
        self.assertEqual(app.date_input(key="ew_trace_start").value, date(2025, 1, 2))
        self.assertEqual(app.date_input(key="ew_trace_end").value, date(2025, 1, 3))
        self.assertTrue(any("0.06667" in item.value for item in app.json))
        self.assertEqual(len(app.get("plotly_chart")), 1)
        self.assertTrue(any("沒有保存可辨識" in item.value for item in app.info))

    def test_interval_filters_positions_and_retains_prior_signal_decisions(self):
        app = self.app()
        app.date_input(key="ew_trace_start").set_value(date(2025, 1, 3)).run()
        self.clean(app)
        metrics = {item.label: item.value for item in app.metric}
        self.assertEqual(metrics["對應歷史前高"], "2025-01-02")
        self.assertEqual(metrics["區間報酬"], "-25.00%")
        self.assertEqual(list(app.dataframe[0].value["code"]), ["US.B"])
        self.assertTrue(any(item.value == "此區間實際候選版本：h002" for item in app.text))
        app.button_group(key="ew_trace_table").set_value("decisions").run()
        self.clean(app)
        self.assertTrue(any("previous signal" in list(frame.value.get("reason", [])) for frame in app.dataframe))
        app.button(key="ew_trace_worst").click().run()
        self.clean(app)
        self.assertEqual(app.date_input(key="ew_trace_start").value, date(2025, 1, 2))

    def test_invalid_interval_and_missing_archive_details_are_explicit(self):
        (self.account / "holdings.csv").unlink()
        app = self.app()
        self.assertTrue(any("持倉明細未包含" in item.value for item in app.warning))
        app.date_input(key="ew_trace_start").set_value(date(2025, 1, 6)).run()
        self.clean(app)
        self.assertTrue(any("開始日期不能晚於" in item.value for item in app.error))

    def test_knowledge_links_and_deleted_source_keep_experiment_results(self):
        source = self.store.import_source("sample.txt", "private source excerpt".encode(), title="Sample book")
        memory = self.store.source_detail(source["id"])["memories"][0]
        evidence = self.store.add_evidence(memory["id"], self.ident, "counter", "private evidence summary")
        before = (self.account / "curve.csv").read_bytes()
        app = self.app()
        self.assertTrue(any("事後補充" in item.value for item in app.caption))
        app.button(key="ew_trace_memory_" + str(evidence["id"])).click().run()
        self.clean(app)
        self.assertEqual(app.session_state["last_navigation"], {"page": "記憶追溯", "ew_memory_id": memory["id"]})
        app.button(key="ew_trace_source_" + str(evidence["id"]) + "_" + source["id"]).click().run()
        self.assertEqual(app.session_state["last_navigation"]["ew_source_id"], source["id"])
        self.store.delete_source(source["id"])
        app.run()
        self.clean(app)
        self.assertTrue(any("來源已刪除" in item.value for item in app.warning))
        self.assertNotIn("private", " ".join(item.value for item in app.text))
        self.assertEqual(before, (self.account / "curve.csv").read_bytes())

    def test_chart_selection_dates_are_bounded_to_saved_curve(self):
        days = ["2025-01-02", "2025-01-03"]
        event = {"selection": {"points": [{"customdata": "2025-01-03"}, {"x": "2025-01-02"}, {"x": "2099-01-01"}]}}
        self.assertEqual(selection_interval(event, days), (date(2025, 1, 2), date(2025, 1, 3)))
        self.assertIsNone(selection_interval({"selection": {"points": [{"x": "2099-01-01"}]}}, days))

    def test_click_and_box_modes_use_separate_plotly_selection_states(self):
        app = self.app()
        initial = app.get("plotly_chart")[0]
        self.assertEqual(json.loads(initial.proto.spec)["layout"]["dragmode"], "pan")
        self.assertEqual(json.loads(initial.proto.spec)["layout"]["hovermode"], "closest")
        self.assertEqual(list(initial.proto.selection_mode), [0])
        app.button_group(key="ew_trace_chart_mode").set_value("box").run()
        self.clean(app)
        boxed = app.get("plotly_chart")[0]
        self.assertEqual(json.loads(boxed.proto.spec)["layout"]["dragmode"], "select")
        self.assertEqual(list(boxed.proto.selection_mode), [1])
        self.assertNotEqual(initial.proto.id, boxed.proto.id)

    def test_original_research_citations_and_followup_feedback_are_distinct(self):
        state = {"arms": {"distilled": {"rounds": [
            {"number": 1, "memories": [
                {"memory_id": "original-a", "raw": "actually cited original", "draft": {}},
                {"memory_id": "original-b", "raw": "available but not cited", "draft": {}},
            ], "records": [{"candidate_id": "replay", "status": "evaluated",
                            "proposal": {"memory_ids": ["original-a"], "hypothesis": "saved hypothesis"},
                            "outcome_import": {"events": [{"event_id": "feedback-a"}]}}]},
            {"number": 2, "memories": [{"memory_id": "feedback-a", "raw": "followup experiment memory", "draft": {}}], "records": []},
        ]}}}
        (self.account.parent / "research_state.json").write_text(json.dumps(state), encoding="utf-8")
        app = self.app()
        selector = app.selectbox(key="ew_trace_research_" + self.ident)
        self.assertTrue(any("候選已引用" in value for value in selector.options))
        self.assertTrue(any("未見引用" in value for value in selector.options))
        self.assertTrue(any(item.value == "actually cited original" for item in app.text))
        self.assertTrue(any(item.value == "followup experiment memory" for item in app.text))
        selector.select(1).run()
        self.clean(app)
        self.assertTrue(any(item.value == "available but not cited" for item in app.text))


if __name__ == "__main__":
    unittest.main()
