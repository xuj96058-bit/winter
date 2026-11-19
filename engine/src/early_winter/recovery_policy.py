"""Causal, stateful recovery policy for the separately recorded v0.3 experiment.

The multiplier is a target allowance relative to the original strategy, not a
claim about filled holdings. The simulator remains responsible for execution.
Create a fresh policy for each candidate replay and each frozen validation fold;
confirmation starts at zero when a new policy is activated.
"""
from dataclasses import dataclass
import math
from numbers import Integral, Real

import numpy as np
import pandas as pd

from .policies import RuleConfig


FEATURES = ("benchmark_close", "benchmark_ma60", "benchmark_vol20", "benchmark_drawdown63")


@dataclass(frozen=True)
class RecoveryConfig:
    reduce_volatility: float = .25
    stop_volatility: float = .35
    reduce_drawdown: float = -.06
    stop_drawdown: float = -.12
    recovery_margin: float = .15
    recovery_mode: str = "staged"
    confirmation_sessions: int = 3

    def __post_init__(self):
        RuleConfig(self.reduce_volatility, self.stop_volatility,
                   self.reduce_drawdown, self.stop_drawdown)
        if (isinstance(self.recovery_margin, bool)
                or not isinstance(self.recovery_margin, Real)
                or not math.isfinite(self.recovery_margin)
                or not 0 <= self.recovery_margin < 1):
            raise ValueError("recovery_margin must be finite and in [0, 1)")
        if self.recovery_mode not in ("direct", "staged"):
            raise ValueError("recovery_mode must be direct or staged")
        if (isinstance(self.confirmation_sessions, bool)
                or not isinstance(self.confirmation_sessions, Integral)
                or self.confirmation_sessions <= 0):
            raise ValueError("confirmation_sessions must be a positive integer")


class RecoveryPolicy:
    """Fast tightening and separately confirmed, scheduled recovery.

    Tightening uses the original volatility/drawdown/MA conditions. Releasing a
    stop requires volatility < stop_volatility * (1-margin) and drawdown >
    stop_drawdown * (1-margin); releasing half exposure uses the corresponding
    reduce thresholds and close >= MA60. Thus the negative drawdown release
    threshold is nearer zero. All comparisons use only the current session.

    Direct mode requests the largest currently eligible multiplier. Staged mode
    increases by only .5 at each qualifying scheduled review. The second stage
    additionally requires a positive actual holding and an effective budget,
    so an unfilled half-position request cannot masquerade as a completed stage.
    Positive holdings need not equal their exact target: engine funding/caps and
    price changes can prevent that. This policy never overrides those constraints.

    Confirmation counts observed trading sessions, including non-review days,
    but upward requests occur only on a review day. Missing observations,
    interrupted eligibility, and observed session gaps reset confirmation.
    """

    def __init__(self, observations, config=None):
        self.config = config if config is not None else RecoveryConfig()
        if not isinstance(self.config, RecoveryConfig):
            raise TypeError("config must be RecoveryConfig")
        if not isinstance(observations.index, pd.DatetimeIndex):
            raise ValueError("observations require a DatetimeIndex")
        if (observations.index.has_duplicates
                or not observations.index.is_monotonic_increasing
                or observations.index.tz is not None
                or not observations.index.equals(observations.index.normalize())):
            raise ValueError("observation dates must be unique, ordered, naive daily dates")
        if not set(FEATURES).issubset(observations.columns):
            raise ValueError("observations lack required market features")
        self.observations = observations.loc[:, FEATURES].copy()
        self._positions = {day: i for i, day in enumerate(observations.index)}
        self._last_day = None
        self._streak_key = None
        self._streak = 0

    def _reset(self):
        self._streak_key = None
        self._streak = 0

    @staticmethod
    def _exposure(state, key):
        value = state[key]
        if (isinstance(value, (bool, np.bool_)) or not isinstance(value, Real)
                or not math.isfinite(value) or value < 0):
            raise ValueError(f"{key} must be finite and nonnegative")
        return float(value)

    def __call__(self, state):
        day = pd.Timestamp(state["date"])
        if pd.isna(day) or day.tz is not None or day != day.normalize():
            raise ValueError("state date must be a timezone-naive session date")
        if self._last_day is not None and day <= self._last_day:
            raise ValueError("RecoveryPolicy must be called once per increasing session")
        current = state["previous_multiplier"]
        if isinstance(current, (bool, np.bool_)) or current not in (0, .5, 1):
            raise ValueError("previous_multiplier must be 0, .5 or 1")
        current = float(current)
        review = state["scheduled_review"]
        if not isinstance(review, (bool, np.bool_)):
            raise ValueError("scheduled_review must be Boolean")
        actual = self._exposure(state, "actual_gross")
        budget = self._exposure(state, "effective_gross_budget")
        position = self._positions.get(day)
        if (self._last_day is not None and position is not None
                and self._positions.get(self._last_day, -2) != position - 1):
            self._reset()
        self._last_day = day
        if position is None:
            self._reset()
            return {"multiplier": 0., "reason": "recovery_missing_market_observation"}
        row = self.observations.loc[day]
        if not all(math.isfinite(float(row[c])) for c in FEATURES):
            self._reset()
            return {"multiplier": 0., "reason": "recovery_market_feature_warmup_or_missing"}

        c = self.config
        volatility = float(row.benchmark_vol20)
        drawdown = float(row.benchmark_drawdown63)
        below_ma = row.benchmark_close < row.benchmark_ma60
        if volatility >= c.stop_volatility or drawdown <= c.stop_drawdown:
            allowance = 0.
        elif volatility >= c.reduce_volatility or drawdown <= c.reduce_drawdown or below_ma:
            allowance = .5
        else:
            allowance = 1.
        if allowance < current:
            self._reset()
            return {"multiplier": allowance, "reason": "recovery_immediate_risk_reduction"}
        if allowance == current:
            self._reset()
            return {"multiplier": current, "reason": "recovery_hold_current_risk_allowance"}

        release = 1. - c.recovery_margin
        half_ok = volatility < c.stop_volatility * release and drawdown > c.stop_drawdown * release
        full_ok = (volatility < c.reduce_volatility * release
                   and drawdown > c.reduce_drawdown * release and not below_ma)
        eligible = 1. if full_ok else (.5 if half_ok else 0.)
        if eligible <= current:
            self._reset()
            return {"multiplier": current, "reason": "recovery_wait_for_release_margin"}
        target = min(current + .5, eligible) if c.recovery_mode == "staged" else eligible
        if c.recovery_mode == "staged" and current == .5 and (actual <= 1e-10 or budget <= 1e-10):
            self._reset()
            return {"multiplier": current, "reason": "recovery_wait_for_actual_half_stage_exposure"}

        key = (current, target)
        self._streak = self._streak + 1 if self._streak_key == key else 1
        self._streak_key = key
        if self._streak < c.confirmation_sessions:
            return {"multiplier": current,
                    "reason": f"recovery_confirming_{self._streak}_of_{c.confirmation_sessions}"}
        if not review:
            return {"multiplier": current, "reason": "recovery_confirmed_wait_for_scheduled_review"}
        count = self._streak
        self._reset()
        return {"multiplier": float(target),
                "reason": f"recovery_{c.recovery_mode}_confirmed_{count}_sessions"}
