"""Bounded causal factor programs and exposure combinations for research.

Programs are data, never Python expressions. Each node can refer only to earlier
nodes. Signals use observations available at the current close; the unchanged
replay engine schedules their orders for the next session. No fitting or filling
uses the future suffix. All performance remains retrospective development.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math
from numbers import Real

import numpy as np
import pandas as pd


VERSION = "factor-strategy-1"
FEATURES = ("benchmark_close", "benchmark_ma60", "benchmark_vol20",
            "benchmark_drawdown63", "shadow_return20", "shadow_volatility21",
            "shadow_drawdown63")
WINDOWS = (1, 2, 3, 5, 10, 20, 21, 40, 60, 63)
WEIGHTS = (-2, -1, -.5, .5, 1, 2)
MAX_NODES = 12
NORMALIZATION_WINDOW = 63
DIVISION_FLOOR = 1e-12


def _object(properties):
    return {"type": "object", "properties": properties,
            "required": list(properties), "additionalProperties": False}


def strategy_schema():
    """Finite JSON schema supported by both research clients; semantics below."""
    reference = {"type": "integer", "minimum": 0, "maximum": MAX_NODES - 2}
    nodes = [
        _object({"op": {"type": "string", "const": "feature"}, "name": {"type": "string", "enum": list(FEATURES)}}),
        _object({"op": {"type": "string", "const": "constant"}, "value": {"type": "number", "minimum": -10, "maximum": 10}}),
        _object({"op": {"type": "string", "enum": ["add", "sub", "mul", "div"]},
                 "left": reference, "right": reference}),
        _object({"op": {"type": "string", "enum": ["neg", "abs"]}, "input": reference}),
        _object({"op": {"type": "string", "enum": ["mean", "lag"]}, "input": reference,
                 "window": {"type": "integer", "enum": list(WINDOWS)}}),
        _object({"op": {"type": "string", "const": "std"}, "input": reference,
                 "window": {"type": "integer", "enum": list(WINDOWS[1:])}}),
    ]
    factor = _object({"name": {"type": "string", "minLength": 1, "maxLength": 40},
                      "expression": {"type": "array", "minItems": 1, "maxItems": MAX_NODES,
                                     "items": {"anyOf": nodes}},
                      "weight": {"type": "number", "enum": list(WEIGHTS)}})
    return _object({"factors": {"type": "array", "minItems": 1, "maxItems": 4, "items": factor},
                    "lower_threshold": {"type": "number", "minimum": -3, "maximum": 3},
                    "upper_threshold": {"type": "number", "minimum": -3, "maximum": 3},
                    "confirmation_sessions": {"type": "integer", "minimum": 1, "maximum": 5}})


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _program(expression):
    """Validate a topological program and return a canonical expression tree."""
    if not isinstance(expression, list) or not 1 <= len(expression) <= MAX_NODES:
        raise ValueError("Factor expression must contain 1 to 12 nodes")
    trees, references, has_feature = [], [], []
    for index, node in enumerate(expression):
        if not isinstance(node, dict) or not isinstance(node.get("op"), str):
            raise ValueError("Factor nodes must be operation objects")
        op = node["op"]
        keys = ({"op", "name"} if op == "feature" else {"op", "value"} if op == "constant" else
                {"op", "left", "right"} if op in ("add", "sub", "mul", "div") else
                {"op", "input"} if op in ("neg", "abs") else
                {"op", "input", "window"} if op in ("mean", "std", "lag") else None)
        if keys is None or set(node) != keys:
            raise ValueError("Unknown factor operation or unexpected node fields")
        refs = [node[key] for key in ("left", "right", "input") if key in node]
        if any(type(ref) is not int or not 0 <= ref < index for ref in refs):
            raise ValueError("Factor references must point strictly to earlier nodes")
        references.append(refs)
        if op == "feature":
            if node["name"] not in FEATURES:
                raise ValueError("Factor feature is not in the causal allowlist")
            tree = [op, node["name"]]
        elif op == "constant":
            if not _number(node["value"]) or not -10 <= node["value"] <= 10:
                raise ValueError("Factor constant must be finite and between -10 and 10")
            tree = [op, float(node["value"])]
        else:
            children = [trees[ref] for ref in refs]
            if op in ("add", "mul"):
                children.sort(key=lambda item: json.dumps(item, sort_keys=True))
            tree = [op, *children]
            if "window" in node:
                if type(node["window"]) is not int or node["window"] not in WINDOWS or (op == "std" and node["window"] < 2):
                    raise ValueError("Factor windows must be positive allowlisted trailing windows")
                tree.append(node["window"])
        trees.append(tree)
        has_feature.append(op == "feature" or any(has_feature[ref] for ref in refs))
    reachable, pending = set(), [len(expression) - 1]
    while pending:
        index = pending.pop()
        if index not in reachable:
            reachable.add(index)
            pending.extend(references[index])
    if len(reachable) != len(expression):
        raise ValueError("Factor program contains unused nodes")
    if not has_feature[-1]:
        raise ValueError("Factor output must depend on a permitted feature")
    return trees[-1]


def validate_strategy(spec):
    """Reject unknown fields, unsafe programs, duplicate factors and bad gates."""
    fields = {"factors", "lower_threshold", "upper_threshold", "confirmation_sessions"}
    if not isinstance(spec, dict) or set(spec) != fields:
        raise ValueError("Invalid factor strategy fields")
    if not isinstance(spec["factors"], list) or not 1 <= len(spec["factors"]) <= 4:
        raise ValueError("A strategy requires 1 to 4 factors")
    names, expressions = set(), set()
    for factor in spec["factors"]:
        if not isinstance(factor, dict) or set(factor) != {"name", "expression", "weight"}:
            raise ValueError("Invalid factor fields")
        name = factor["name"]
        if (not isinstance(name, str) or not 1 <= len(name) <= 40 or
                not name[0].isascii() or not name[0].isalnum() or
                any(not c.isascii() or not (c.isalnum() or c in "_-") for c in name) or name in names):
            raise ValueError("Factor names must be unique short ASCII identifiers")
        names.add(name)
        if not _number(factor["weight"]) or factor["weight"] not in WEIGHTS:
            raise ValueError("Factor weight must be a nonzero allowlisted value")
        expression = json.dumps(_program(factor["expression"]), separators=(",", ":"))
        if expression in expressions:
            raise ValueError("Duplicate factor expressions are not permitted")
        expressions.add(expression)
    lower, upper = spec["lower_threshold"], spec["upper_threshold"]
    if not _number(lower) or not _number(upper) or not -3 <= lower < upper <= 3:
        raise ValueError("Require finite -3 <= lower_threshold < upper_threshold <= 3")
    if type(spec["confirmation_sessions"]) is not int or not 1 <= spec["confirmation_sessions"] <= 5:
        raise ValueError("confirmation_sessions must be an integer from 1 to 5")


def strategy_signature(spec):
    """Identity ignores names, factor/node ordering and global weight scaling."""
    validate_strategy(spec)
    total_weight = sum(abs(float(factor["weight"])) for factor in spec["factors"])
    factors = [{"expression": _program(factor["expression"]), "weight": float(factor["weight"]) / total_weight}
               for factor in spec["factors"]]
    factors.sort(key=lambda item: json.dumps(item, sort_keys=True))
    canonical = {"version": VERSION, "factors": factors,
                 "lower_threshold": float(spec["lower_threshold"]), "upper_threshold": float(spec["upper_threshold"]),
                 "confirmation_sessions": spec["confirmation_sessions"]}
    return hashlib.sha256(json.dumps(canonical, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode("utf-8")).hexdigest()


def _observations(observations):
    if not isinstance(observations, pd.DataFrame) or not isinstance(observations.index, pd.DatetimeIndex):
        raise ValueError("Factor observations require a DataFrame with session dates")
    dates = observations.index
    if (dates.hasnans or dates.tz is not None or dates.has_duplicates or
            not dates.is_monotonic_increasing or not dates.equals(dates.normalize())):
        raise ValueError("Factor observation dates must be ordered unique naive sessions")
    if observations.columns.has_duplicates:
        raise ValueError("Factor observation columns must be unique")


def _finite(series):
    return series.where(np.isfinite(series), np.nan)


def compute_factors(observations, spec):
    """Return raw:<name>, factor:<name> (causal z-score), combination_score.

    Trailing normalization includes the current close and requires all 63 values.
    A constant or invalid factor is missing, never silently replaced or omitted.
    """
    validate_strategy(spec)
    _observations(observations)
    result = pd.DataFrame(index=observations.index.copy())
    result.index.name = "date"
    normalized = []
    total_weight = sum(abs(float(factor["weight"])) for factor in spec["factors"])
    for factor in spec["factors"]:
        values = []
        for node in factor["expression"]:
            op = node["op"]
            with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
                if op == "feature":
                    if node["name"] not in observations:
                        raise ValueError("Missing factor observation column: " + node["name"])
                    value = pd.to_numeric(observations[node["name"]], errors="raise").astype(float)
                elif op == "constant":
                    value = pd.Series(float(node["value"]), index=observations.index)
                elif op in ("add", "sub", "mul", "div"):
                    left, right = values[node["left"]], values[node["right"]]
                    if op == "add": value = left + right
                    elif op == "sub": value = left - right
                    elif op == "mul": value = left * right
                    else: value = left / right.where(right.abs() > DIVISION_FLOOR)
                elif op == "neg": value = -values[node["input"]]
                elif op == "abs": value = values[node["input"]].abs()
                elif op == "lag": value = values[node["input"]].shift(node["window"])
                else:
                    rolling = values[node["input"]].rolling(node["window"], min_periods=node["window"])
                    value = rolling.mean() if op == "mean" else rolling.std(ddof=1)
            values.append(_finite(value))
        raw = values[-1]
        rolling = raw.rolling(NORMALIZATION_WINDOW, min_periods=NORMALIZATION_WINDOW)
        deviation = rolling.std(ddof=1)
        signal = _finite((raw - rolling.mean()) / deviation.where(deviation > DIVISION_FLOOR)).clip(-3, 3)
        result["raw:" + factor["name"]] = raw
        result["factor:" + factor["name"]] = signal
        # Canonical ordering and normalized weights make semantically identical
        # factor permutations/scalings produce the exact same floating result.
        order = json.dumps(_program(factor["expression"]), sort_keys=True)
        normalized.append((order, signal * (float(factor["weight"]) / total_weight)))
    normalized.sort(key=lambda item: item[0])
    result["combination_score"] = pd.concat([signal for _, signal in normalized], axis=1).sum(axis=1, min_count=len(normalized))
    return result


def factor_diagnostics(signals, spec):
    """JSON-safe descriptive diagnostics, never a profitability acceptance gate."""
    validate_strategy(spec)
    def summary(series):
        finite = series[np.isfinite(series)].astype(float)
        deviation = float(finite.std(ddof=1)) if len(finite) >= 2 else None
        return {"finite_rows": int(len(finite)), "total_rows": int(len(series)),
                "coverage": float(len(finite) / len(series)) if len(series) else 0.,
                "std": deviation if deviation is None or math.isfinite(deviation) else None}
    return {"strategy_signature": strategy_signature(spec), "normalization_window": NORMALIZATION_WINDOW,
            "factors": {factor["name"]: {"raw": summary(signals["raw:" + factor["name"]]),
                                           "normalized": summary(signals["factor:" + factor["name"]])}
                        for factor in spec["factors"]}, "combination_score": summary(signals["combination_score"])}


def strategy_description():
    return {"version": VERSION, "features": list(FEATURES), "maximum_factors": 4, "maximum_nodes_per_factor": MAX_NODES,
            "windows": list(WINDOWS), "weights": list(WEIGHTS), "output_node": "last; all nodes must contribute",
            "nodes": {"feature": "name from features", "constant": "value between -10 and 10",
                      "add/sub/mul/div": "left and right are zero-based earlier node indexes",
                      "neg/abs": "input is an earlier node index",
                      "mean/std/lag": "input is an earlier node index; positive window from windows; std requires at least 2"},
            "normalization": "trailing 63 complete rows, sample standard deviation, clip [-3,3]; no fitted global statistics",
            "combination": "sum(weight * normalized_factor) / sum(abs(weight)); any missing factor makes score missing",
            "actions": "score <= lower: 0; score >= upper: 1; otherwise 0.5; invalid signals: 0",
            "execution": "current-close signals, next-session orders; reductions immediate, increases confirmed on scheduled review",
            "emergency": "benchmark volatility >= 0.40 or drawdown <= -0.12 forces 0",
            "limits": "retrospective exposure-factor research using existing benchmark/shadow inputs; no new stock selection or independent holdout"}


class FactorStrategyPolicy:
    """Expose one causal combination through the existing engine callback."""

    def __init__(self, observations, spec):
        validate_strategy(spec)
        _observations(observations)
        if not {"benchmark_vol20", "benchmark_drawdown63"}.issubset(observations.columns):
            raise ValueError("Factor policy requires market emergency observations")
        self.spec = deepcopy(spec)
        self.signals = compute_factors(observations, self.spec)
        self._risk = observations[["benchmark_vol20", "benchmark_drawdown63"]].copy()
        self._positions = {day: position for position, day in enumerate(observations.index)}
        self._last_day, self._streak_key, self._streak = None, None, 0

    def _reset(self):
        self._streak_key, self._streak = None, 0

    def __call__(self, state):
        day = pd.Timestamp(state["date"])
        if pd.isna(day) or day.tz is not None or day != day.normalize():
            raise ValueError("Factor policy requires a naive session date")
        if self._last_day is not None and day <= self._last_day:
            raise ValueError("Factor policy must be called once per increasing session")
        current, review = state["previous_multiplier"], state["scheduled_review"]
        if isinstance(current, (bool, np.bool_)) or not isinstance(current, Real) or current not in (0, .5, 1):
            raise ValueError("previous_multiplier must be 0, 0.5 or 1")
        if not isinstance(review, (bool, np.bool_)):
            raise ValueError("scheduled_review must be Boolean")
        for name in ("actual_gross", "effective_gross_budget"):
            value = state[name]
            if isinstance(value, (bool, np.bool_)) or not isinstance(value, Real) or not math.isfinite(value) or value < 0:
                raise ValueError(name + " must be finite and nonnegative")
        if self._last_day is not None and self._positions.get(self._last_day, -2) != self._positions.get(day, -4) - 1:
            self._reset()
        self._last_day = day
        if day not in self.signals.index:
            self._reset()
            return {"multiplier": 0., "reason": "factor_missing_observation"}
        risk = self._risk.loc[day]
        if not all(math.isfinite(float(value)) for value in risk):
            self._reset()
            return {"multiplier": 0., "reason": "factor_invalid_market_observation"}
        if risk.benchmark_vol20 >= .40 or risk.benchmark_drawdown63 <= -.12:
            self._reset()
            return {"multiplier": 0., "reason": "factor_market_emergency"}
        score = float(self.signals.loc[day, "combination_score"])
        if not math.isfinite(score):
            self._reset()
            return {"multiplier": 0., "reason": "factor_warmup_or_invalid_signal"}
        desired = 0. if score <= self.spec["lower_threshold"] else 1. if score >= self.spec["upper_threshold"] else .5
        if desired <= current:
            self._reset()
            return {"multiplier": desired, "reason": "factor_reduce_or_hold"}
        target = .5 if current == 0 else 1.
        if target == 1. and (state["actual_gross"] <= 1e-10 or state["effective_gross_budget"] <= 1e-10):
            self._reset()
            return {"multiplier": .5, "reason": "factor_wait_for_actual_half_stage"}
        key = (float(current), target)
        self._streak = self._streak + 1 if self._streak_key == key else 1
        self._streak_key = key
        if self._streak < self.spec["confirmation_sessions"]:
            return {"multiplier": float(current), "reason": "factor_confirming_increase"}
        if not review:
            return {"multiplier": float(current), "reason": "factor_confirmed_wait_for_review"}
        self._reset()
        return {"multiplier": target, "reason": "factor_confirmed_increase"}
