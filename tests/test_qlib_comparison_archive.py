from concurrent.futures import ThreadPoolExecutor
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from winter_agents.department_workflow import DepartmentWorkflow


class ComparisonArchiveTests(unittest.TestCase):
    def test_simultaneous_completions_reopen_one_immutable_result(self):
        result = {"scenarios": [{"name": "Baseline", "start": "2026-01-12"}]}
        with TemporaryDirectory() as directory:
            archive = DepartmentWorkflow(directory)
            with patch("winter_agents.qlib_scenarios.run_scenarios", return_value=result):
                with ThreadPoolExecutor(max_workers=2) as pool:
                    first, second = list(pool.map(archive.compare_scenarios, [[], []]))
            self.assertEqual(first, second)
            reopened = DepartmentWorkflow(directory)
            self.assertEqual(reopened.get_scenario_comparison(first["id"]), first)
            self.assertEqual(reopened.list_scenario_comparisons(), [
                {"id": first["id"], "created_at": first["created_at"], "scenario_names": ["Baseline"]}])
            with patch("winter_agents.qlib_scenarios.run_scenarios", side_effect=ValueError("no session")):
                with self.assertRaises(ValueError):
                    reopened.compare_scenarios([])
            self.assertEqual(len(reopened.list_scenario_comparisons()), 1)
