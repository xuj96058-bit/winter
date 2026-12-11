"""Offline Alpha Zoo bridge acceptance tests, including the real pinned environment."""
import unittest
from unittest.mock import patch

from winter_agents import vibe_factors as factors


@unittest.skipUnless(factors.PYTHON.is_file(), "Requires the installed Vibe-Trading environment")
class InstalledZooTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import pandas as pd
        import numpy as np
        cls.metadata = factors.catalog()
        i = np.arange(260, dtype=float)
        cls.close = pd.DataFrame({"XLK": 100 + .2*i + np.sin(i), "XLE": 200 - .2*i, "XLP": 70 + np.cos(i)},
                                 index=pd.bdate_range("2024-01-01", periods=260))

    def test_installed_metadata_and_dependencies(self):
        import collections
        self.assertEqual(collections.Counter(x["zoo"] for x in self.metadata),
                         {"academic": 12, "alpha101": 101, "fundamental": 20, "gtja191": 191, "qlib158": 154})
        self.assertEqual(sum(not factors.missing_inputs(m) for m in self.metadata), 364)
        records = {m["id"]: m for m in self.metadata}
        self.assertEqual(records["academic_high52w"]["min_warmup_bars"], 252)
        self.assertTrue(records["academic_high52w"]["name_zh"])
        self.assertEqual(len(records["academic_high52w"]["source_sha256"]), 64)
        for key in ("gtja191_075", "gtja191_149", "gtja191_181", "gtja191_182"):
            self.assertIn("benchmark_close", factors.missing_inputs(records[key]))
        with self.assertRaisesRegex(ValueError, "fund:roe"):
            factors.compute("fund_roe", {"close": self.close})
        copy = factors.catalog()
        copy[0]["theme"].append("mutation")
        self.assertNotIn("mutation", factors.catalog()[0]["theme"])

    def test_each_installed_factor_has_a_complete_reading_guide(self):
        from winter_agents.factor_guide import guides
        notes = guides()
        self.assertEqual(set(notes), {meta["id"] for meta in self.metadata})
        for factor_id, note in notes.items():
            with self.subTest(factor_id=factor_id):
                self.assertTrue(all(isinstance(part, str) and part.strip() for part in note))

    def test_high52w_prefix_recalculation_and_warmup(self):
        import numpy as np
        import pandas as pd
        c = self.close
        dates = c.index[[250, 251, 259]]
        got = factors.compute("academic_high52w", {"close": c}, signal_dates=dates)
        self.assertTrue(got.iloc[0].isna().all())
        for day in dates[1:]:
            # Independent formula uses only the 252 closes known as of the signal.
            history = c.loc[:day].tail(252)
            ratio = history.iloc[-1] / history.max()
            exp = (ratio - ratio.mean()) / ratio.std(ddof=1)
            np.testing.assert_allclose(got.loc[day], exp, rtol=1e-12)
        c = c.copy()
        c.loc[c.index > dates[1]] *= [4.0, .5, 2.]
        changed = factors.compute("academic_high52w", {"close": c}, signal_dates=dates)
        pd.testing.assert_frame_equal(got.iloc[:2], changed.iloc[:2])

    def test_ohlc_formula_and_shape(self):
        import numpy as np
        c = self.close.iloc[:3]
        bars = dict(close=c, open=c*.99, high=c*1.01, low=c*.98)
        result = factors.compute("alpha101_101", bars)
        expected = (c - bars["open"]) / (bars["high"] - bars["low"] + .001)
        np.testing.assert_allclose(result, expected)
        self.assertTrue(result.index.equals(c.index) and result.columns.equals(c.columns))

    def test_bad_requests_never_compute(self):
        import numpy as np
        c = self.close
        with patch.object(factors, "_request", side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, "Unknown"):
                factors.compute("my_formula", {"close": c})
            with self.assertRaisesRegex(ValueError, "outside"):
                factors.compute("academic_high52w", {"close": c}, signal_dates=["2000-01-01"])
            with self.assertRaisesRegex(ValueError, "panel with fields"):
                factors.compute("alpha101_101", {"close": c})
            with self.assertRaisesRegex(ValueError, "sorted"):
                factors.compute("academic_high52w", {"close": c.iloc[::-1]})
            with self.assertRaisesRegex(ValueError, "nonfinite"):
                factors.compute("academic_high52w", {"close": c * np.inf})
            with self.assertRaisesRegex(ValueError, "aligned"):
                factors.compute("alpha101_101", dict(high=c, low=c, open=c.iloc[::-1], close=c))


if __name__ == "__main__":
    unittest.main()
