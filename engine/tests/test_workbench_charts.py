"""Check chart rebasing against known account marks, including boundaries."""
import sys
from pathlib import Path
import unittest
import importlib.util

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
HAS_PLOTLY = importlib.util.find_spec("plotly") is not None
if HAS_PLOTLY:
    from early_winter.workbench.charts import monthly_returns, window_curve


@unittest.skipUnless(HAS_PLOTLY, "Install requirements-ui.txt for workbench chart tests")
class ChartCalculationTests(unittest.TestCase):
    def test_selected_window_includes_previous_close_return_and_drawdown(self):
        curve = pd.DataFrame({"date": ["2025-01-30", "2025-01-31", "2025-02-03"], "equity": [100, 90, 99]})
        result = window_curve(curve, "2025-01-31", "2025-02-03")
        self.assertEqual(list(result.normalized), [90, 99])
        self.assertAlmostEqual(result.drawdown.iloc[0], -10)
        self.assertAlmostEqual(result.daily_return.iloc[0], -.1)
        self.assertTrue(result.attrs["has_prior_mark"])
        months = monthly_returns(result)
        self.assertAlmostEqual(months.loc[2025, 1], -10)
        self.assertAlmostEqual(months.loc[2025, 2], 10)

    def test_missing_previous_mark_does_not_invent_return(self):
        result = window_curve(pd.DataFrame({"date": ["2025-01-01", "2025-01-02"], "equity": [90, 99]}))
        self.assertEqual(result.daily_return.iloc[0], 0)
        self.assertEqual(result.normalized.iloc[0], 100)
        self.assertFalse(result.attrs["has_prior_mark"])

    def test_duplicate_dates_rejected_and_empty_window_supported(self):
        with self.assertRaises(ValueError):
            window_curve(pd.DataFrame({"date": ["2025-01-01"] * 2, "equity": [100, 101]}))
        self.assertTrue(window_curve(pd.DataFrame({"date": ["2025-01-01"], "equity": [100]}), "2026-01-01").empty)


if __name__ == "__main__":
    unittest.main()
