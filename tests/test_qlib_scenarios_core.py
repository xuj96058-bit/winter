import unittest
from datetime import date, timedelta
from unittest.mock import patch

from winter_agents import qlib_scenarios as scenarios


class ScenarioValidationTests(unittest.TestCase):
    def setUp(self):
        first = date(2025, 1, 6)
        closed = {date(2025, 1, 20), date(2025, 2, 17)}
        dates = [first + timedelta(days=i) for i in range(54)]
        self.bars = {"SPY": [{"date": day.isoformat()} for day in dates if day.weekday() < 5 and day not in closed]}
        self.prices = patch.object(scenarios.qlib_portfolio_data, "load_portfolio_data", return_value=(self.bars, []))
        self.prices.start()
        self.addCleanup(self.prices.stop)
        self.row = dict(name="A", start_date="2025-02-10", end_date="2025-02-28", commission_bps=0, slippage_bps=5)

    def test_coverage_after_warmup_and_holidays(self):
        bounds = scenarios.metadata(as_of="2025-02-28")
        self.assertEqual(bounds["rebalance_dates"], ["2025-02-10", "2025-02-18", "2025-02-24"])
        self.assertEqual((bounds["split_first_end"], bounds["split_second_start"]), ("2025-02-14", "2025-02-18"))

    def test_invalid_settings_stop_before_any_worker(self):
        invalid = [[], [self.row] * 9, [self.row, dict(self.row, name=" a")],
                   [dict(self.row, commission_bps=float("nan"))], [dict(self.row, slippage_bps=101)],
                   [dict(self.row, commission_bps=True)], [dict(self.row, start_date="2025-02-09")],
                   [dict(self.row, end_date="2025-03-01")], [dict(self.row, end_date="bad")],
                   [dict(self.row, end_date="2025-02-09")],
                   [dict(self.row, start_date="2025-02-11", end_date="2025-02-17")],
                   [dict(self.row, unknown=1)]]
        with patch.object(scenarios, "run_worker") as worker:
            for case in invalid:
                with self.subTest(case=case), self.assertRaises(ValueError):
                    scenarios.run_scenarios(case)
            worker.assert_not_called()

    def test_all_scenarios_share_one_worker_with_independent_costs(self):
        second = dict(self.row, name="B", start_date=date(2025, 2, 12), slippage_bps=0, commission_bps=12.75)
        with patch.object(scenarios, "run_worker", return_value={"scenarios": [], "qlib_version": "0.9.7"}) as worker:
            output = scenarios.run_scenarios([self.row, second])
        worker.assert_called_once()
        self.assertEqual(output["initial_cash"], 100000)
        payload = worker.call_args.args[1]
        self.assertIs(payload["bars"], self.bars)
        self.assertEqual(payload["scenarios"], [self.row, dict(second, start_date="2025-02-12")])
