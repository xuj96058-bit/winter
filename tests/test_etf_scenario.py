"""Independent arithmetic and the separately scored ETF benchmark examples."""
from decimal import Decimal as D, localcontext
import json
from pathlib import Path
import unittest

from winter_agents.etf_scenario import calculate


class ETFScenarioTests(unittest.TestCase):
    def test_five_frozen_etf_examples(self):
        path = Path(__file__).resolve().parents[1] / "research_eval" / "etf_cases.json"
        questions = json.loads(path.read_text(encoding="utf-8"))
        bull = calculate([100], [2], [-10, 10])
        bear = calculate([100], [-2], [-10, 10])
        mixed = calculate([35, 15], [2, -2], [0])
        one_day = calculate([60], [-2], [-10])
        results = [bull["funds_pct"][0], bear["spread_pp"][0], mixed["net_pct"],
                   mixed["gross_pct"], one_day["portfolio_pct"]]
        self.assertEqual(results, [-4, -3, 40, 100, 12])
        self.assertEqual(results, [q["answer"] for q in questions])
        self.assertEqual([q["unit"] for q in questions], ["%", "百分點", "%", "%", "%"])

    def test_funds_reset_daily_but_portfolio_does_not(self):
        # On two +10% days the initial 25/25 stakes grow to 36 and 16.
        # Cash stays 50. Rebalancing stakes daily would incorrectly give 0%.
        actual = calculate([25, 25], [2, -2], [10, 10])
        self.assertEqual(actual, dict(net_pct=0, gross_pct=100, index_pct=21,
                                      funds_pct=[44, -36], portfolio_pct=2, spread_pp=[23, -57]))
        for value in actual.values():
            for part in value if isinstance(value, list) else [value]:
                self.assertIsInstance(part, D)

    def test_fractional_exposures_and_unchanged_inputs(self):
        weights, multiples, path = [12.5, "37.5"], [D("-1.5"), ".5"], [4, -5]
        with localcontext() as context:
            context.prec = 3
            result = calculate(weights, multiples, path)
        self.assertEqual((result["gross_pct"], result["net_pct"]), (D("37.5"), 0))
        self.assertEqual(result["index_pct"], D("-1.2"))
        self.assertEqual(result["funds_pct"], [D("1.05"), D("-0.55")])
        self.assertEqual(result["portfolio_pct"], D("-0.075"))
        self.assertEqual((weights, multiples, path), ([12.5, "37.5"], [D("-1.5"), ".5"], [4, -5]))

    def test_cash_only_and_path_near_wipeout(self):
        result = calculate((0,), (-2,), ("49.99999999999999999999",))
        self.assertEqual(result["portfolio_pct"], 0)
        self.assertEqual(result["funds_pct"], [D("-99.99999999999999999998")])
        self.assertEqual(calculate([100], [1], [150])["portfolio_pct"], 150)

    def test_all_funds_and_the_index_must_survive_every_day(self):
        for multiple, path in [(-2, [50]), (-2, [51]), (2, [1, -50, 100]),
                               (3, [-34]), (-1, [-100]), (0.5, [-101])]:
            with self.subTest(multiple=multiple, path=path), self.assertRaises(ValueError):
                calculate([50], [multiple], path)

    def test_illegal_allocations_or_shape(self):
        for inputs in [([], [], [0]), ([100], [1], []), ([1, 2], [1], [0]),
                       ([1], [0], [0]), ([-1, 2], [1, 1], [0]), ([100, ".00001"], [1, 1], [0]),
                       (None, [1], [0]), ([50], "2", [0]), ([50], [2], {0})]:
            with self.subTest(inputs=inputs), self.assertRaises(ValueError):
                calculate(*inputs)

    def test_unsafe_numbers_in_every_input(self):
        for bad in [None, True, False, float("nan"), float("inf"), "-Infinity",
                    D("sNaN"), "", "5%", "1_0", "1,00", "1e999999999", object()]:
            for pos in range(3):
                args = [[25], [2], [-10]]
                args[pos] = [bad]
                with self.subTest(value=bad, pos=pos), self.assertRaises(ValueError):
                    calculate(*args)


if __name__ == "__main__":
    unittest.main()
