"""Price maturity and immutable failure feedback through the production workflow."""
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "tests")]
from test_sector_opportunities import source, candidate, output, pricing, METHODS
from early_winter.sector_opportunities import OpportunityStore, run_cycle
from early_winter.sector_pricing import normalise_prices, evaluate_case, record_matured_reviews


class SectorTrackingTests(unittest.TestCase):
    def test_failed_absolute_return_is_reviewed_once_only_after_horizon_close(self):
        with tempfile.TemporaryDirectory() as folder, OpportunityStore(Path(folder) / "sector.db") as store:
            result = run_cycle([source()], "2022-03-01T00:00:00Z", lambda **kw: output(candidate(horizon_days=30)),
                               METHODS, store, pricing=pricing(), method_validator=lambda ctx: ctx == METHODS)
            case = result["candidates"][0]
            prices = normalise_prices({s: [{"date": "2022-03-02", "close": p},
                {"date": "2022-03-31", "close": p*.95}, {"date": "2022-04-01", "close": p*.90}]
                for s,p in (("XLI",100),("SPY",200))})
            self.assertEqual(record_matured_reviews(store, prices, as_of="2022-04-01T19:59:59Z"), 0)
            self.assertEqual(record_matured_reviews(store, prices, as_of="2022-04-01T20:00:00Z"), 1)
            self.assertEqual(record_matured_reviews(store, prices, as_of="2022-05-01T00:00:00Z"), 0)
            review = store.reviews(case["case_id"])[0]
            self.assertTrue(review["requires_failure_review"])
            self.assertEqual(review["cause"], "unknown")
            self.assertEqual(review["outcome"]["price_return_pct"], -10)
            self.assertFalse(review["outcome"]["absolute_price_success"])
            self.assertEqual(store.get_case(case["case_id"])["hypothesis"], case["hypothesis"])

    def test_underweight_is_relative_observation_not_fabricated_short_profit(self):
        prices = normalise_prices({"XLI": [{"date":"2022-03-02","close":100},{"date":"2022-04-01","close":90}],
                                   "SPY": [{"date":"2022-03-02","close":100},{"date":"2022-04-01","close":80}]})
        case={"sector":"industrials","proxy":"XLI","as_of":"2022-03-01T00:00:00Z","direction":"underweight","horizon_days":30}
        result=evaluate_case(case,prices,as_of="2022-04-02T00:00:00Z")
        self.assertEqual(result["price_return_pct"],-10)
        self.assertEqual(result["excess_return_pp"],10)
        self.assertFalse(result["relative_success"])
        self.assertTrue(result["requires_failure_review"])
        self.assertIsNone(result["absolute_price_success"])


if __name__ == "__main__":
    unittest.main()
