"""Offline adjusted-close observations on a shared US-equity session calendar.

No downloads, orders, price interpolation, or separate nearest-date joins occur.
Windows are calendar days from the first common close strictly after publication.
The supplied adjusted prices may contain later corporate-action adjustments; these
observations are not point-in-time executable prices or proof of causal success.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
from zoneinfo import ZoneInfo


PRICE_ENGINE_VERSION = 1
_NEW_YORK = ZoneInfo("America/New_York")


def _timestamp(value, label):
    if not isinstance(value, str):
        raise ValueError(f"{label} requires an ISO timestamp with timezone")
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(f"invalid {label}") from None
    if result.tzinfo is None:
        raise ValueError(f"{label} requires timezone")
    return result.astimezone(timezone.utc)


def _date(value, label):
    if not isinstance(value, str):
        raise ValueError(f"{label} requires YYYY-MM-DD")
    try:
        result = date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"invalid {label}") from None
    if result.isoformat() != value:
        raise ValueError(f"{label} requires YYYY-MM-DD")
    return result


def _price(value):
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise ValueError("close must be a finite positive number")
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        raise ValueError("invalid close") from None
    if not result.is_finite() or result <= 0 or result > Decimal("1e15"):
        raise ValueError("close must be finite, positive and within supported magnitude")
    return result


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def _normalise(series, label):
    if not isinstance(series, (list, tuple)):
        raise ValueError(f"{label} must be a list of daily rows")
    rows = {}
    for row in series:
        if not isinstance(row, dict):
            raise ValueError(f"{label} rows must be objects")
        day = _date(row.get("date"), f"{label} date")
        if day.weekday() >= 5:
            raise ValueError("US-equity session dates cannot be weekends")
        close = _price(row.get("close"))
        available = _timestamp(row.get("available_at"), f"{label} available_at")
        # Enforce a closing-time floor even if an import labels daily data as
        # available at midnight. Half-day sessions are conservatively delayed.
        market_close = datetime.combine(day, time(16), _NEW_YORK).astimezone(timezone.utc)
        effective = max(available, market_close)
        normal = {"date": day.isoformat(), "close": str(close), "available_at": available.isoformat(),
                  "effective_available_at": effective.isoformat()}
        if day in rows and rows[day] != normal:
            raise ValueError(f"{label} has conflicting observations for {day.isoformat()}")
        rows[day] = normal
    ordered = [rows[d] for d in sorted(rows)]
    return rows, _hash(ordered)


def _return(first, last):
    return float((Decimal(last["close"]) / Decimal(first["close"]) - 1) * 100)


def _drawdown(rows):
    peak = Decimal(rows[0]["close"])
    deepest = Decimal(0)
    for row in rows:
        close = Decimal(row["close"])
        peak = max(peak, close)
        deepest = min(deepest, close / peak - 1)
    return float(deepest * 100)


def evaluate_price_windows(stock, benchmark, sector_benchmark, *, publication_date,
                           as_of, windows=(7, 21, 90, 180)):
    """Return matured, same-date price windows; missing/unavailable data stays pending.

    Input: each series is a list of {date, close, available_at}, with adjusted
    positive daily closes. `publication_date` is the release's US-market date.
    `available_at` is when that observation became publicly knowable, not merely
    the later download time; callers should retain capture metadata separately.

    Anchor = first date in all three supplied series strictly after publication.
    Target = anchor date + N calendar days. Endpoint = first common date >= target.
    Anchor and endpoint selection use the full provided calendar, before as-of
    filtering, so an unavailable observation is never silently skipped forward.
    """
    publication = _date(publication_date, "publication_date")
    cutoff = _timestamp(as_of, "as_of")
    if not isinstance(windows, (tuple, list)) or not windows:
        raise ValueError("windows requires positive calendar-day integers")
    if any(isinstance(w, bool) or not isinstance(w, int) or not 1 <= w <= 3650 for w in windows):
        raise ValueError("windows must be calendar-day integers between 1 and 3650")
    if len(set(windows)) != len(windows):
        raise ValueError("duplicate window lengths")
    names = ("stock", "benchmark", "sector_benchmark")
    normalised = [_normalise(series, name) for series, name in zip((stock, benchmark, sector_benchmark), names)]
    maps = [value[0] for value in normalised]
    raw_hashes = dict(zip(names, (value[1] for value in normalised)))
    common = sorted(set(maps[0]) & set(maps[1]) & set(maps[2]))
    anchor_day = next((day for day in common if day > publication), None)
    result = {
        "engine_version": PRICE_ENGINE_VERSION, "publication_date": publication_date, "as_of": as_of,
        "day_convention": "calendar days from anchor close; anchor is first common session strictly after publication_date; endpoint is first common session on/after anchor_date + window_days",
        "price_basis": "supplied_adjusted_close", "status": "pending", "anchor_date": None,
        "anchor": None, "windows": [], "raw_data_hashes": raw_hashes,
        "raw_data_hash": _hash(raw_hashes),
        "limitations": [
            "窗口是日曆日，不是交易日；只使用三條已提供行情的共同日期，不往前配對或插值。",
            "行情完整性依賴輸入；本函數不核驗交易所假日、停牌或資料商缺漏。",
            "美股收盤以紐約時間16:00保守隔離；提早收盤日仍延至16:00才視為可用。",
            "調整收盤價可能包含後來公司行動的回溯調整，不代表當時可成交價格、實際損益或獨立的預測樣本。",
            "相對收益是百分點差；市場結果不能單獨證明業務假說或因果成立。",
        ],
    }

    def pending(window, reason, target=None, end=None):
        return {"window_days": window, "target_date": target.isoformat() if target else None,
                "end_date": end.isoformat() if end else None, "status": "pending", "reason": reason,
                "stock_return_pct": None, "benchmark_return_pct": None, "sector_return_pct": None,
                "excess_benchmark_pp": None, "excess_sector_pp": None, "max_drawdown_pct": None}

    if anchor_day is None:
        result["windows"] = [pending(w, "沒有發布日後三條行情共同的起算收盤日。") for w in windows]
        return result
    result["anchor_date"] = anchor_day.isoformat()
    anchor_rows = [rows[anchor_day] for rows in maps]
    if any(_timestamp(row["effective_available_at"], "effective_available_at") > cutoff for row in anchor_rows):
        result["windows"] = [pending(w, "起算日收盤資料在觀察截止時間尚不可用。", anchor_day + timedelta(days=w)) for w in windows]
        return result
    result["anchor"] = {"date": anchor_day.isoformat(),
                        "stock_close": float(Decimal(anchor_rows[0]["close"])),
                        "benchmark_close": float(Decimal(anchor_rows[1]["close"])),
                        "sector_close": float(Decimal(anchor_rows[2]["close"])),
                        "available_at": max(row["effective_available_at"] for row in anchor_rows)}
    for window in windows:
        target = anchor_day + timedelta(days=window)
        end = next((day for day in common if day >= target), None)
        if end is None:
            result["windows"].append(pending(window, "尚無目標日或之後三條行情共同的端點。", target))
            continue
        interval = [[rows[day] for day in sorted(rows) if anchor_day <= day <= end] for rows in maps]
        if any(_timestamp(row["effective_available_at"], "effective_available_at") > cutoff for series in interval for row in series):
            result["windows"].append(pending(window, "端點或窗口內收盤證據在觀察截止時間尚不可用。", target, end))
            continue
        end_rows = [rows[end] for rows in maps]
        returns = [_return(start, finish) for start, finish in zip(anchor_rows, end_rows)]
        stock_start = Decimal(anchor_rows[0]["close"])
        stock_moves = [(Decimal(row["close"]) / stock_start - 1) * 100 for row in interval[0]]
        result["windows"].append({
            "window_days": window, "target_date": target.isoformat(), "end_date": end.isoformat(),
            "status": "final", "stock_return_pct": returns[0], "benchmark_return_pct": returns[1],
            "sector_return_pct": returns[2], "excess_benchmark_pp": returns[0] - returns[1],
            "excess_sector_pp": returns[0] - returns[2], "max_drawdown_pct": _drawdown(interval[0]),
            "benchmark_max_drawdown_pct": _drawdown(interval[1]), "sector_max_drawdown_pct": _drawdown(interval[2]),
            "max_close_return_pct": float(max(stock_moves)), "min_close_return_pct": float(min(stock_moves)),
            "observed_calendar_days": (end - anchor_day).days,
            "session_counts": dict(zip(names, map(len, interval))),
            "common_session_count": sum(anchor_day <= day <= end for day in common),
            "end_closes": {"stock": float(Decimal(end_rows[0]["close"])),
                           "benchmark": float(Decimal(end_rows[1]["close"])),
                           "sector_benchmark": float(Decimal(end_rows[2]["close"]))},
            "used_data_hash": _hash(dict(zip(names, interval))),
        })
    count = sum(window["status"] == "final" for window in result["windows"])
    result["status"] = "final" if count == len(windows) else "partial" if count else "pending"
    return result
