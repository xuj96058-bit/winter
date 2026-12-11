from copy import deepcopy
from datetime import date, timedelta
import json
import unittest
from unittest.mock import patch

from winter_agents import a1, gs_quant_risk as risk, portfolio_draft as preset, qlib_ranking as ranking


class RiskArchiveTests(unittest.TestCase):
    def setUp(self):
        dates = [date(2026, 1, 1) + timedelta(days=n) for n in range(140)]
        self.days = [d.isoformat() for d in dates if d.weekday() < 5]
        self.symbols = sorted(a1.SECTORS)
        self.bars = {s: [{"date": day, "close": 100 + j * i, "dividend": float(i == 18)}
                         for i, day in enumerate(self.days)] for j, s in enumerate([*self.symbols, "SPY"])}
        self.sources = [dict(symbol=s, sha256="a"*64) for s in self.bars]
        self.result = dict(as_of=self.days[-1], history_sources=deepcopy(self.sources),
                           strategy_version=preset.METHOD)
        loader = patch.object(risk.qlib_portfolio_data, "load_portfolio_data",
                              return_value=(self.bars, self.sources))
        self.addCleanup(loader.stop)
        loader.start()

    def prepare(self, rule=None):
        days = self.days[:-5]
        windows = list(ranking.decision_windows(days, ranking.normalize_strategy(rule)))
        self.row = dict(start=windows[0][2], end=days[-1], decisions=len(windows),
                        sessions=len(days) - days.index(windows[0][2]))
        if rule:
            self.row["strategy"] = rule
            self.result["strategy_version"] = ranking.VERSION
        self.result["scenarios"] = [self.row]
        return risk.prepare(self.result, self.row)

    def test_window_dividends_no_future_and_addition(self):
        prepared = self.prepare()
        first = prepared["decisions"][0]
        self.assertEqual(first["selected"], self.symbols[:-4:-1])
        signal = first["signal_date"]
        with patch.object(risk, "worker_python", return_value="worker"), patch.object(
                risk, "_compute", return_value="{}") as compute:
            with self.assertRaisesRegex(ValueError, "Only"):
                risk.analyze(prepared, signal, 60)
            compute.assert_not_called()
            report = risk.analyze(prepared, signal, 20, add_symbol="XLB")
            original_input = compute.call_args.args[1]
            payload = json.loads(original_input)
            self.assertEqual(len(payload["dates"]), 20)
            self.assertEqual(payload["dates"][-1], signal)
            self.assertAlmostEqual(sum(payload["returns"]["XLB"]), 0.01)
            self.assertEqual(report["selected"], first["selected"] + ["XLB"])
            self.assertNotIn("SPY", payload["returns"])
            self.bars["XLB"][self.days.index(first["trade_date"])]["close"] *= 100
            risk.analyze(self.prepare(), signal, 20, add_symbol="XLB")
            self.assertEqual(original_input, compute.call_args.args[1])
            for symbol in ("SPY", first["selected"][0]):
                with self.assertRaises(ValueError):
                    risk.analyze(prepared, signal, 20, add_symbol=symbol)
            with self.assertRaises(ValueError):
                risk.analyze(prepared, first["trade_date"], 20)

    def test_rejects_mismatched_digest_counts_and_legacy_rankings(self):
        p = self.prepare()
        classic = dict(self.result, **self.row, rankings=deepcopy(p["decisions"]))
        self.assertEqual(risk.prepare(classic)["decisions"], p["decisions"])
        classic["rankings"][0]["selected"].reverse()
        with self.assertRaises(ValueError):
            risk.prepare(classic)
        self.row["decisions"] += 1
        with self.assertRaises(ValueError):
            risk.prepare(self.result, self.row)
        self.row["decisions"] -= 1
        self.sources[0]["sha256"] = "b"*64
        with self.assertRaises(ValueError):
            risk.prepare(self.result, self.row)

    def test_custom_monthly_rule(self):
        p = self.prepare(dict(rebalance="monthly", rank_direction="weakest", top_k=5))
        self.assertEqual(p["decisions"][-1]["selected"], self.symbols[:5])
        self.assertTrue(all(d["signal_date"][:7] < d["trade_date"][:7] for d in p["decisions"]))
