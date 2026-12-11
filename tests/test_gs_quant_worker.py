"""Numerical tests run with Winter's isolated GS Quant interpreter."""
from copy import deepcopy
from datetime import date, timedelta
from importlib.util import find_spec
import json
import math
from pathlib import Path
import statistics
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from winter_agents import gs_quant_worker as worker


def window(n=20):
    first = date(2025, 3, 3)
    dates = [(first + timedelta(days=i + 2 * (i // 5))).isoformat() for i in range(n)]
    data = {s: [0.0] * n for s in worker.SECTORS}
    data["XLK"] = [0.02 * math.sin(i) - 0.005 for i in range(n)]
    data["XLV"] = [-r / 2 - 0.01 for r in data["XLK"]]
    data["XLB"] = [0.01 * math.cos(0.8 * i) for i in range(n)]
    return {"dates": dates, "returns": data, "selected": ["XLV", "XLK", "XLB"]}


class OfflineTests(unittest.TestCase):
    def test_audit_hook_blocks_connections_and_name_resolution(self):
        for event in ("socket.connect", "socket.getaddrinfo", "socket.sendto"):
            with self.assertRaises(PermissionError):
                worker._offline(event, ())


@unittest.skipUnless(find_spec("gs_quant"), "requires the isolated GS Quant environment")
class GSQuantWorkerTests(unittest.TestCase):
    def test_cli_matches_independent_sample_statistics(self):
        payload = window(60)
        with TemporaryDirectory() as tmp:
            source = Path(tmp) / "window.json"
            result = Path(tmp) / "result.json"
            source.write_text(json.dumps(payload), encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, "-I", "-B", worker.__file__, "--input", str(source), "--output", str(result)],
                cwd=tmp, capture_output=True, encoding="utf-8", errors="replace", timeout=120)
            self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])
            report = json.loads(result.read_text(encoding="utf-8"))
        data = payload["returns"]
        series = [data[s] for s in payload["selected"]]
        portfolio = list(map(statistics.mean, zip(*series)))
        universe = list(map(statistics.mean, zip(*data.values())))
        scale = math.sqrt(252) * 100
        self.assertTrue(report["version"])
        self.assertAlmostEqual(report["vol_pct"], statistics.stdev(portfolio) * scale)
        self.assertAlmostEqual(report["universe_vol_pct"], statistics.stdev(universe) * scale)
        self.assertEqual(report["all_down_days"], sum(max(day) < 0 for day in zip(*series)))
        pairs = []
        for i, asset in enumerate(report["assets"]):
            self.assertEqual(asset["symbol"], payload["selected"][i])
            self.assertAlmostEqual(asset["vol_pct"], statistics.stdev(series[i]) * scale)
            expected = 100 / len(series) * statistics.covariance(series[i], portfolio) / statistics.variance(portfolio)
            self.assertAlmostEqual(asset["risk_share_pct"], expected)
            for j, y in enumerate(series):
                corr = statistics.correlation(series[i], y)
                self.assertAlmostEqual(report["correlations"][i][j], corr)
                if i > j:
                    pairs.append(corr)
        self.assertLess(report["assets"][0]["risk_share_pct"], 0)
        self.assertAlmostEqual(sum(a["risk_share_pct"] for a in report["assets"]), 100)
        self.assertAlmostEqual(report["mean_corr"], statistics.mean(pairs))

    def test_offsetting_pair_and_constant_asset(self):
        payload = window()
        payload["returns"]["XLV"] = [-r for r in payload["returns"]["XLK"]]
        payload["selected"] = ["XLE", "XLV", "XLK"]
        report = worker.run(payload)
        self.assertEqual(report["vol_pct"], 0)
        self.assertEqual(report["correlations"][0], [None, None, None])
        self.assertAlmostEqual(report["mean_corr"], -1.0)
        self.assertTrue(all(a["risk_share_pct"] is None for a in report["assets"]))
        json.dumps(report, allow_nan=False)

    def test_constant_and_singleton(self):
        payload = window()
        payload["selected"] = ["XLK", "XLE"]
        report = worker.run(payload)
        self.assertIsNone(report["mean_corr"])
        self.assertEqual(report["correlations"], [[1.0, None], [None, None]])
        self.assertAlmostEqual(report["assets"][0]["risk_share_pct"], 100)
        self.assertEqual(report["assets"][1]["risk_share_pct"], 0)
        self.assertEqual(report["all_down_days"], 0)
        payload["selected"] = ["XLK"]
        single = worker.run(payload)
        self.assertAlmostEqual(single["vol_pct"], report["vol_pct"] * 2)
        self.assertIsNone(single["mean_corr"])

    def test_rejects_incomplete_misaligned_or_invalid_input(self):
        valid = window()
        for field, value in [
            ("selected", []), ("selected", ["SPY"]), ("selected", ["XLB", "XLB"]),
            ("dates", valid["dates"][::-1]), ("dates", valid["dates"][:19]),
            ("dates", [valid["dates"][0]] * 20), ("returns", {}),
        ]:
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                worker.run(dict(valid, **{field: value}))
        for values in ([0] * 19, [float("nan")] * 20, [True] * 20, [-1.1] * 20):
            payload = deepcopy(valid)
            payload["returns"]["XLE"] = values
            with self.assertRaises(ValueError):
                worker.run(payload)
