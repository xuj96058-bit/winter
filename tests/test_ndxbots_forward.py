import json
from pathlib import Path
import unittest

import numpy as np
import pandas as pd

from winter_agents.ndxbots_forward import scan


class RollingHurstParity(unittest.TestCase):
    def test_classic_and_batched_windows(self):
        from ndxbots.factors.custom import _hurst_classic, hurst_batched

        rng = np.random.default_rng(904)
        data = np.exp(rng.normal(0, .02, (310, 11)).cumsum(axis=0))
        data[:, 0] = 12.5
        data[:110, 1] = np.nan
        data[163, 2:5] = [np.nan, 0., np.inf]
        data[148:152, 5] = -10.
        data[:, 6] = np.exp(np.arange(len(data)) * .001)
        data[:210, 7] = 10.
        frame = pd.DataFrame(data, index=pd.date_range("2024-01-01", periods=len(data)),
                             columns=[f"stock_{i}" for i in range(data.shape[1])])
        for size, lag in [(126, 20), (31, 8), (15, 13)]:
            expected = _hurst_classic(frame, size, lag)
            actual = hurst_batched(frame, size, lag)
            pd.testing.assert_frame_equal(actual, expected, atol=1e-11, rtol=1e-11)
        self.assertTrue(hurst_batched(frame.head(40)).isna().all().all())


class NativeForwardScan(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        data = Path(__file__).resolve().parents[1] / "engine/data/panel/daily.parquet"
        symbols = ["QQQ", "NVDA", "AAPL", "AMD", "MSFT", "AVGO"]
        if not data.is_file():
            raise FileNotFoundError("Supply the archived NDXBots daily.parquet via --price-panel")
        panel = pd.read_parquet(data)
        cls.panel = panel.loc[panel.code.isin(["US." + code for code in symbols]) &
                              panel.date.between("2025-01-01", "2026-09-18")].copy()
        # Provide an independent raw basis to test ATR and budget conversion.
        cls.panel["raw_close"] = cls.panel.close * 2
        cls.roster = {"as_of":"2026-09-18", "symbols":symbols[1:]}
        cls.dates = dict(signal_date="2026-09-18", execution_date="2026-09-21")

    def test_joint_selection_and_universe_removal(self):
        panel = self.panel.copy()
        # Give a ticker outside the vendor NDX archive a known OHLC path.
        panel["code"] = panel.code.replace({"US.NVDA":"US.CAT"})
        recent = panel.loc[panel.code.eq("US.MSFT")].tail(12).assign(code="US.IPO")
        panel = pd.concat([panel, recent], ignore_index=True)
        names = ["CAT", "AAPL", "AMD", "MSFT", "AVGO", "IPO"]
        # This removed name can only be reduced in the provided virtual book.
        held = panel.loc[panel.code.eq("US.AAPL")].assign(code="US.OLD")
        panel = pd.concat([panel, held], ignore_index=True)
        snapshot = {"cash":20000., "nav":21000., "positions":{"OLD":2}}
        result = scan(dict(self.roster, symbols=names), panel, account=snapshot, **self.dates)
        self.assertEqual(result["quoted_count"], len(names))
        self.assertEqual(result["short_history_symbols"], ["IPO"])
        selected = {row["symbol"] for row in result["selected"]}
        self.assertLessEqual(selected, set(names))
        self.assertNotIn("QQQ", selected)
        self.assertIn("CAT", selected)
        self.assertTrue(result["preview_only"])
        exits = [leg for leg in result["plan"]["legs"] if leg["code"] == "US.OLD"]
        self.assertTrue(exits and all(leg["action"] == "exit" for leg in exits))
        for leg in result["plan"]["legs"]:
            actual = panel.loc[panel.code.eq(leg["code"]) &
                               panel.date.eq(pd.Timestamp(self.dates["signal_date"])), "raw_close"].item()
            self.assertAlmostEqual(leg["prev_close"], actual)
        json.dumps(result, allow_nan=False)

    def test_partial_snapshot_is_rejected_before_ranking(self):
        with self.assertRaisesRegex(ValueError, "缺少 1 檔"):
            scan(dict(self.roster,symbols=self.roster["symbols"]+["GE"]), self.panel, **self.dates)

    def test_mismatched_membership_and_nonadjacent_dates(self):
        with self.assertRaisesRegex(ValueError, "快照"):
            scan(dict(self.roster,as_of="2026-09-17"), self.panel, **self.dates)
        with self.assertRaisesRegex(ValueError, "下一個交易日"):
            scan(self.roster, self.panel, signal_date="2026-09-18",execution_date="2026-09-22")
