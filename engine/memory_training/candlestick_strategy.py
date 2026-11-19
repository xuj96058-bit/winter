"""Finite, causal daily candlestick rules for book-grounded research.

These definitions are explicit research operationalizations, not claims that an
author prescribed particular numerical thresholds. Programs are JSON data;
neither expressions nor Python supplied by a model are executed.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math

import numpy as np
import pandas as pd


VERSION = "candlestick-strategy-1"
PATTERNS = ("hammer", "bullish_engulfing", "morning_star")
LOOKBACKS = (5, 10, 20, 60)
OHLCV = ("open", "high", "low", "close", "volume")


def _object(properties):
    return {"type": "object", "properties": properties,
            "required": list(properties), "additionalProperties": False}


def _number_schema(minimum, maximum):
    return {"type": "number", "minimum": minimum, "maximum": maximum}


def strategy_schema():
    """A bounded JSON schema, also checked semantically by validate_strategy."""
    patterns = [
        _object({"name": {"type": "string", "const": "hammer"},
                 "body_max_ratio": _number_schema(.1, .5),
                 "lower_shadow_min_body": _number_schema(1.5, 5),
                 "upper_shadow_max_body": _number_schema(0, 1)}),
        _object({"name": {"type": "string", "const": "bullish_engulfing"},
                 "min_body_ratio": _number_schema(1, 3)}),
        _object({"name": {"type": "string", "const": "morning_star"},
                 "star_body_max_ratio": _number_schema(.05, .5),
                 "recovery_min_fraction": _number_schema(.3, 1)}),
    ]
    return _object({
        "pattern": {"anyOf": patterns},
        "trend": _object({"lookback": {"type": "integer", "enum": list(LOOKBACKS)},
                          "max_return": _number_schema(-.2, .05), "required": {"type": "boolean"}}),
        "confirmation": {"type": "string", "enum": ["none", "next_close_above_high"]},
        "filters": _object({"volume_ratio_min": _number_schema(0, 3),
                            "atr_pct_max": _number_schema(0, 1)}),
        "exit": _object({"max_holding_sessions": {"type": "integer", "minimum": 2, "maximum": 60},
                         "stop_loss_pct": _number_schema(.005, .3),
                         "take_profit_pct": _number_schema(.01, 1),
                         "bearish_engulfing": {"type": "boolean"}}),
        "position_fraction": {"type": "number", "enum": [.25, .5, 1]},
    })


def _numeric(value, low, high):
    return type(value) in (int, float) and math.isfinite(value) and low <= value <= high


def _fields(value, fields):
    if not isinstance(value, dict) or set(value) != set(fields):
        raise ValueError("Unknown or missing candlestick strategy fields")


def validate_strategy(spec):
    _fields(spec, ("pattern", "trend", "confirmation", "filters", "exit", "position_fraction"))
    pattern = spec["pattern"]
    if not isinstance(pattern, dict) or pattern.get("name") not in PATTERNS:
        raise ValueError("Unsupported candlestick pattern")
    bounds = {
        "hammer": {"body_max_ratio": (.1, .5), "lower_shadow_min_body": (1.5, 5), "upper_shadow_max_body": (0, 1)},
        "bullish_engulfing": {"min_body_ratio": (1, 3)},
        "morning_star": {"star_body_max_ratio": (.05, .5), "recovery_min_fraction": (.3, 1)},
    }[pattern["name"]]
    _fields(pattern, ("name", *bounds))
    for name, (low, high) in bounds.items():
        if not _numeric(pattern[name], low, high):
            raise ValueError("Pattern threshold is outside the research bounds")
    trend = spec["trend"]
    _fields(trend, ("lookback", "max_return", "required"))
    if (type(trend["lookback"]) is not int or trend["lookback"] not in LOOKBACKS
            or not _numeric(trend["max_return"], -.2, .05) or type(trend["required"]) is not bool):
        raise ValueError("Invalid prior-trend settings")
    if spec["confirmation"] not in ("none", "next_close_above_high"):
        raise ValueError("Unsupported confirmation rule")
    filters = spec["filters"]
    _fields(filters, ("volume_ratio_min", "atr_pct_max"))
    if not _numeric(filters["volume_ratio_min"], 0, 3) or not _numeric(filters["atr_pct_max"], 0, 1):
        raise ValueError("Invalid volume or volatility filter")
    exits = spec["exit"]
    _fields(exits, ("max_holding_sessions", "stop_loss_pct", "take_profit_pct", "bearish_engulfing"))
    if (type(exits["max_holding_sessions"]) is not int or not 2 <= exits["max_holding_sessions"] <= 60
            or not _numeric(exits["stop_loss_pct"], .005, .3)
            or not _numeric(exits["take_profit_pct"], .01, 1)
            or type(exits["bearish_engulfing"]) is not bool):
        raise ValueError("Invalid close-based exit settings")
    if type(spec["position_fraction"]) not in (int, float) or spec["position_fraction"] not in (.25, .5, 1):
        raise ValueError("Position fraction must be 0.25, 0.5, or 1")
    return deepcopy(spec)


def strategy_signature(spec):
    validate_strategy(spec)
    return hashlib.sha256(json.dumps({"version": VERSION, "strategy": spec}, sort_keys=True,
                                    separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def validate_bars(frame, expected_dates=None):
    """Reject malformed bars and missing sessions; never forward-fill OHLCV."""
    if not isinstance(frame, pd.DataFrame) or not isinstance(frame.index, pd.DatetimeIndex):
        raise ValueError("Candlestick bars require a DatetimeIndex")
    if (frame.empty or frame.index.has_duplicates or not frame.index.is_monotonic_increasing
            or frame.index.hasnans or frame.index.tz is not None
            or not frame.index.equals(frame.index.normalize())):
        raise ValueError("Candlestick dates must be unique sorted timezone-naive daily sessions")
    if not set(OHLCV).issubset(frame.columns):
        raise ValueError("Missing OHLCV fields")
    values = frame[list(OHLCV)]
    try:
        numbers = values.to_numpy(dtype=float)
    except (TypeError, ValueError):
        raise ValueError("OHLCV values must be numeric") from None
    if not np.isfinite(numbers).all() or (numbers[:, :4] <= 0).any() or (numbers[:, 4] <= 0).any():
        raise ValueError("OHLCV values must be finite and strictly positive")
    numeric = pd.DataFrame(numbers, index=frame.index, columns=OHLCV)
    if (numeric.high.lt(numeric[["open", "close", "low"]].max(axis=1)).any()
            or numeric.low.gt(numeric[["open", "close", "high"]].min(axis=1)).any()):
        raise ValueError("Inconsistent OHLC prices")
    if (frame.index.to_series().diff().dt.days.dropna() > 7).any():
        raise ValueError("Daily history has an unexplained gap longer than seven days")
    if expected_dates is not None and not frame.index.equals(pd.DatetimeIndex(expected_dates)):
        raise ValueError("Missing or unexpected trading sessions")
    return numeric


def compute_signals(frame, spec):
    """Features at t use only rows <= t; a confirmed signal uses the next close."""
    validate_strategy(spec)
    bars = validate_bars(frame)
    o, h, low, close, volume = (bars[column] for column in OHLCV)
    body = (close - o).abs()
    spread = h - low
    body_ratio = body.div(spread.where(spread > 0))
    upper = h - pd.concat([o, close], axis=1).max(axis=1)
    lower = pd.concat([o, close], axis=1).min(axis=1) - low
    bullish, bearish = close.gt(o), close.lt(o)
    pattern = spec["pattern"]
    name = pattern["name"]
    if name == "hammer":
        shape = (body.gt(0) & body_ratio.le(pattern["body_max_ratio"])
                 & lower.ge(body * pattern["lower_shadow_min_body"])
                 & upper.le(body * pattern["upper_shadow_max_body"]))
        span = 1
    elif name == "bullish_engulfing":
        shape = (bullish & bearish.shift(1, fill_value=False) & o.le(close.shift(1)) & close.ge(o.shift(1))
                 & body.ge(body.shift(1) * pattern["min_body_ratio"]))
        span = 2
    else:
        # Gap-free morning-star operationalization: explicitly not a claim that
        # every definition in the source book omits gaps.
        shape = (bearish.shift(2, fill_value=False) & body_ratio.shift(2).ge(.5)
                 & body_ratio.shift(1).le(pattern["star_body_max_ratio"]) & bullish
                 & pd.concat([o.shift(1), close.shift(1)], axis=1).max(axis=1).le(close.shift(2) + body.shift(2) * .5)
                 & close.ge(close.shift(2) + body.shift(2) * pattern["recovery_min_fraction"]))
        span = 3
    trend = spec["trend"]
    # Entire trend window ends before the first bar of a multi-bar pattern.
    trend_return = close.shift(span).div(close.shift(span + trend["lookback"])) - 1
    trend_ok = trend_return.le(trend["max_return"]) if trend["required"] else pd.Series(True, index=bars.index)
    volume_ratio = volume.div(volume.shift(1).rolling(20, min_periods=20).mean())
    previous = close.shift(1)
    true_range = pd.concat([spread, (h - previous).abs(), (low - previous).abs()], axis=1).max(axis=1)
    atr_pct = true_range.rolling(14, min_periods=14).mean().div(close)
    limits = spec["filters"]
    volume_ok = volume_ratio.ge(limits["volume_ratio_min"]) if limits["volume_ratio_min"] else pd.Series(True, index=bars.index)
    volatility_ok = atr_pct.le(limits["atr_pct_max"]) if limits["atr_pct_max"] else pd.Series(True, index=bars.index)
    # Common 64-bar warmup ensures even disabled filters cannot turn missing
    # history into a signal, and allows fair same-date strategy comparisons.
    warmed = pd.Series(np.arange(len(bars)) >= 64, index=bars.index)
    eligible = (shape & trend_ok & volume_ok & volatility_ok & warmed).fillna(False)
    pattern_high = h.rolling(span, min_periods=span).max()
    entry = eligible
    if spec["confirmation"] == "next_close_above_high":
        entry = eligible.shift(1, fill_value=False) & close.gt(pattern_high.shift(1))
    bearish_engulfing = (bearish & bullish.shift(1, fill_value=False) & o.ge(close.shift(1)) & close.le(o.shift(1)))
    return pd.DataFrame({"pattern": shape.fillna(False), "trend_return": trend_return,
                         "trend_ok": trend_ok.fillna(False), "volume_ratio": volume_ratio,
                         "volume_ok": volume_ok.fillna(False), "atr_pct": atr_pct,
                         "volatility_ok": volatility_ok.fillna(False), "eligible_pattern": eligible,
                         "entry_signal": entry.fillna(False), "bearish_engulfing": bearish_engulfing.fillna(False)},
                        index=bars.index).rename_axis("date")


def describe_strategy(spec):
    validate_strategy(spec)
    pattern = spec["pattern"]
    names = {"hammer": "錘子線", "bullish_engulfing": "看漲吞沒", "morning_star": "啟明星（不要求跳空）"}
    definitions = {
        "hammer": "非零實體；實體／全幅不超過門檻；下影／實體至少達門檻；上影／實體不超過門檻。",
        "bullish_engulfing": "前陰後陽；當日實體完整包住前日實體；當日／前日實體比達門檻。",
        "morning_star": "三根 K 線：首根陰線實體至少佔全幅 50%；第二根小實體位於首根實體下半部或更低；第三根陽線收復首根實體指定比例；此研究定義不要求跳空。",
    }
    return [
        {"id": "pattern", "name": names[pattern["name"]], "role": "形態因子", "definition": definitions[pattern["name"]], "parameters": deepcopy(pattern)},
        {"id": "trend", "name": "形態前趨勢", "role": "前置情境", "definition": "用形態開始前的收盤價計算過去 N 日報酬；不得使用形態之後的價格。", "parameters": deepcopy(spec["trend"])},
        {"id": "confirmation", "name": "收盤確認", "role": "進場確認", "definition": "none：形態完成後發訊號；next_close_above_high：下一交易日收盤突破整個形態最高價才發訊號。兩者均在訊號後一交易日開盤成交。", "parameters": {"rule": spec["confirmation"]}},
        {"id": "volume", "name": "相對成交量", "role": "過濾因子", "definition": "形態末日成交量／此前 20 日均量，0 表示停用。", "parameters": {"minimum": spec["filters"]["volume_ratio_min"]}},
        {"id": "volatility", "name": "ATR 波動率", "role": "過濾因子", "definition": "形態末日可見的 14 日簡單平均真實波幅／收盤價，0 表示停用。", "parameters": {"maximum": spec["filters"]["atr_pct_max"]}},
        {"id": "exit", "name": "持有與退出", "role": "出場與風控", "definition": "按收盤價判斷停損、停利、反向吞沒或持有到期，下一交易日開盤退出；不假設日內停損成交，也不保證最大虧損。", "parameters": deepcopy(spec["exit"])},
        {"id": "position", "name": "資金配置", "role": "倉位", "definition": "單一 QQQ 多頭部位，按進場時資產比例買入，費用包含在可用資金內；持有期不再平衡、不加碼。", "parameters": {"fraction": spec["position_fraction"]}},
    ]
