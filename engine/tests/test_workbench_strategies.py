"""Strategy descriptions trace saved rules; artifact paths stay inside their run."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from early_winter.workbench import data
from early_winter.workbench import strategies_data as strategies


class StrategyDataTests(unittest.TestCase):
    def test_round_diff_uses_actual_feedback_and_unique_same_pattern(self):
        previous = {"id": "first", "round": 1, "feedback_note_id": 130,
                    "strategy": {"pattern": {"name": "hammer"}, "trend": {"max_return": -.03}}}
        unrelated = {"id": "other", "round": 1, "feedback_note_id": 132,
                     "strategy": {"pattern": {"name": "morning_star"}}}
        current = {"id": "second", "round": 2, "previous_feedback_ids": [130, 132],
                   "strategy": {"pattern": {"name": "hammer"}, "trend": {"max_return": -.01}}}
        result = strategies.compare_research_round({"strategies": [previous, unrelated, current]}, current)
        self.assertEqual([row["id"] for row in result["consumed"]], ["first", "other"])
        self.assertEqual(result["predecessor"]["id"], "first")
        self.assertEqual(result["changes"], [{"field": "trend.max_return", "label": "形態前報酬上限", "before": -.03, "after": -.01}])
        self.assertEqual(strategies.parameter_text("trend.max_return", -.03), "-3.00%")
        current["previous_feedback_ids"] = [132]
        self.assertIsNone(strategies.compare_research_round({"strategies": [previous, unrelated, current]}, current)["predecessor"])

    def test_all_legacy_versions_load_their_actual_primary_case(self):
        for version, primary in {"v1": "rules", "v2": "walk_forward", "v3": "weighted_search", "v4": "primary"}.items():
            with self.subTest(version=version):
                self.assertEqual(strategies.legacy_detail(ROOT, version)["focus"]["id"], primary)

    def test_v4_uses_actual_frozen_candidates_and_shadow_factors(self):
        detail = strategies.legacy_detail(ROOT, "v4")
        self.assertEqual(detail["focus"]["id"], "primary")
        self.assertAlmostEqual(detail["focus"]["total_return"], .5325414725227726)
        self.assertEqual([row["candidate_id"] for row in detail["selections"]], ["h002"] * 3 + ["h006"] * 2)
        self.assertEqual([row["parameters"]["enable_boost"] for row in detail["selections"]], [False] * 3 + [True] * 2)
        self.assertEqual(len(detail["factors"]), 6)
        self.assertIn("不是直接選股", detail["factors"][0]["usage"])

    def test_catalog_counts_saved_strategies_not_experiments(self):
        with patch.object(strategies, "book_runs", return_value=[]):
            rows, _ = strategies.catalog(ROOT, data.list_experiments(ROOT), None)
        self.assertEqual({row["id"] for row in rows}, {"legacy-v1", "legacy-v2", "legacy-v3", "legacy-v4"})

    def test_deleted_source_hides_title_and_hypothesis_but_retains_numeric_result(self):
        run = {"run_id": "run1", "status": "deleted", "strategies": [{"id": "s1", "name": "Private title",
               "hypothesis": "Private source claim", "evaluation": {"metrics": {"total_return": .1}}}]}
        with patch.object(strategies, "book_runs", return_value=[run]):
            rows, _ = strategies.catalog(ROOT, [], None)
        self.assertEqual(len(rows), 1)
        self.assertNotIn("Private", rows[0]["name"] + rows[0]["summary"])
        self.assertFalse(rows[0]["source_current"])
        self.assertEqual(rows[0]["record"]["evaluation"]["metrics"]["total_return"], .1)

    def test_framework_is_escaped_deterministic_svg(self):
        value = strategies.framework_svg('<script>alert("x")</script>', [("A&B", "<unsafe>\nnext line")])
        self.assertNotIn("<script>", value)
        self.assertIn("&lt;script&gt;", value)
        self.assertIn("A&amp;B", value)
        self.assertEqual(value, strategies.framework_svg('<script>alert("x")</script>', [("A&B", "<unsafe>\nnext line")]))

    def test_curve_loader_rejects_cross_run_and_parent_paths(self):
        for path in ["runs/other/primary/curve.csv", "runs/run1/../../secret.csv", "C:/outside.csv", "//server/share.csv"]:
            with self.subTest(path=path), self.assertRaises(data.ArtifactError):
                strategies.artifact_path(ROOT, "run1", path)
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as folder:
            root = Path(folder)
            case = root / "runs" / "run1" / "case"
            case.mkdir(parents=True)
            curve = case / "curve.csv"
            curve.write_text("date,equity\n2025-01-01,100\n2025-01-02,101\n", encoding="utf-8")
            result = strategies.load_numeric_table(root, "run1", "runs/run1/case/curve.csv", "curve")
            self.assertEqual(result.equity.tolist(), [100, 101])
            curve.write_text("date,equity\n2025-01-01,100\n2025-01-01,101\n", encoding="utf-8")
            with self.assertRaises(data.ArtifactError):
                strategies.load_numeric_table(root, "run1", "runs/run1/case/curve.csv", "curve")


if __name__ == "__main__":
    unittest.main()
