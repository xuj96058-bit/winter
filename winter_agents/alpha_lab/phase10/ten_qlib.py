"""Audit already measured signal quality with the dedicated local Qlib worker."""
from __future__ import annotations

from hashlib import sha256
import math
from pathlib import Path

from ...qlib_worker_io import run_worker
from ..protocol import digest


SCRIPT = Path(__file__).resolve().parents[2] / "ten_qlib_worker.py"
MAX_ROWS = 180_000
MAX_GROUPS = 4096
TOLERANCE = 1e-9
REQUIRED = ("C", "D")


class Crosscheck:
    """One anonymous group per arm and signal day. Never return individual scores."""
    def __init__(self, arms, tick):
        self.tick = tick
        self.groups, self.expected, self.n = [], [], 0
        self.batches, self.error, self.version = 0, None, None
        self.maximum = 0.
        self.fingerprints = sha256()
        self.arms = {arm: dict(days=0, checked=0, rows=0, ic=0, rank_ic=0, spreads=0,
                               spread_days=0, spread_matches=0, quintile_days=0, quintiles=0,
                               quintile_matches=0, skipped=0, mismatches=0) for arm in arms}
        self.totals = {arm: [0.] * 5 for arm in self.arms}
        self.failed = set()

    def add(self, arm, scores, gross, ic, rank, spread=None, average=None, *, quintiles=None):
        """Only send complete pairs. Never recalculate quantiles on a depleted pool."""
        item = self.arms[arm]
        if len(scores) < 2 or ic is None or rank is None:
            item["skipped"] += 1
            return
        if self.n + len(scores) > MAX_ROWS or len(self.groups) >= MAX_GROUPS:
            self.flush()
        if (len(scores) != len(gross) or (spread is None) != (average is None)
                or (quintiles is not None and (spread is None or len(quintiles) != 5))):
            raise ValueError("Qlib 的同日核對欄位不齊。")
        item["days"] += 1
        item["rows"] += len(scores)
        item["spread_days"] += int(spread is not None)
        item["quintile_days"] += int(quintiles is not None)
        if self.error:
            return
        self.groups.append([scores.tolist(), gross.tolist(), spread is not None, quintiles is not None])
        self.expected.append((arm, (ic, rank, spread, average, quintiles)))
        self.n += len(scores)

    def _matches(self, reference, value):
        if reference is None or value is None:
            return reference is value
        if type(value) not in (int, float) or (type(value) is int and value.bit_length() >= 1024):
            return False
        error = abs(value - reference)
        if not math.isfinite(error):
            return False
        self.maximum = max(self.maximum, error)
        return error <= TOLERANCE

    def _compare(self, arm, expected, actual):
        rec = self.arms[arm]
        rec["checked"] += 1
        aligned = [self._matches(x, y) for x, y in zip(expected[:4], actual[:4])]
        rec["ic"] += int(aligned[0])
        rec["rank_ic"] += int(aligned[1])
        if not all(aligned[:2]):
            self.failed.add("ic")
        if not all(aligned[2:]):
            self.failed.add("spread")
        rec["spreads"] += int(actual[2] is not None and actual[3] is not None)
        rec["spread_matches"] += int(expected[2] is not None and all(aligned[2:]))
        reference, groups = expected[4], actual[4]
        if groups is None or reference is None:
            full = groups is reference
        elif type(groups) is not list or len(groups) != 5:
            full = False
        else:
            rec["quintiles"] += 1
            full = all(self._matches(x, y) for x, y in zip(reference, groups))
            if full:
                rec["quintile_matches"] += 1
                for j, value in enumerate(groups):
                    self.totals[arm][j] += value
        if not full:
            self.failed.add("quintiles")
        rec["mismatches"] += int(not (full and all(aligned)))

    def flush(self):
        if not self.groups:
            return
        self.tick()
        payload = dict(schema=2, groups=self.groups)
        try:
            response = run_worker(SCRIPT, payload, isolated=True)
        except (ValueError, RuntimeError, OSError):
            # Environment exceptions can contain paths and unrelated text.
            self.error = "unavailable"
        else:
            self.batches += 1
            if (type(response) is not dict or response.get("schema") != 2
                    or response.get("request_sha256") != digest(payload)
                    or response.get("observations") != self.n or type(response.get("result")) is not list
                    or len(response["result"]) != len(self.expected)
                    or response.get("version") != "0.9.7"):
                self.error = "invalid_response"
            else:
                self.version = response["version"]
                self.fingerprints.update(response["request_sha256"].encode())
                for (arm, expected), actual in zip(self.expected, response["result"]):
                    if type(actual) is not list or len(actual) != 5:
                        self.error = "invalid_response"
                        break
                    self._compare(arm, expected, actual)
        self.groups, self.expected, self.n = [], [], 0
        self.tick()

    def finish(self):
        self.flush()
        def total(key):
            return sum(arm[key] for arm in self.arms.values())

        def absent(*keys):
            return [k for k in REQUIRED if not all(self.arms.get(k, {}).get(field, 0) for field in keys)]

        missing_ic = absent("ic", "rank_ic")
        missing_spreads = absent("spread_matches")
        missing_quintiles = absent("quintile_matches")
        ic_ok = not (self.error or missing_ic or "ic" in self.failed)
        spread_ok = not (self.error or missing_spreads or "spread" in self.failed)
        quintile_ok = False if self.error or "quintiles" in self.failed else (None if missing_quintiles else True)
        methods = {}
        for arm, rec in self.arms.items():
            n = rec["quintile_matches"]
            means = [v / n for v in self.totals[arm]] if n and n == rec["quintile_days"] else None
            methods[arm] = dict(**rec, quintile_means=means)
        status = self.error
        if not status:
            if total("mismatches"):
                status = "mismatch"
            elif not ic_ok or not spread_ok:
                status = "insufficient"
            else:
                status = "verified"
        return dict(status=status, verified=status == "verified", version=self.version,
                    checks=total("checked"), spreads=total("spreads"), observations=total("rows"),
                    ic_verified=ic_ok, spread_verified=spread_ok, quintiles_verified=quintile_ok,
                    missing_ic=missing_ic, missing_spreads=missing_spreads, missing_quintiles=missing_quintiles,
                    spread_days=total("spread_days"), spread_matches=total("spread_matches"),
                    quintile_days=total("quintile_days"), quintiles=total("quintiles"),
                    quintile_matches=total("quintile_matches"),
                    max_error=self.maximum if total("checked") else None, tolerance=TOLERANCE,
                    mismatches=total("mismatches"), methods=methods, batches=self.batches,
                    engine="qlib.contrib.eva.alpha.calc_ic + calc_long_short_return",
                    group_engine="qlib.data.dataset.processor.CSRankNorm",
                    group_rule="Qlib 同日截面排名後另按登記規則計算五組。由高至低，首尾各取人數除五向下取整。中間三組均分，餘數依次給較高組。",
                    coverage="C、D 須各至少一日的 IC、Rank IC、首尾毛差及全池平均核對相符。只對資料完整且分界無同分的日子核對分組。五組不足另列，任何已檢驗項不符均不通過。",
                    units="使用持有期開至開毛收益。原生多空回報乘二核對首尾差。五組均值先在組內等權，再按完整核對日等權。訊號表另列固定費後收益。",
                    input_sha256=self.fingerprints.hexdigest() if self.version else None,
                    anonymous=True, isolated=True)
