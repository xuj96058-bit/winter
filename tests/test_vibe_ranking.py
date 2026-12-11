from copy import deepcopy
from datetime import date, timedelta
import math
from statistics import correlation, mean
import unittest
from unittest.mock import patch

from winter_agents import a1, qlib_ranking, vibe_ranking as vr


def independent_ic(a, b):
    """Average ranks via pairwise comparisons, independent of pandas."""
    def ranks(series):
        return [1 + sum(k < value for k in series) + (series.count(value)-1)/2
                for value in series]
    return correlation(ranks(a), ranks(b))


class RankingTests(unittest.TestCase):
    def setUp(self):
        dates = [date(2026, 1, 1) + timedelta(days=n) for n in range(140)]
        self.days = [d.isoformat() for d in dates if d.weekday() < 5]
        self.symbols = sorted(a1.SECTORS)
        self.bars = {
            s: [dict(date=day, close=100 + (j // 2)*i, open=110 + math.cos(i+j)*10,
                     dividend=0.) for i, day in enumerate(self.days)]
            for j, s in enumerate([*self.symbols, "SPY"])}
        self.sources = [dict(symbol=s, sha256="a"*64) for s in self.bars]
        self.result = dict(as_of=self.days[-1], history_sources=deepcopy(self.sources),
                           strategy_version=qlib_ranking.VERSION)
        loader = patch.object(vr.gs_quant_risk.qlib_portfolio_data, "load_portfolio_data",
                              return_value=(self.bars, self.sources))
        self.addCleanup(loader.stop)
        loader.start()

    def prepare(self, **kw):
        self.rule = qlib_ranking.normalize_strategy(kw)
        windows = list(qlib_ranking.decision_windows(self.days, self.rule))
        self.row = dict(strategy=self.rule, start=windows[0][2], end=self.days[-1], decisions=len(windows),
                        sessions=len(self.days) - self.days.index(windows[0][2]))
        self.result["scenarios"] = [self.row]
        return vr.gs_quant_risk.prepare(self.result, self.row)

    def test_open_timing_and_ex_date_cash(self):
        p = self.prepare(rank_direction="weakest")
        start, end = (self.days.index(d["trade_date"]) for d in p["decisions"][:2])
        symbol = self.symbols[0]
        bars = self.bars[symbol]
        bars[start]["dividend"], bars[start + 1]["dividend"], bars[end]["dividend"] = 99, 1, 2
        periods = list(vr._periods(p, self.rule))
        self.assertEqual(len(periods), self.row["decisions"] - 1)
        first = periods[0]
        self.assertEqual(first["selected"], self.symbols[:3])
        self.assertEqual(first["signal"], self.days[start-1])
        self.assertEqual(first["end"], periods[1]["start"])
        self.assertAlmostEqual(first["assets"][symbol]["forward_return"],
                               (bars[end]["open"]+3) / bars[start]["open"] - 1)
        self.assertEqual(periods[1]["assets"][symbol]["dividend"], 0.)
        # Future closes cannot affect this ranking or its open-to-open return.
        bars[start]["close"] *= 100
        self.assertEqual(first, next(vr._periods(self.prepare(rank_direction="weakest"), self.rule)))

    def test_reject_changed_digest_and_incomplete_sample(self):
        p = self.prepare()
        with patch.object(vr, "_compute") as worker:
            self.row.update(end=p["decisions"][0]["trade_date"], sessions=1, decisions=1)
            with self.assertRaisesRegex(ValueError, "two rebalances"):
                vr.analyze(self.result, self.row)
            self.sources[0]["sha256"] = "b" * 64
            with self.assertRaisesRegex(ValueError, "Archive"):
                vr.analyze(self.result, self.row)
            worker.assert_not_called()

    @unittest.skipUnless(vr.worker_python().is_file(), "Vibe environment not installed")
    def test_real_worker_matches_independent_rank_and_group_calculation(self):
        self.prepare(rebalance="monthly", rank_direction="weakest")
        report = vr.analyze(self.result, self.row)
        self.assertEqual(report["ic_count"], self.row["decisions"] - 1)
        for r in report["periods"]:
            i, j = self.days.index(r["start"]), self.days.index(r["end"])
            # All dividends are zero. Signal uses only the completed previous close.
            expected = [1-self.bars[s][i-1]["close"]/self.bars[s][i-21]["close"] for s in self.symbols]
            returns = [self.bars[s][j]["open"]/self.bars[s][i]["open"]-1 for s in self.symbols]
            self.assertAlmostEqual(r["ic"], independent_ic(expected, returns), places=12)
            self.assertAlmostEqual(r["spread"], mean(returns[:3])-mean(returns[3:]), places=12)

    @unittest.skipUnless(vr.worker_python().is_file(), "Vibe environment not installed")
    def test_classic_input_constant_and_no_remainder(self):
        for symbol in self.symbols:
            for bar in self.bars[symbol]:
                bar["open"] = 100
        prepared = self.prepare(top_k=11)
        result = dict(self.result, **self.row, rankings=prepared["decisions"])
        report = vr.analyze(result)
        self.assertEqual(report["ic_count"], 0)
        self.assertIsNone(report["ic_mean"])
        self.assertIsNone(report["wins"])
        self.assertIsNone(report["mean_spread"])
