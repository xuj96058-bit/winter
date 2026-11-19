"""Frozen finite-search protocol and continuous walk-forward policy routing.

This module does not load data, run an optimizer, or reset simulator accounts.
The runner evaluates each candidate in its own full training replay and passes
only the frozen winner for each historical cutoff to the routing policy here.
"""
from __future__ import annotations

from copy import deepcopy
from itertools import product
import math
from numbers import Integral, Real

import numpy as np
import pandas as pd

from .policies import FixedPolicy, RuleConfig, RulePolicy


PARAMETER_NAMES = (
    "reduce_volatility", "stop_volatility", "reduce_drawdown", "stop_drawdown",
)
TIE_BREAK = [
    "score_rounded_12_desc", "drawdown_magnitude_asc",
    "total_turnover_asc", "candidate_id_asc",
]
FEATURE_WINDOWS = {"volatility": 20, "moving_average": 60, "drawdown": 63}
DEFAULT_PROTOCOL = {
    "stage": 2,
    "version": "0.2",
    "initial_train_sessions": 252,
    "validation_sessions": 63,
    "include_tail": True,
    "annualization": 252,
    "objective": "cagr_minus_max_drawdown",
    "feature_windows": FEATURE_WINDOWS.copy(),
    "tie_break": TIE_BREAK.copy(),
    "candidate_grid": {
        "reduce_volatility": [0.20, 0.25, 0.30],
        "stop_volatility": [0.35, 0.40],
        "reduce_drawdown": [-0.04, -0.06],
        "stop_drawdown": [-0.10, -0.12],
    },
}


def _positive_integer(value, name):
    if isinstance(value, bool) or not isinstance(value, Integral) or value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return int(value)


def _finite_number(value, name):
    if isinstance(value, bool) or not isinstance(value, Real) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    return float(value)


def _day(value, name="date"):
    try:
        result = pd.Timestamp(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"Invalid {name}: {value!r}") from exc
    if pd.isna(result) or result.tz is not None:
        raise ValueError(f"{name} must be a valid timezone-naive session date")
    if result != result.normalize():
        raise ValueError(f"{name} must be a date without a time component")
    return result


def _session_dates(dates):
    values = pd.DatetimeIndex([_day(value) for value in dates])
    if values.empty or values.has_duplicates or not values.is_monotonic_increasing:
        raise ValueError("Session dates must be nonempty, unique and increasing")
    return values


def validate_protocol(protocol):
    """Return a detached validated copy; candidate ordering is part of the protocol.

    The production default contains exactly 24 candidates. Smaller finite grids
    can be used for tests or a separately recorded experiment; grids larger than
    30 are rejected to retain the deliberately limited search budget.
    """
    if not isinstance(protocol, dict) or set(protocol) != set(DEFAULT_PROTOCOL):
        raise ValueError("Protocol must contain exactly the documented protocol fields")
    checked = deepcopy(protocol)
    if checked["stage"] != 2 or isinstance(checked["stage"], bool) or checked["version"] != "0.2":
        raise ValueError("Require stage 2 and version 0.2")
    for name in ("initial_train_sessions", "validation_sessions", "annualization"):
        checked[name] = _positive_integer(checked[name], name)
    if not isinstance(checked["include_tail"], bool):
        raise ValueError("include_tail must be a Boolean")
    if checked["objective"] != "cagr_minus_max_drawdown":
        raise ValueError("Objective is fixed as cagr_minus_max_drawdown")
    if checked["feature_windows"] != FEATURE_WINDOWS:
        raise ValueError("Feature windows must remain volatility 20, moving average 60, drawdown 63")
    if checked["tie_break"] != TIE_BREAK:
        raise ValueError("Tie-breaking order is fixed before training")
    grid = checked["candidate_grid"]
    if not isinstance(grid, dict) or set(grid) != set(PARAMETER_NAMES):
        raise ValueError("candidate_grid must contain exactly the four RuleConfig thresholds")
    count = 1
    for name in PARAMETER_NAMES:
        values = grid[name]
        if not isinstance(values, list) or not values:
            raise ValueError(f"candidate_grid.{name} must be a nonempty list")
        values = [_finite_number(value, name) for value in values]
        if len(values) != len(set(values)):
            raise ValueError(f"Duplicate candidate_grid values for {name}")
        grid[name] = values
        count *= len(values)
    if count > 30:
        raise ValueError("Finite search permits at most 30 candidate configurations")
    for values in product(*(grid[name] for name in PARAMETER_NAMES)):
        RuleConfig(**dict(zip(PARAMETER_NAMES, values)))
    return checked


def build_candidates(protocol=None):
    """Construct stable c001... identifiers in declared parameter/value order."""
    checked = validate_protocol(DEFAULT_PROTOCOL if protocol is None else protocol)
    grid = checked["candidate_grid"]
    return [
        {"candidate_id": f"c{index:03d}", "parameters": dict(zip(PARAMETER_NAMES, values))}
        for index, values in enumerate(product(*(grid[name] for name in PARAMETER_NAMES)), 1)
    ]


def build_folds(dates, initial_train_sessions=252, validation_sessions=63, include_tail=True):
    """Expanding historical training prefixes followed by disjoint validation blocks.

    Training includes the cutoff day's close. The first decision with the new
    policy is at the following validation close, and its orders remain T+1.
    """
    dates = _session_dates(dates)
    initial = _positive_integer(initial_train_sessions, "initial_train_sessions")
    block = _positive_integer(validation_sessions, "validation_sessions")
    if not isinstance(include_tail, bool):
        raise ValueError("include_tail must be a Boolean")
    if len(dates) <= initial:
        raise ValueError("At least one validation session is required after initial training")
    folds = []
    for start in range(initial, len(dates), block):
        end = min(start + block, len(dates)) - 1
        partial = end - start + 1 < block
        if partial and not include_tail:
            break
        folds.append({
            "fold_id": f"fold{len(folds) + 1:02d}",
            "train_start": dates[0].date().isoformat(),
            "train_end": dates[start - 1].date().isoformat(),
            "train_sessions": start,
            "validation_start": dates[start].date().isoformat(),
            "validation_end": dates[end].date().isoformat(),
            "validation_sessions": end - start + 1,
            "is_partial": partial,
            "train_start_index": 0,
            "train_end_index": start - 1,
            "validation_start_index": start,
            "validation_end_index": end,
        })
    if not folds:
        raise ValueError("No complete validation block remains; include_tail can include a short block")
    return folds


def score_curve(curve, initial_equity, annualization=252):
    """Score net-of-cost NAV; include the starting mark in maximum drawdown.

    CAGR uses every supplied daily close (including a possible unchanged first
    row), with 252 sessions/year by default. Costs already reduce engine equity
    and are never subtracted a second time. A validation slice must be supplied
    with the immediately preceding account mark as initial_equity.
    """
    initial = _finite_number(initial_equity, "initial_equity")
    annualization = _positive_integer(annualization, "annualization")
    if initial <= 0 or not isinstance(curve, pd.DataFrame) or curve.empty:
        raise ValueError("Scoring requires a nonempty curve and positive initial equity")
    if "equity" not in curve:
        raise ValueError("Curve must contain equity")
    if "date" in curve:
        _session_dates(curve["date"])
    nav = pd.to_numeric(curve["equity"], errors="raise").to_numpy(dtype=float)
    if not np.isfinite(nav).all() or (nav <= 0).any():
        raise ValueError("Curve equity must be finite and strictly positive")
    marks = np.concatenate(([initial], nav))
    mdd = float(np.min(marks / np.maximum.accumulate(marks) - 1.0))
    total_return = float(nav[-1] / initial - 1.0)
    cagr = math.expm1(math.log(float(nav[-1]) / initial) * annualization / len(nav))
    if not math.isfinite(cagr):
        raise ValueError("Annualized return overflowed")
    summary = {
        "sessions": len(nav), "initial_equity": initial,
        "ending_equity": float(nav[-1]), "total_return": total_return,
        "cagr": cagr, "max_drawdown": mdd, "drawdown_magnitude": abs(mdd),
        "score": cagr - abs(mdd), "average_close_gross": None,
    }
    for source, target, aggregation in (
        ("gross_exp", "average_close_gross", "mean"),
        ("turnover", "total_turnover", "sum"),
        ("cost", "total_costs", "sum"),
    ):
        if source in curve:
            values = pd.to_numeric(curve[source], errors="raise").to_numpy(dtype=float)
            if not np.isfinite(values).all() or (values < -1e-12).any():
                raise ValueError(f"{source} must be finite and nonnegative")
            summary[target] = float(values.mean() if aggregation == "mean" else values.sum())
    return summary


def rank_candidates(rows):
    """Rank by the recorded tie break without mutating candidate score rows."""
    checked = []
    seen = set()
    for row in rows:
        item = deepcopy(row)
        candidate_id = item.get("candidate_id")
        if not isinstance(candidate_id, str) or not candidate_id or candidate_id in seen:
            raise ValueError("Candidate rankings require unique nonempty candidate IDs")
        seen.add(candidate_id)
        for name in ("score", "drawdown_magnitude", "total_turnover"):
            item[name] = _finite_number(item.get(name), name)
        if item["drawdown_magnitude"] < 0 or item["total_turnover"] < 0:
            raise ValueError("Drawdown magnitude and turnover cannot be negative")
        checked.append(item)
    if not checked:
        raise ValueError("Cannot rank an empty candidate set")
    return sorted(checked, key=lambda row: (
        -round(row["score"], 12), row["drawdown_magnitude"],
        row["total_turnover"], row["candidate_id"],
    ))


def _decision(policy, state, prefix):
    decision = dict(policy(state))
    multiplier = decision.get("multiplier")
    if isinstance(multiplier, bool) or multiplier not in (0, 0.5, 1):
        raise ValueError("Policy decision must use action 0, 0.5 or 1")
    decision["reason"] = f"{prefix};{decision.get('reason', '')}"
    return decision


class BootstrapThenPolicy:
    """Common fixed-one account history until cutoff, then a control policy.

    This wrapper changes decisions only. The simulator still owns cash,
    holdings, pending orders, and its effective exposure budget continuously.
    """

    def __init__(self, cutoff, policy, bootstrap_policy=None):
        self.cutoff = _day(cutoff, "cutoff")
        self.policy = policy
        self.bootstrap_policy = bootstrap_policy if bootstrap_policy is not None else FixedPolicy(1)
        if not callable(policy) or not callable(self.bootstrap_policy):
            raise ValueError("Both policies must be callable")

    def policy_for_date(self, day):
        day = _day(day)
        bootstrap = day <= self.cutoff
        return {"phase": "bootstrap" if bootstrap else "validation",
                "training_cutoff": None if bootstrap else self.cutoff.date().isoformat(),
                "fold_id": None, "candidate_id": None}

    def __call__(self, state):
        bootstrap = _day(state["date"]) <= self.cutoff
        return _decision(self.bootstrap_policy if bootstrap else self.policy, state,
                         "bootstrap_fixed_one" if bootstrap else "validation_control")


class FrozenWalkForwardPolicy:
    """Apply already-selected fold rules within one uninterrupted account replay.

    A decision made on the last training/previous-fold day remains in the engine
    queue on the following day. Selecting a new policy never rewrites that order.
    ``selections`` is a fold_id-to-candidate mapping or a list of candidate
    objects that also contain fold_id. Extra selection audit fields are retained.
    """

    def __init__(self, observations, folds, selections, bootstrap_policy=None, candidates=None):
        self.folds = deepcopy(list(folds))
        if isinstance(selections, list):
            if any(not isinstance(item, dict) or "fold_id" not in item for item in selections):
                raise ValueError("Each selection must contain its fold_id")
            keys = [item["fold_id"] for item in selections]
            if len(keys) != len(set(keys)):
                raise ValueError("Selection fold IDs must be unique")
            selections = {item["fold_id"]: item for item in selections}
        if not isinstance(selections, dict):
            raise ValueError("selections must map fold IDs to candidates or be a selection list")
        self.selections = deepcopy(selections)
        self.bootstrap_policy = bootstrap_policy if bootstrap_policy is not None else FixedPolicy(1)
        if not self.folds or not callable(self.bootstrap_policy):
            raise ValueError("Frozen policy requires folds and a callable bootstrap policy")
        allowed = build_candidates() if candidates is None else deepcopy(list(candidates))
        known = {}
        for candidate in allowed:
            cid = candidate["candidate_id"]
            parameters = candidate["parameters"]
            if not isinstance(cid, str) or not cid or cid in known:
                raise ValueError("Candidate definitions require unique nonempty IDs")
            if set(parameters) != set(PARAMETER_NAMES):
                raise ValueError("Candidate parameters must contain the four rule thresholds")
            RuleConfig(**parameters)
            known[cid] = parameters
        fold_ids = [fold["fold_id"] for fold in self.folds]
        if len(fold_ids) != len(set(fold_ids)) or set(selections) != set(fold_ids):
            raise ValueError("Selections must match every unique fold ID exactly")
        self._routes = []
        previous = None
        for fold in self.folds:
            train_start = _day(fold["train_start"], "train_start")
            cutoff = _day(fold["train_end"], "train_end")
            start = _day(fold["validation_start"], "validation_start")
            end = _day(fold["validation_end"], "validation_end")
            train_n = _positive_integer(fold["train_sessions"], "train_sessions")
            val_n = _positive_integer(fold["validation_sessions"], "validation_sessions")
            if not train_start <= cutoff < start <= end:
                raise ValueError("Training cutoff must be strictly before validation")
            if (fold["train_start_index"] != 0 or fold["train_end_index"] != train_n - 1
                    or fold["validation_start_index"] != train_n
                    or fold["validation_end_index"] != train_n + val_n - 1):
                raise ValueError("Fold indices must describe an expanding prefix and following validation block")
            if previous is not None:
                if (train_start != previous["train_start"] or cutoff != previous["end"]
                        or start <= previous["end"] or train_n != previous["next_train_n"]):
                    raise ValueError("Folds must be chronological, contiguous and expanding")
            selected = self.selections[fold["fold_id"]]
            cid = selected.get("candidate_id")
            parameters = selected.get("parameters")
            if cid not in known or parameters != known[cid]:
                raise ValueError("Selected candidate must match the predeclared candidate grid")
            self._routes.append({
                "fold_id": fold["fold_id"], "candidate_id": cid,
                "training_cutoff": cutoff.date().isoformat(),
                "phase": "validation", "start": start, "end": end,
                "parameters": deepcopy(parameters),
                "policy": RulePolicy(observations, RuleConfig(**parameters)),
            })
            previous = {"train_start": train_start, "end": end, "next_train_n": train_n + val_n}
        self.cutoff = _day(self.folds[0]["train_end"])

    def _route(self, day):
        day = _day(day)
        if day <= self.cutoff:
            return None
        for route in self._routes:
            if route["start"] <= day <= route["end"]:
                return route
        raise ValueError(f"No frozen validation policy covers {day.date().isoformat()}")

    def policy_for_date(self, day):
        route = self._route(day)
        if route is None:
            return {"fold_id": None, "candidate_id": None, "training_cutoff": None,
                    "phase": "bootstrap", "parameters": None}
        return {name: deepcopy(route[name]) for name in (
            "fold_id", "candidate_id", "training_cutoff", "phase", "parameters",
        )}

    def provenance(self, dates):
        rows = []
        for day in _session_dates(dates):
            info = self.policy_for_date(day)
            info.pop("parameters")
            rows.append({"date": day, **info})
        return pd.DataFrame(rows)

    def __call__(self, state):
        route = self._route(state["date"])
        if route is None:
            return _decision(self.bootstrap_policy, state, "bootstrap_fixed_one")
        return _decision(route["policy"], state,
                         f"{route['fold_id']};{route['candidate_id']};trained_through={route['training_cutoff']}")
