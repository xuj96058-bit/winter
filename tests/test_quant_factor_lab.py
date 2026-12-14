"""Small deterministic panels for the research layer. No installed data or Vibe required."""
from __future__ import annotations

from datetime import date, timedelta
import gzip
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from winter_agents import quant_factor_lab as lab, quant_factor_cache as cache
from winter_agents.quant_factor_worker import _panel, run as worker_run


class FactorLabTest(unittest.TestCase):
    def setUp(self):
        context = tempfile.TemporaryDirectory()
        self.addCleanup(context.cleanup)
        self.base = Path(context.name)
        self.opts = dict(data_dir=self.base, output_dir=self.base / "out", panel="us", stride=1)
        self.days = [(date(2024, 12, 1) + timedelta(days=i)).isoformat() for i in range(65)]
        self.symbols = list("ABCDEF")
        self.lines = ["date,available_on,source,symbol,open,high,low,close,volume"]
        for day in self.days:
            for j, name in enumerate(self.symbols):
                self.lines.append(f"{day},{day},synthetic,{name},100,110,90,{99+j},10")
        self.save()
        self.catalog = [dict(id=f"factor_{i}", name_zh=f"Test {i}", zoo="test",
                             columns_required=["close"], extras_required=[], requires_sector=False,
                             universe=["equity_us"], frequency=["1D"], source_sha256="f"*64)
                        for i in range(lab.TOTAL)]

    def save(self):
        blob = gzip.compress(("\n".join(self.lines) + "\n").encode())
        (self.base / "us.csv.gz").write_bytes(blob)
        (self.base / "us.json").write_text(json.dumps({"sha256": sha256(blob).hexdigest()}), "utf-8")

    def _raw(self, key):
        return dict(id=key, status="computed", panel="us", points=list(range(64)),
                    dates=self.days[:-1], symbols=self.symbols,
                    values=[list(range(6)) for _ in range(64)])

    def execute(self, request):
        if request.get("op") == "catalog":
            return [self.catalog]
        return [self._raw(key) for key in request["ids"]]

    def test_batch_resume_reprices_without_recomputing_and_identifies_duplicates(self):
        self.assertEqual(lab.report(**self.opts)["status"], "empty")
        with patch.object(cache, "_execute", side_effect=self.execute) as spy:
            one = lab.run_batch(limit=1, **self.opts)
            self.assertEqual(one["completed"], 1)
            self.assertEqual(one["pending"], 477)
            self.assertEqual(one["eligible"], 0)
            self.assertFalse(one["method"]["out_of_sample"])
            two = lab.run_batch(limit=1, **self.opts)
            self.assertEqual(two["completed"], 2)
            self.assertEqual(two["duplicates"], 1)
            self.assertEqual(two["cards"][1]["duplicate_of"], "factor_0")
            self.assertEqual(lab.report(**self.opts), two)
            calls = spy.call_count
            repriced = lab.report(**self.opts, cost_bps=0)
            self.assertEqual(spy.call_count, calls)
            self.assertNotEqual(repriced["run_id"], two["run_id"])
            self.assertEqual(repriced["cards"][0]["net_return_pct"], 3.5)
            self.assertTrue(two["cards"][0]["net_return_pct"] < 3.5)
            self.assertEqual(two["cards"][0]["turnover_pct"], 0)
            self.assertEqual(lab.report(**dict(self.opts, stride=2))["completed"], 0)
            json.dumps(two, allow_nan=False)

    def test_exact_windows_icir_annual_and_regime_breakdown(self):
        with patch.object(cache, "_execute", side_effect=self.execute):
            row = lab.run_batch(limit=1, **self.opts)["cards"][0]
        for h in lab.HORIZONS:
            metric = row["metrics"][str(h)]
            self.assertEqual(metric["n"], 65 - h)
            self.assertEqual(metric["rank_ic"], 1)
            self.assertEqual(metric["positive_pct"], 100)
            self.assertIsNone(metric["icir"])  # no division by zero on identical ICs
        self.assertEqual(row["metrics"]["20"]["sign_n"], 3)
        self.assertIsNone(row["metrics"]["20"]["q_value"])
        self.assertEqual(set(row["yearly"]), {"2024", "2025"})
        self.assertEqual(set(row["regimes"]), {"unknown", "range"})

    def test_incomplete_basket_no_backfill_or_reselection(self):
        market = lab._market("us", cache.prepare(**self.opts)[1])
        market["returns"][20][0, 5] = np.nan
        row = dict(metrics={}, cost_bps=0)
        lab._evaluate(row, self._raw("factor_0"), self.catalog[0], market, 1)
        self.assertEqual(row["missing_baskets"], 1)
        self.assertEqual(row["net_n"], 44)
        self.assertLess(row["metrics"]["20"]["mean_names"], 6)
        raw = self._raw("factor_0")
        raw["values"] = [[1] * 6] * 64
        lab._evaluate(row, raw, self.catalog[0], market, 1)
        self.assertEqual(row["status"], "insufficient")
        self.assertEqual(row["metrics"]["1"]["n"], 0)
        self.assertIsNone(row["net_return_pct"])

    def test_future_vintage_duplicate_and_changed_data_rejected(self):
        for extra in ("2030-01-01", self.days[0]):
            self.lines.append(f"{self.days[0]},{extra},synthetic,{'G' if extra > self.days[0] else 'A'},100,110,90,100,10")
            self.save()
            with self.assertRaisesRegex(ValueError, "invalid_observations"):
                _panel("us", cache.prepare(**self.opts)[1])
            self.lines.pop()
        (self.base / "us.csv.gz").write_bytes(b"altered")
        with self.assertRaisesRegex(ValueError, "panel_digest_mismatch"):
            lab.report(**self.opts)

    def test_sign_test_and_family_include_untested_hypotheses(self):
        n, p = lab._test([1] * 10, list(range(10)), 1)
        self.assertEqual(n, 10)
        self.assertAlmostEqual(p, 2 / 1024)
        metrics = {"1": {"p_value": 1e-6}, "5": {"p_value": .5}, "20": {"p_value": None, "q_value": None}}
        lab._correct([{"metrics": metrics}])
        self.assertTrue(.01 < metrics["1"]["q_value"] < .012)
        self.assertEqual(metrics["5"]["q_value"], 1)
        self.assertIsNone(metrics["20"]["q_value"])

    def test_turnover_and_roundtrip_cost(self):
        ranks = np.array([range(5), range(4, -1, -1)], dtype=float)
        result = lab._basket(ranks, np.zeros_like(ranks), [1, 2], 50, .001, 1)
        self.assertEqual(result["turnover_pct"], 100)
        self.assertAlmostEqual(result["net_return_pct"], 100 * (.999/1.001 - 1))
        self.assertIsNone(lab._basket(ranks, np.zeros_like(ranks), [1, 3], 50, .001, 1)["turnover_pct"])

    def test_cutoff_ties_shared_across_high_group(self):
        ranks = np.array([[1, 2, 3, 4, 4]], float)
        outcomes = np.array([[1, 1, 1, .1, -.1]])
        self.assertEqual(lab._basket(ranks, outcomes, [1], 50, 0, 1)["net_return_pct"], 0)

    def test_partial_or_changed_checkpoint_never_authorizes_strategy(self):
        with patch.object(cache, "_execute", side_effect=self.execute):
            lab.run_batch(limit=1, **self.opts)
            self.assertFalse(lab.strategy_candidates(**self.opts))
            folder, _ = cache.prepare(**self.opts)
            (folder / "factor_0.json").write_text("{}", "utf8")
            self.assertEqual(lab.report(**self.opts)["completed"], 0)
            self.assertEqual(lab.run_batch(limit=1, **self.opts)["completed"], 1)

    def test_dissimilar_or_unaligned_ranks_not_merged(self):
        reference = lab._rank(np.array([range(6)] * 12, float))
        other = reference.copy()
        other[:3] = np.nan
        pairs = [(dict(id=k, eligible=False, duplicate_of=None), arr)
                 for k, arr in zip("ABC", (reference, -reference, other))]
        lab._deduplicate(pairs)
        self.assertEqual(pairs[1][0]["duplicate_of"], "A")
        self.assertIsNone(pairs[2][0]["duplicate_of"])

    def test_explicit_factor_ids_and_invalid_parameters(self):
        with patch.object(cache, "_execute", side_effect=self.execute):
            result = lab.run_batch(factor_ids=["factor_55"], **self.opts)
            self.assertEqual(result["cards"][0]["id"], "factor_55")
            with self.assertRaises(ValueError):
                lab.run_batch(factor_ids=["../bad"], **self.opts)
        for k,v in (("cost_bps", float("nan")), ("workers", 0), ("stride", True), ("limit", 500)):
            with self.assertRaises(ValueError):
                lab.run_batch(**dict(self.opts, **{k:v}))

    def test_same_day_information_cutoff_and_missing_benchmark(self):
        cfg = cache.prepare(**self.opts)[1]
        fake = unittest.mock.Mock()
        fake._registry.return_value = object()
        meta = dict(self.catalog[0], min_warmup_bars=2)
        fake._metadata.return_value = meta
        fake.required_fields.return_value = {"close"}
        fake.MAX_SIGNALS = 1000
        fake._compute.return_value = [[1] * 6] * 63
        with patch("winter_agents.quant_factor_worker._engine", return_value=fake), patch("builtins.print") as output:
            worker_run(dict(cfg, ids=["factor_0", "gtja191_149"]))
        self.assertEqual(fake._compute.call_count, 1)
        computation = fake._compute.call_args.args[1]
        self.assertEqual(computation["op"], "extended")
        self.assertEqual(computation["points"], list(range(1, 64)))
        self.assertEqual(json.loads(output.call_args.args[0])["reason"], "unverified_benchmark_proxy")


if __name__ == "__main__":
    unittest.main()
