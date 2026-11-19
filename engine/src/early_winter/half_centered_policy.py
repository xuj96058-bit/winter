"""Half-centered risk control with an independent, causal strategy risk signal.

The shadow account is the unchanged baseline strategy, not this policy's own
account. It continues to supply observations while the policy is in cash.
"""
from dataclasses import dataclass
import math
from numbers import Integral, Real

import numpy as np
import pandas as pd

from .recovery_policy import FEATURES


SHADOW_FEATURES = ("shadow_return20", "shadow_volatility21", "shadow_drawdown63")


def _dates(index, name):
    if not isinstance(index, pd.DatetimeIndex):
        raise ValueError(f"{name} must be a DatetimeIndex")
    if (index.tz is not None or index.has_duplicates or not index.is_monotonic_increasing
            or not index.equals(index.normalize())):
        raise ValueError(f"{name} must contain unique, ordered, naive session dates")


def build_shadow_observations(observations, baseline_curve):
    """Join trailing baseline NAV features without filling or using future rows.

    Return20 needs21 NAV marks; volatility21 uses21 daily returns (22 marks);
    drawdown63 compares with the trailing63 observed closes. The supplied
    unchanged baseline curve must itself be causally simulated and net of costs.
    """
    _dates(observations.index, "Market observation dates")
    if not set(FEATURES).issubset(observations.columns):
        raise ValueError("Missing market observations")
    if not {"date", "equity"}.issubset(baseline_curve.columns) or baseline_curve.empty:
        raise ValueError("Shadow curve requires nonempty date/equity columns")
    dates = pd.DatetimeIndex(pd.to_datetime(baseline_curve["date"], errors="raise"))
    _dates(dates, "Shadow curve dates")
    nav = pd.Series(pd.to_numeric(baseline_curve["equity"], errors="raise").to_numpy(dtype=float), index=dates)
    if not np.isfinite(nav).all() or (nav <= 0).any():
        raise ValueError("Shadow NAV must be finite and positive")
    features = pd.DataFrame(index=dates)
    features["shadow_return20"] = nav / nav.shift(20) - 1.
    features["shadow_volatility21"] = nav.pct_change(fill_method=None).rolling(21, min_periods=21).std(ddof=1) * np.sqrt(252)
    features["shadow_drawdown63"] = nav / nav.rolling(63, min_periods=63).max() - 1.
    return observations.drop(columns=list(SHADOW_FEATURES), errors="ignore").join(features, how="left")


@dataclass(frozen=True)
class HalfCenteredConfig:
    enable_boost: bool = True
    shadow_vol_limit: float = .25
    shadow_stop_drawdown: float = -.08
    confirmation_sessions: int = 3
    cooldown_sessions: int = 5

    def __post_init__(self):
        if not isinstance(self.enable_boost, bool):
            raise ValueError("enable_boost must be Boolean")
        if (isinstance(self.shadow_vol_limit, bool) or not isinstance(self.shadow_vol_limit, Real)
                or not math.isfinite(self.shadow_vol_limit) or self.shadow_vol_limit <= 0):
            raise ValueError("shadow_vol_limit must be finite and positive")
        if (isinstance(self.shadow_stop_drawdown, bool) or not isinstance(self.shadow_stop_drawdown, Real)
                or not math.isfinite(self.shadow_stop_drawdown) or not -1 < self.shadow_stop_drawdown < -.04):
            raise ValueError("shadow_stop_drawdown must be below the -.04 full-exposure recovery gate")
        for name in ("confirmation_sessions", "cooldown_sessions"):
            value = getattr(self, name)
            minimum = 1 if name == "confirmation_sessions" else 0
            if isinstance(value, bool) or not isinstance(value, Integral) or value < minimum:
                raise ValueError(f"{name} must be an integer >= {minimum}")


class HalfCenteredPolicy:
    """Default half exposure, explicit emergency exits and selective full exposure.

    Emergency: QQQ volatility>=40%, QQQ drawdown<=-12%, or the independent
    baseline drawdown breaches the selected shadow stop. Full eligibility:
    QQQ close>=MA60, volatility<=25%, drawdown>-6%; baseline20-session return>0,
    baseline21-return volatility<=limit and baseline63-close drawdown>-4%.

    Increases require confirmation and a scheduled review; cash recovers to
    half before full, and full requires actual positive holdings and budget.
    Five observed sessions after a full-to-half cut are held out of boost
    confirmation. A fresh policy preserves already-held full exposure when the
    current gates remain healthy; only new increases require confirmation.
    Physical account state and pending orders remain with the simulator.
    """
    def __init__(self, observations, config=None):
        self.config = config if config is not None else HalfCenteredConfig()
        if not isinstance(self.config, HalfCenteredConfig):
            raise TypeError("config must be HalfCenteredConfig")
        _dates(observations.index, "Observation dates")
        if not (set(FEATURES) | set(SHADOW_FEATURES)).issubset(observations.columns):
            raise ValueError("Missing market or shadow features")
        self.observations = observations.loc[:, [*FEATURES, *SHADOW_FEATURES]].copy()
        self._positions = {day: i for i, day in enumerate(observations.index)}
        self._last_day = None
        self._streak_key = None
        self._streak = 0
        self._cooldown = 0

    def _reset_confirmation(self):
        self._streak_key = None
        self._streak = 0

    @staticmethod
    def _nonnegative(state, name):
        value = state[name]
        if isinstance(value, (bool, np.bool_)) or not isinstance(value, Real) or not math.isfinite(value) or value < 0:
            raise ValueError(f"{name} must be finite and nonnegative")
        return float(value)

    def __call__(self, state):
        day = pd.Timestamp(state["date"])
        if pd.isna(day) or day.tz is not None or day != day.normalize():
            raise ValueError("State date must be a naive session date")
        if self._last_day is not None and day <= self._last_day:
            raise ValueError("Policy must be called once per increasing session")
        current = state["previous_multiplier"]
        if isinstance(current, (bool, np.bool_)) or current not in (0, .5, 1):
            raise ValueError("previous_multiplier must be0,.5,1")
        current = float(current)
        review = state["scheduled_review"]
        if not isinstance(review, (bool, np.bool_)):
            raise ValueError("scheduled_review must be Boolean")
        actual = self._nonnegative(state, "actual_gross")
        budget = self._nonnegative(state, "effective_gross_budget")
        first = self._last_day is None
        position = self._positions.get(day)
        if (not first and position is not None
                and self._positions.get(self._last_day, -2) != position - 1):
            self._reset_confirmation()
        self._last_day = day
        cooldown_active = self._cooldown > 0
        if cooldown_active:
            self._cooldown -= 1
        if position is None:
            self._reset_confirmation()
            return {"multiplier": 0., "reason": "half_missing_market_observation"}
        row = self.observations.loc[day]
        if not all(math.isfinite(float(row[name])) for name in FEATURES):
            self._reset_confirmation()
            return {"multiplier": 0., "reason": "half_invalid_market_observation"}
        shadow_complete = all(math.isfinite(float(row[name])) for name in SHADOW_FEATURES)
        shadow_dd = float(row.shadow_drawdown63)
        emergency = (row.benchmark_vol20 >= .40 or row.benchmark_drawdown63 <= -.12
                     or (math.isfinite(shadow_dd) and shadow_dd <= self.config.shadow_stop_drawdown))
        if emergency:
            self._reset_confirmation()
            return {"multiplier": 0., "reason": "half_emergency_market_or_shadow_risk"}
        healthy = (shadow_complete and row.benchmark_close >= row.benchmark_ma60
                   and row.benchmark_vol20 <= .25 and row.benchmark_drawdown63 > -.06
                   and row.shadow_return20 > 0 and row.shadow_volatility21 <= self.config.shadow_vol_limit
                   and row.shadow_drawdown63 > -.04)
        want_full = self.config.enable_boost and healthy
        if current == 1.:
            if want_full:
                self._reset_confirmation()
                return {"multiplier": 1., "reason": "half_hold_healthy_full_exposure"}
            self._cooldown = self.config.cooldown_sessions
            self._reset_confirmation()
            return {"multiplier": .5, "reason": "half_reduce_to_default_and_start_cooldown"}
        if current == .5 and (not want_full or cooldown_active):
            self._reset_confirmation()
            reason = "half_cooldown" if cooldown_active else "half_default_no_full_eligibility"
            return {"multiplier": .5, "reason": reason}
        target = .5 if current == 0 else 1.
        if target == 1. and (actual <= 1e-10 or budget <= 1e-10):
            self._reset_confirmation()
            return {"multiplier": .5, "reason": "half_wait_for_actual_half_stage"}
        key = (current, target)
        self._streak = self._streak + 1 if self._streak_key == key else 1
        self._streak_key = key
        if self._streak < self.config.confirmation_sessions:
            return {"multiplier": current, "reason": f"half_confirming_{self._streak}_of_{self.config.confirmation_sessions}"}
        if not review:
            return {"multiplier": current, "reason": "half_confirmed_wait_for_review"}
        self._reset_confirmation()
        return {"multiplier": target, "reason": "half_restore_half" if target == .5 else "half_confirmed_boost"}
