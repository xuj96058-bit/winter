"""Meaningful artifact adaptation and path-boundary checks using tiny fixtures."""
from pathlib import Path
import json
import tempfile
import unittest

from early_winter.workbench.data import (
    ArtifactError, build_context, list_experiments, load_curve, load_experiment, load_table,
)


class WorkbenchDataTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def write(self, path, value):
        path = self.root / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value,
                        encoding="utf-8")

    def summary(self):
        self.write("runs/example/summary.json", {
            "validation_start": "2026-01-02", "validation_end": "2026-01-05",
            "comparison": [{"case": "primary", "total_return": .1, "sharpe": 1.2, "max_drawdown": -.05},
                           {"case": "fixed_half", "total_return": .08}],
            "fold_comparison": [{"case": "primary", "sharpe": -696.6}],
        })
        self.write("runs/example/primary/curve.csv", "date,equity,cash\n2026-01-05,110,10\n2026-01-02,100,20\n")

    def test_stage_comparison_and_curve_preserve_numbers(self):
        self.summary()
        data = load_experiment(self.root, "runs/example")
        self.assertEqual(data["cases"][0]["total_return"], .1)
        self.assertIsNone(data["cases"][1]["sharpe"])
        self.assertTrue(data["cases"][0]["curve_available"])
        self.assertFalse(data["cases"][1]["curve_available"])
        self.assertTrue(any("極端 Sharpe" in w for w in data["warnings"]))
        curve = load_curve(self.root, "runs/example", "primary")
        self.assertEqual(curve.equity.tolist(), [100, 110])
        self.assertEqual(curve.date.iloc[0].strftime("%Y-%m-%d"), "2026-01-02")
        self.assertTrue(load_table(self.root, "runs/example", "primary", "fills").empty)

    def test_stage1_child_summaries_and_shallow_catalog(self):
        self.write("runs/first/acceptance.json", {"passed": True})
        self.write("runs/first/baseline/summary.json", {"total_return": .5, "costs": 12, "start": "2026-01-01", "end": "2026-02-01"})
        self.write("runs/first/training/candidate/summary.json", {"total_return": 100})
        entries = list_experiments(self.root)
        self.assertEqual(len(entries), 1)
        data = load_experiment(self.root, "runs/first")
        self.assertEqual(data["case_count"], 1)
        self.assertEqual(data["cases"][0]["total_costs"], 12)
        self.assertEqual(data["start"], "2026-01-01")

    def test_research_state_adapts_rounds_and_ignores_absolute_paths(self):
        self.write("research_history/loop/research_state.json", {
            "initial": {"candidate_id": "initial-h006", "metrics": {"sharpe": 1.9},
                        "validation_start": "2026-01-01", "validation_end": "2026-02-01"},
            "baselines": {"fixed_half": {"sharpe": 1.5}},
            "api_summary": {"cost_usd": None, "calls_completed": 4, "session_requests_dir": "C:/private"},
            "arms": {"distilled": {"rounds": [{"number": 1, "records": [{
                "candidate_id": "distilled-r01-c01", "status": "not_eligible",
                "evaluation": {"artifact_dir": "C:/outside/secret", "metrics": {"sharpe": 1.6}},
                "assessment": {"eligible": False, "checks": {"sharpe_gain": False}},
                "proposal": {"hypothesis": "待驗證假設"},
            }]}]}},
        })
        self.write("research_history/loop/candidates/distilled-r01-c01/primary/curve.csv", "date,equity\n2026-01-01,100\n")
        data = load_experiment(self.root, "research_history/loop")
        self.assertEqual(data["case_count"], 3)
        self.assertEqual(data["rounds"][0]["hypothesis"], "待驗證假設")
        self.assertIsNone(data["api_summary"]["cost_usd"])
        self.assertNotIn("session_requests_dir", data["api_summary"])
        self.assertTrue(data["cases"][-1]["curve_available"])
        self.assertFalse(data["cases"][0]["curve_available"])

    def test_context_only_selected_cases_is_bounded_valid_json(self):
        self.summary()
        context = build_context(self.root, "runs/example", ["primary"], max_chars=1800)
        value = json.loads(context)
        self.assertEqual([row["id"] for row in value["cases"]], ["primary"])
        self.assertIn("不是未見資料", value["evidence_status"])
        self.assertLessEqual(len(context), 1800)
        with self.assertRaises(ArtifactError):
            build_context(self.root, "runs/example", ["nonexistent"])

    def test_context_truncates_structure_without_cutting_json(self):
        self.summary()
        summary = json.loads((self.root / "runs/example/summary.json").read_text())
        summary["comparison"] = [{"case": f"case{i}", "total_return": i / 100} for i in range(30)]
        self.write("runs/example/summary.json", summary)
        context = build_context(self.root, "runs/example", max_chars=1000)
        self.assertLessEqual(len(context), 1000)
        self.assertTrue(json.loads(context)["context_truncated"])

    def test_path_traversal_and_unknown_case_are_rejected(self):
        self.summary()
        for bad in ("../secrets", "runs/../example", "C:/secret", "runs/example/primary", "runs/../../secret", "runs\\.."):
            with self.subTest(bad=bad), self.assertRaises(ArtifactError):
                load_experiment(self.root, bad)
        for case in ("../secret", "C:\\secret", "unknown"):
            with self.subTest(case=case), self.assertRaises(ArtifactError):
                load_curve(self.root, "runs/example", case)
        with self.assertRaises(ArtifactError):
            load_table(self.root, "runs/example", "primary", "../secret")

    def test_malformed_json_remains_visible_in_catalog(self):
        self.write("runs/bad/summary.json", "not json")
        entry = list_experiments(self.root)[0]
        self.assertEqual(entry["id"], "runs/bad")
        self.assertTrue(entry["errors"])
        with self.assertRaises(ArtifactError):
            load_experiment(self.root, "runs/bad")

    def test_wrong_comparison_shape_is_an_artifact_error(self):
        for comparison in (None, {}, "invalid", ["not a record"]):
            with self.subTest(comparison=comparison):
                self.write("runs/bad/summary.json", {"comparison": comparison})
                self.assertTrue(list_experiments(self.root)[0]["errors"])
                with self.assertRaises(ArtifactError):
                    load_experiment(self.root, "runs/bad")

    def test_wrong_nested_research_arrays_are_artifact_errors(self):
        bad_states = [
            {"initial": None}, {"arms": []}, {"baselines": {"baseline": None}},
            {"arms": {"distilled": {"rounds": None}}},
            {"arms": {"distilled": {"rounds": [{"records": {}}]}}},
            {"arms": {"distilled": {"rounds": [{"records": [{"evaluation": None}]}]}}},
            {"arms": {"distilled": {"rounds": [{"records": [{"candidate_id": "test", "evaluation": {"metrics": []}}]}]}}},
        ]
        for state in bad_states:
            with self.subTest(state=state):
                self.write("research_history/bad/research_state.json", state)
                with self.assertRaises(ArtifactError):
                    load_experiment(self.root, "research_history/bad")

    def test_bad_equity_duplicate_dates_and_nonfinite_metrics(self):
        self.summary()
        for text in ("date,equity\n2026-01-01,0\n", "date,equity\n2026-01-01,inf\n",
                     "date,equity\n2026-01-01,100\n2026-01-01,110\n", "date,other\n2026-01-01,1\n"):
            self.write("runs/example/primary/curve.csv", text)
            with self.assertRaises(ArtifactError):
                load_curve(self.root, "runs/example", "primary")
        self.write("runs/example/summary.json", {"comparison": [{"case": "primary", "sharpe": float("nan")} ]})
        self.assertIsNone(load_experiment(self.root, "runs/example")["cases"][0]["sharpe"])


if __name__ == "__main__":
    unittest.main()
