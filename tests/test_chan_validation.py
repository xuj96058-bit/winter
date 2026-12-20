"""Exercise chronological model selection with deterministic, offline synthetic runs."""
from copy import deepcopy
import json
import unittest

import numpy as np
import pandas as pd

from winter_agents.chan_validation import study


def bars(n=50):
    # Cross the US spring DST change. Vary daily bar counts so splitting by row fails.
    days = pd.bdate_range("2025-02-10", periods=n)
    idx = pd.DatetimeIndex([day + pd.Timedelta(hours=9, minutes=30+5*j)
                            for i, day in enumerate(days) for j in range(2+i%4)], tz="America/New_York")
    return pd.DataFrame(dict(close=100+np.arange(len(idx)), day=pd.factorize(idx.normalize())[0]), index=idx)


def result(n=16, net=2., cost=.1, dd=1., signals=None):
    return dict(metrics=dict(trades=n, return_pct=net, cost_pct=cost, drawdown_pct=dd, exposure_pct=45.,
                             signal_count=n if signals is None else signals),
                trades=[dict(pnl=net/n) for _ in range(n)], equity=[100., 100.+net])


SPEC = dict(symbol="SYN", params=dict(confirm_bars=6, cooldown=4, risk_pct=3., allocation_pct=65, max_hold=40),
            tuning=dict(confirm_bars=[12, 6, 9, 9], cooldown=[3, 5], risk_pct=[1., 2.], max_hold=[30, 50]))


class ChanValidationTests(unittest.TestCase):
    def test_structural_comparisons_are_opt_in_single_changes_prioritized_for_sparsity(self):
        params = dict(SPEC["params"], trend_mode=0, retest_mode=0)
        spec = dict(params=params, tuning=dict(SPEC["tuning"], trend_mode=[1], retest_mode=[1]))
        def simulate(f, s):
            p = s["params"]
            if p["retest_mode"] == 1:
                return result()
            return result(n=0, signals=0, net=0, dd=0, cost=0)
        out = study(bars(), spec, simulate)
        self.assertEqual([v["changes"] for v in out["candidates"]],
                         [{}, {"trend_mode": 1}, {"retest_mode": 1}, {"confirm_bars": 9}, {"confirm_bars": 12}])
        self.assertEqual(out["selected_spec"]["params"], dict(params, retest_mode=1))
        self.assertIn("五日均線", out["candidates"][1]["reason"])
        self.assertIn("收市價", out["candidates"][2]["reason"])
        self.assertEqual(spec["params"]["retest_mode"], 0)
        locked = study(bars(), dict(params=params, tuning={"trend_mode": [1]}), simulate)
        self.assertEqual([v["changes"] for v in locked["candidates"]], [{}, {"trend_mode": 1}])
        self.assertEqual(locked["status"], "insufficient")
        for invalid in (-1, 2, True, 1.0):
            blocked = study(bars(), dict(params=params, tuning={"retest_mode": [invalid]}), simulate)
            self.assertEqual(blocked["status"], "blocked")

    def test_chronological_order_freeze_and_no_feedback_from_holdout(self):
        frame, spec = bars(), deepcopy(SPEC)
        calls = []
        final_net = -7.

        def simulate(chunk, config):
            start, end = int(chunk.day.min()), int(chunk.day.max())
            window = config["params"]["confirm_bars"]
            calls.append((start, end, window))
            config["params"]["confirm_bars"] = 9999
            chunk.iloc[0, 0] = -1
            if start == 40:
                return result(net=final_net)
            if window == 6:
                return result(n=0, net=0, cost=0, dd=0)
            if window == 12:
                return result(net=12 if start == 0 else -1)
            return result(net=np.float64(3.))

        report = study(frame, spec, simulate)
        self.assertEqual(calls, [(0, 29, 6), (0, 29, 9), (0, 29, 12),
                                 (30, 39, 6), (30, 39, 9), (30, 39, 12), (40, 49, 9)])
        self.assertEqual(report["status"], "failed")
        self.assertFalse(report["execution_authorized"])
        self.assertEqual(report["selected_spec"]["params"]["confirm_bars"], 9)
        self.assertEqual(report["selected_id"], "v1")
        self.assertEqual(report["candidates"][1]["changes"], {"confirm_bars": 9})
        self.assertFalse(report["candidates"][2]["eligible"])
        self.assertEqual(report["final"]["equity"], [100, 93])
        self.assertEqual(report["splits"]["validation"]["days"], 10)
        self.assertEqual(sum(split["bars"] for split in report["splits"].values()), len(frame))
        self.assertEqual(report["holdout"], report["final"]["metrics"])
        self.assertEqual(report["original_spec"], SPEC)
        self.assertEqual(spec, SPEC)
        pd.testing.assert_frame_equal(frame, bars())
        json.dumps(report, allow_nan=False)
        final_net = 40.
        better = study(frame, spec, simulate)
        self.assertEqual(better["status"], "passed")
        self.assertEqual(report["freeze_hash"], better["freeze_hash"])
        self.assertEqual(report["candidates"], better["candidates"])

    def test_no_permitted_tuning_and_signal_diagnoses(self):
        for signals in (0, 2):
            out = study(bars(), dict(params={}, tuning={}), lambda *_: result(n=0, signals=signals, net=0, cost=0, dd=0))
            self.assertEqual(out["status"], "insufficient")
            self.assertTrue(any("沒有成交" in r for r in out["diagnosis"]))
            self.assertEqual(any("沒有符合" in r for r in out["diagnosis"]), not signals)
            self.assertEqual(len(out["candidates"]), 1)
            self.assertEqual(out["selected_id"], "baseline")

    def test_exploratory_and_too_short_windows(self):
        for n in (15, 20, 29, 30):
            runs = []
            def simulate(f, s):
                runs.append(set(f.index.date))
                return result()
            out = study(bars(n), SPEC, simulate)
            self.assertEqual(out["status"], "insufficient" if n < 30 else "passed")
            self.assertEqual(out["exploratory"], n < 30)
            self.assertEqual(len(runs), 3)
            self.assertEqual(len(set.union(*runs)), n)
            self.assertLess(max(runs[0]), min(runs[1]))
            self.assertLess(max(runs[1]), min(runs[2]))
            if n < 30:
                self.assertIn("探索", out["warnings"][0])
                self.assertIn("探索", out["reasons"][0])
        self.assertEqual(study(bars(14), SPEC, lambda *_: self.fail())["status"], "blocked")

    def test_cost_drawdown_loss_and_limit_single_variable_alternatives(self):
        params = dict(SPEC["params"], trend_bars=8)
        tuning = dict(SPEC["tuning"], allocation_pct=[30, 55], cooldown=list(range(30)), trend_bars=[4, 10, 16])
        spec = dict(params=params, tuning=tuning)
        calls = []
        def simulate(f, s):
            calls.append(s)
            return result(n=30, net=-.1, cost=.5, dd=14.)
        out = study(bars(), spec, simulate)
        self.assertEqual(out["status"], "failed")
        self.assertEqual(out["selected_id"], "baseline")
        for term in ("成本", "回撤", "未能獲利"):
            self.assertTrue(any(term in r for r in out["diagnosis"]))
        self.assertEqual(len(calls), 15)
        self.assertEqual(len(out["candidates"]), 7)
        for v in out["candidates"][1:]:
            (k, val), = v["changes"].items()
            self.assertIn(val, tuning[k])
            self.assertNotEqual(val, params[k])
            self.assertIn(k, v["reason"])
        self.assertFalse(any(v["eligible"] for v in out["candidates"]))

    def test_validation_cannot_be_worse_than_a_sufficient_original(self):
        def simulate(frame, s):
            if s["params"] == SPEC["params"]:
                return result(net=-1. if frame.day.min() == 0 else 5.)
            return result(net=4.)
        out = study(bars(), SPEC, simulate)
        self.assertEqual(out["selected_id"], "baseline")
        self.assertEqual(out["status"], "failed")
        self.assertTrue(all(not c["eligible"] for c in out["candidates"]))

    def test_minimum_trades_enforced_in_each_segment(self):
        def simulate(frame, s):
            return result(n=7 if frame.day.min() == 40 else 10)
        self.assertEqual(study(bars(), SPEC, simulate)["status"], "insufficient")
        self.assertEqual(study(bars(), SPEC, simulate, min_trades=7)["status"], "passed")

    def test_invalid_inputs_and_failed_metrics_are_blocked(self):
        frame = bars()
        for wrong in (frame[::-1], pd.concat([frame.iloc[:1], frame]), frame.tz_localize(None),
                      frame.shift(freq="1min")):
            self.assertEqual(study(wrong, SPEC, None)["status"], "blocked")
        for tuning in (dict(confirm_bars=[0]), dict(unknown=[1]), dict(max_hold=[True]), dict(risk_pct=[np.nan])):
            out = study(frame, dict(SPEC, tuning=tuning), None)
            self.assertEqual(out["status"], "blocked")
            json.dumps(out, allow_nan=False)
        for bad in (result(net=np.nan), result(cost=-1), result(dd=-1), {}, result(net=float("inf"))):
            self.assertEqual(study(frame, SPEC, lambda *_: bad)["status"], "blocked")

    def test_holdout_failure_does_not_retry_or_reselect(self):
        calls = []
        def simulate(f, s):
            calls.append(f.day.min())
            if calls[-1] == 40:
                raise RuntimeError("private callback failure")
            return result()
        out = study(bars(), SPEC, simulate)
        self.assertEqual(calls, [0, 30, 40])
        self.assertEqual(out["status"], "blocked")
        self.assertEqual(out["selected_id"], "baseline")
        self.assertTrue(out["freeze_hash"])
        self.assertFalse(out["final"])
        self.assertNotIn("private callback failure", json.dumps(out))
