"""Raw net-NAV metrics and user-approved within-cohort v0.3 scoring.

Scores compare candidates in one historical cohort, not absolute quality.
Costs must already be included in NAV. This module neither charges costs again
nor credits cash interest. Supplied risk-free returns are a Sharpe comparator.
"""
from __future__ import annotations

from copy import deepcopy
import math
from numbers import Integral, Real

import numpy as np
import pandas as pd

from .training import score_curve

WEIGHTS = {"sharpe": 0.35, "drawdown": 0.25, "return": 0.25, "stability": 0.15}
DEFAULT_SCORING_PROTOCOL = {
    "version": "0.3",
    "weights": WEIGHTS.copy(),
    "annualization": 252,
    "period_sessions": 21,
    "sharpe_volatility_floor": 1e-12,
    "normalization": "same_cohort_minmax_equal_finite_neutral_50",
    "drawdown_components": ["drawdown_magnitude", "max_underwater_sessions"],
    "stability_components": ["positive_period_ratio", "net_return_volatility",
                             "longest_nonpositive_periods"],
}
METRIC_DIRECTIONS = {
    "sharpe": True, "drawdown_magnitude": False,
    "max_underwater_sessions": False, "total_return": True,
    "positive_period_ratio": True, "net_return_volatility": False,
    "longest_nonpositive_periods": False,
}


def _number(value, name):
    if isinstance(value, bool) or not isinstance(value, Real) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    return float(value)


def validate_scoring_protocol(protocol=None):
    """Return a detached specification with no fixed performance targets."""
    checked = deepcopy(DEFAULT_SCORING_PROTOCOL if protocol is None else protocol)
    if not isinstance(checked, dict) or set(checked) != set(DEFAULT_SCORING_PROTOCOL):
        raise ValueError("Scoring protocol must contain exactly the documented fields")
    for name in ("version", "weights", "normalization", "drawdown_components", "stability_components"):
        if checked[name] != DEFAULT_SCORING_PROTOCOL[name]:
            raise ValueError(f"{name} must match the approved v0.3 group-scoring definition")
    for name in ("annualization", "period_sessions"):
        value = checked[name]
        if isinstance(value, bool) or not isinstance(value, Integral) or value <= 0:
            raise ValueError(f"{name} must be a positive integer")
        checked[name] = int(value)
    checked["sharpe_volatility_floor"] = _number(checked["sharpe_volatility_floor"], "sharpe_volatility_floor")
    if checked["sharpe_volatility_floor"] < 0:
        raise ValueError("sharpe_volatility_floor cannot be negative")
    return checked


def _risk_free_returns(curve, risk_free_daily):
    if risk_free_daily is None:
        return np.zeros(len(curve)), "zero_rate_research_assumption"
    if isinstance(risk_free_daily, pd.Series):
        index = risk_free_daily.index
        positional = isinstance(index, pd.RangeIndex) and index.equals(pd.RangeIndex(len(curve)))
        if not positional:
            if "date" not in curve:
                raise ValueError("Dated risk-free returns require curve dates")
            try:
                supplied = pd.DatetimeIndex(pd.to_datetime(index, errors="raise"))
                expected = pd.DatetimeIndex(pd.to_datetime(curve["date"], errors="raise"))
            except (TypeError, ValueError) as exc:
                raise ValueError("Risk-free index must match curve session dates exactly") from exc
            if supplied.tz is not None or supplied.has_duplicates or not supplied.equals(expected):
                raise ValueError("Risk-free dates must match curve session dates exactly; no filling")
    try:
        values = np.asarray(risk_free_daily, dtype=float)
    except (TypeError, ValueError) as exc:
        raise ValueError("Risk-free daily returns must be numeric") from exc
    if values.ndim != 1 or len(values) != len(curve):
        raise ValueError("Risk-free daily returns require exactly one value per curve session")
    if not np.isfinite(values).all() or (values <= -1).any():
        raise ValueError("Risk-free returns must be finite and greater than -1")
    return values, "supplied_aligned_daily_returns"


def _longest_true_run(values):
    longest = current = 0
    for value in values:
        current = current + 1 if value else 0
        longest = max(longest, current)
    return int(longest)


def score_curve_v3(curve, initial_equity, protocol=None, risk_free_daily=None):
    """Compute raw metrics; use score_group_v3 for a comparable total.

    initial_equity is the immediately preceding account mark. Daily returns and
    drawdown include it. Risk-free values are daily simple returns, not annual
    percentage yields; dated series must match exactly. Omitted rates explicitly
    use a zero-rate research assumption.

    Underwater duration counts consecutive session closes strictly below the
    running peak, including unresolved terminal runs; an equal/new high resets
    it. Complete consecutive 21-session periods start from their preceding
    account marks. Positive periods have net total return > 0 (not cash-relative
    return). Short tails are excluded only from complete-period statistics.
    """
    spec = validate_scoring_protocol(protocol)
    result = score_curve(curve, initial_equity, spec["annualization"])
    result["legacy_cagr_minus_drawdown"] = result.pop("score")
    nav = pd.to_numeric(curve["equity"], errors="raise").to_numpy(dtype=float)
    marks = np.concatenate(([float(initial_equity)], nav))
    returns = marks[1:] / marks[:-1] - 1.0
    risk_free, source = _risk_free_returns(curve, risk_free_daily)
    excess = returns - risk_free
    excess_std = float(np.std(excess, ddof=1)) if len(excess) >= 2 else None
    net_volatility = float(np.std(returns, ddof=1) * math.sqrt(spec["annualization"])) if len(returns) >= 2 else None
    warnings = []
    if source == "zero_rate_research_assumption":
        warnings.append("No risk-free series supplied; zero-rate research assumption used.")
    if excess_std is None or excess_std <= spec["sharpe_volatility_floor"]:
        sharpe = None
        warnings.append("Sharpe undefined for insufficient or near-zero excess-return volatility; group component scores zero.")
    else:
        sharpe = float(np.mean(excess) / excess_std * math.sqrt(spec["annualization"]))
        if not math.isfinite(sharpe):
            raise ValueError("Nonfinite Sharpe ratio")
    underwater = marks[1:] < np.maximum.accumulate(marks)[1:]
    size = spec["period_sessions"]
    periods = []
    for start in range(0, len(nav) - size + 1, size):
        end = start + size
        net_return = float(marks[end] / marks[start] - 1.0)
        item = {"start_index": start, "end_index": end - 1, "sessions": size,
                "initial_equity": float(marks[start]), "ending_equity": float(marks[end]),
                "total_return": net_return, "positive": bool(net_return > 0)}
        if "date" in curve:
            item.update(start=pd.Timestamp(curve["date"].iloc[start]).date().isoformat(),
                        end=pd.Timestamp(curve["date"].iloc[end - 1]).date().isoformat())
        periods.append(item)
    positive_count = sum(period["positive"] for period in periods)
    if not periods:
        warnings.append("No complete stability periods; stability is undefined and its group component scores zero.")
    result.update(
        score=None, score_valid_for_selection=False, requires_group_scaling=True,
        sharpe=sharpe, sharpe_defined=sharpe is not None,
        daily_excess_return_mean=float(np.mean(excess)), daily_excess_return_std=excess_std,
        max_underwater_sessions=_longest_true_run(underwater),
        positive_period_ratio=float(positive_count / len(periods)) if periods else None,
        net_return_volatility=net_volatility,
        longest_nonpositive_periods=_longest_true_run(not item["positive"] for item in periods) if periods else None,
        stability_complete_periods=len(periods), stability_positive_periods=positive_count,
        stability_excluded_tail_sessions=len(nav) % size, stability_periods=periods,
        risk_free_assumption=source,
        cash_interest_treatment="NAV as supplied; scorer does not credit cash interest",
        scoring_protocol=spec, warnings=warnings,
    )
    if "date" in curve:
        start = pd.Timestamp(curve["date"].iloc[0]).date().isoformat()
        end = pd.Timestamp(curve["date"].iloc[-1]).date().isoformat()
        result.update(evaluation_start=start, evaluation_end=end, period_start=start, period_end=end)
    return result


def score_group_v3(rows, protocol=None):
    """Copy and score raw metric rows only within this comparable cohort.

    Finite submetrics use min-max [0,100], with lower-better metrics inverted.
    Equal finite values receive neutral 50. Undefined values receive zero and
    do not affect ranges. Drawdown averages two submetrics; stability averages
    three. No complete periods means stability zero and invalid-for-selection.

    Group training candidates within one cutoff, never with validation/future
    periods. Diagnostics likewise need a predeclared same-period cohort.
    Competitor changes can change relative scores, so ranges are persisted.
    """
    if not isinstance(rows, (list, tuple)) or not rows:
        raise ValueError("Group scoring requires a nonempty list of raw metric rows")
    if any(not isinstance(row, dict) for row in rows):
        raise ValueError("Every group member must be a metric dictionary")
    spec = validate_scoring_protocol(protocol if protocol is not None else rows[0].get("scoring_protocol"))
    copied = deepcopy(list(rows))
    for field in ("sessions", "evaluation_start", "evaluation_end", "period_start", "period_end", "start", "end"):
        if any(row.get(field) != copied[0].get(field) for row in copied):
            raise ValueError(f"Cohort members must have identical {field}")
    if any(row.get("scoring_protocol", spec) != spec for row in copied):
        raise ValueError("Cohort members must use the same scoring protocol")
    metrics = {}
    ranges = {}
    for name, higher_is_better in METRIC_DIRECTIONS.items():
        values = []
        for row in copied:
            if name not in row:
                raise ValueError(f"Missing cohort metric: {name}")
            raw = row[name]
            values.append(None if raw is None else _number(raw, name))
        finite = [value for value in values if value is not None]
        low, high = (min(finite), max(finite)) if finite else (None, None)
        ranges[name] = {"minimum": low, "maximum": high, "finite_count": len(finite),
                        "higher_is_better": higher_is_better}
        scaled = []
        for value in values:
            if value is None:
                scaled.append(0.0)
            elif high == low:
                scaled.append(50.0)
            else:
                fraction = (value - low) / (high - low)
                scaled.append(float(100.0 * (fraction if higher_is_better else 1.0 - fraction)))
        metrics[name] = scaled
    for index, row in enumerate(copied):
        submetrics = {name: values[index] for name, values in metrics.items()}
        complete = row.get("stability_complete_periods")
        if isinstance(complete, bool) or not isinstance(complete, Integral) or complete < 0:
            raise ValueError("stability_complete_periods must be a nonnegative integer")
        components = {
            "sharpe": submetrics["sharpe"],
            "drawdown": float(np.mean([submetrics[name] for name in spec["drawdown_components"]])),
            "return": submetrics["total_return"],
            "stability": float(np.mean([submetrics[name] for name in spec["stability_components"]])) if complete else 0.0,
        }
        row.update(score=float(sum(spec["weights"][name] * value for name, value in components.items())),
                   component_scores=components, submetric_scores=submetrics,
                   score_valid_for_selection=bool(complete), requires_group_scaling=False,
                   group_normalization={"cohort_size": len(copied), "ranges": deepcopy(ranges),
                                        "equal_finite_score": 50.0, "undefined_score": 0.0},
                   scoring_protocol=deepcopy(spec))
    return copied
