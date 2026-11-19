"""Small policy interface shared by fixed controls and an untrained rule example.

These thresholds demonstrate plumbing. They were not selected for return and
must not be interpreted as a validated investment strategy.
"""
from dataclasses import dataclass
import math

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class RuleConfig:
    reduce_volatility: float = 0.25
    stop_volatility: float = 0.35
    reduce_drawdown: float = -0.06
    stop_drawdown: float = -0.12

    def __post_init__(self):
        values = (self.reduce_volatility, self.stop_volatility,
                  self.reduce_drawdown, self.stop_drawdown)
        if any(isinstance(v, bool) or not math.isfinite(v) for v in values):
            raise ValueError("Rule thresholds must be finite numbers")
        if not 0 < self.reduce_volatility < self.stop_volatility:
            raise ValueError("Require 0 < reduce_volatility < stop_volatility")
        if not -1 < self.stop_drawdown < self.reduce_drawdown < 0:
            raise ValueError("Require -1 < stop_drawdown < reduce_drawdown < 0")


def market_observations(panel, benchmark="US.QQQ"):
    """Trailing features include T close and never use T+1 or a centered window."""
    rows = panel.loc[panel.code.eq(benchmark), ["date", "close"]].copy()
    rows["date"] = pd.to_datetime(rows.date).dt.normalize()
    rows = rows.sort_values("date").set_index("date")
    if rows.empty or rows.index.has_duplicates:
        raise ValueError("Benchmark must have unique daily observations")
    close = pd.to_numeric(rows.close, errors="raise")
    if not (np.isfinite(close) & close.gt(0)).all():
        raise ValueError("Benchmark prices must be finite and positive; no fill allowed")
    out = pd.DataFrame(index=rows.index)
    out["benchmark_close"] = close
    out["benchmark_ma60"] = close.rolling(60, min_periods=60).mean()
    out["benchmark_vol20"] = close.pct_change(fill_method=None).rolling(
        20, min_periods=20).std(ddof=1) * np.sqrt(252)
    out["benchmark_drawdown63"] = close / close.rolling(63, min_periods=63).max() - 1
    return out


class FixedPolicy:
    def __init__(self, multiplier):
        if isinstance(multiplier, bool) or multiplier not in (0.0, 0.5, 1.0):
            raise ValueError("Multiplier must be exactly 0, 0.5 or 1")
        self.multiplier = float(multiplier)

    def __call__(self, state):
        return {"multiplier": self.multiplier, "reason": f"fixed_{self.multiplier:g}"}


class RulePolicy:
    def __init__(self, observations, config=None):
        if observations.index.has_duplicates:
            raise ValueError("Observation dates must be unique")
        self.observations = observations
        self.config = config or RuleConfig()

    def __call__(self, state):
        day = pd.Timestamp(state["date"]).normalize()
        if day not in self.observations.index:
            return {"multiplier": 0.0, "reason": "missing_market_observation"}
        row = self.observations.loc[day]
        columns = ["benchmark_close", "benchmark_ma60", "benchmark_vol20", "benchmark_drawdown63"]
        if not all(math.isfinite(float(row[c])) for c in columns):
            return {"multiplier": 0.0, "reason": "market_feature_warmup_or_missing"}
        config = self.config
        stop = []
        if row.benchmark_vol20 >= config.stop_volatility:
            stop.append("benchmark_volatility_stop")
        if row.benchmark_drawdown63 <= config.stop_drawdown:
            stop.append("benchmark_drawdown_stop")
        if stop:
            return {"multiplier": 0.0, "reason": ";".join(stop)}
        reduce = []
        if row.benchmark_vol20 >= config.reduce_volatility:
            reduce.append("benchmark_volatility_reduce")
        if row.benchmark_drawdown63 <= config.reduce_drawdown:
            reduce.append("benchmark_drawdown_reduce")
        if row.benchmark_close < row.benchmark_ma60:
            reduce.append("benchmark_below_ma60")
        if reduce:
            return {"multiplier": 0.5, "reason": ";".join(reduce)}
        return {"multiplier": 1.0, "reason": "market_rules_allow_full"}
