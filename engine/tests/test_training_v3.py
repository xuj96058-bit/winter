"""Causality, reference-rate alignment and comparison-account boundary checks."""
from io import StringIO
import unittest

import pandas as pd

from early_winter.training import build_folds
from early_winter.training_v3 import (FrozenRouter, candidates_v3, load_risk_free, score_period)
from early_winter.scoring_v3 import DEFAULT_SCORING_PROTOCOL


class NewTrainingTests(unittest.TestCase):
    def test_declared_candidates_and_frozen_router_boundaries(self):
        dates = pd.bdate_range("2024-01-01", periods=527)
        obs = pd.DataFrame({"benchmark_close": 100., "benchmark_ma60": 90.,
                            "benchmark_vol20": .1, "benchmark_drawdown63": -.01}, index=dates)
        candidates = candidates_v3()
        self.assertEqual(len(candidates), 36)
        self.assertEqual(len({c["candidate_id"] for c in candidates}), 36)
        self.assertEqual(sum(c["family"] == "recovery" for c in candidates), 12)
        folds = build_folds(dates)
        selections = [{**f, **candidates[0]} for f in folds]
        router = FrozenRouter(obs, folds, selections, candidates)
        candidates[0]["parameters"]["reduce_volatility"] = 999
        self.assertNotEqual(router.routes[0][1]["parameters"]["reduce_volatility"], 999)
        schedule = router.provenance(dates)
        self.assertEqual((schedule.phase == "bootstrap").sum(), 252)
        val = schedule.loc[schedule.phase == "validation"]
        self.assertTrue((pd.to_datetime(val.training_cutoff) < val.date).all())
        self.assertEqual(router({"date": dates[251]})["multiplier"], 1.)
        with self.assertRaises(ValueError):
            router.route(dates[-1] + pd.Timedelta(days=20))

    def test_rate_source_is_lagged_and_missing_history_rejected(self):
        source = "observation_date,DGS3MO\n2024-01-02,4\n2024-01-03,5\n2024-01-04,99\n"
        rates, aligned = load_risk_free(StringIO(source), pd.DatetimeIndex(["2024-01-04", "2024-01-05"]))
        self.assertEqual(aligned.annual_percent.tolist(), [4, 5])
        self.assertTrue((aligned.available_date < aligned.date).all())
        self.assertAlmostEqual(rates.iloc[0], 1.04 ** (1/252) - 1)
        with self.assertRaises(ValueError):
            load_risk_free(StringIO(source), pd.DatetimeIndex(["2024-01-02"]))
        with self.assertRaises(ValueError):
            load_risk_free(StringIO(source), pd.DatetimeIndex(["2024-02-01"]))

    def test_period_starts_at_preceding_account_mark(self):
        dates = pd.bdate_range("2024-01-01", periods=24)
        curve = pd.DataFrame({"date": dates, "equity": [200., 180.] + [180.] * 22})
        decisions = pd.DataFrame({"date": dates, "multiplier": [1.] * 24})
        result = {"curve": curve, "decisions": decisions}
        rates = pd.Series(0., index=dates)
        metrics = score_period(result, str(dates[1].date()), str(dates[-1].date()), 100., rates, DEFAULT_SCORING_PROTOCOL)
        self.assertAlmostEqual(metrics["total_return"], -.1)
        self.assertAlmostEqual(metrics["max_drawdown"], -.1)
        self.assertEqual(metrics["initial_equity"], 200.)


if __name__ == "__main__":
    unittest.main()
