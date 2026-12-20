"""Close-only evidence for explicitly requested missing marks.

This copy belongs to retrospective settlement review. Never use it to
recreate features, change membership, replace an auction or create a signal.
The intraday summaries share the SIP archive's lineage. They are cross-checks
of session topology and basis, not an independent vendor confirmation.
"""
from __future__ import annotations

from collections import Counter
from datetime import timedelta
from hashlib import sha256
import math
from numbers import Real

import numpy as np
import pandas as pd
import pyarrow as pa

from ..alpha_lab.hub_io import iso, symbol_ok
from ..alpha_lab.intraday import edges
from ..lab_data_sources import close_hour


FIELDS = ("close", "high", "low", "_quote", "volume")
LIMIT_BPS = 10.
_BASE = ("symbol", "day", "available_on")
_QUALITY = ("n", "first_ms", "last_ms", "complete", "upstream_flag", "close_gap_bps")
_COLUMNS = {
    "us_sip_day": ("raw_close", "open", "high", "low", "close", "volume"),
    "us_actions": ("dividend", "split"),
    "us_30m_checks": (*_QUALITY, "unique_bars", "expected30", "all_valid"),
    "us_intraday_checks": (*_QUALITY, "expected5"),
}


class _Reject(Exception):
    """A data gap. Integrity errors and cancellation from Snapshot must propagate."""


def _number(value):
    return isinstance(value, Real) and not isinstance(value, (bool, np.bool_)) and math.isfinite(value)


def _positive(value):
    return _number(value) and value > 0


def _flag(value, wanted):
    return isinstance(value, (bool, np.bool_)) and bool(value) == wanted


def _row(src, name, symbol, day, check):
    if src.missing(name):
        raise _Reject(name + "_absent")
    try:
        data = src.read(name, (*_BASE, *_COLUMNS[name]), day.date(), day.date(), ids=[symbol])
    except (FileNotFoundError, pa.ArrowInvalid, KeyError):
        raise _Reject(name + "_unavailable") from None
    record = src.used[name]
    check["sources"][name] = {k: record[k] for k in ("sha256", "version")}
    if not len(data):
        if name == "us_actions":
            return None
        raise _Reject(name + "_missing")
    if len(data) != 1:
        raise _Reject(name + "_duplicate")
    row = data.iloc[0]
    # These tables stamp a completed daily observation with that specific date.
    if (not isinstance(row.symbol, str) or row.symbol != symbol or pd.isna(row.day)
            or pd.Timestamp(row.day) != day or pd.isna(row.available_on)
            or pd.Timestamp(row.available_on) != day):
        raise _Reject(name + "_wrong_key_or_clock")
    return row


def _session(row, begin, end, minutes):
    width = minutes * 60_000
    expected = (end - begin) // width
    count = row["expected30" if minutes == 30 else "expected5"]
    # 30m uses bar starts. Aggregated 5m uses bar ends.
    left, right = (begin, end - width) if minutes == 30 else (begin + width, end)
    grid = ((row.n, expected), (count, expected), (row.first_ms, left), (row.last_ms, right))
    if minutes == 30:
        grid += ((row.unique_bars, expected),)
        if not _flag(row.all_valid, True):
            return "invalid_bars"
    if not _flag(row.complete, True) or not all(_number(x) and x == y for x, y in grid):
        return "incomplete_grid"
    if not _flag(row.upstream_flag, False):
        return "upstream_flag"
    if not _number(row.close_gap_bps) or abs(row.close_gap_bps) > LIMIT_BPS:
        return "close_gap"
    return "ok"


def _minute_note(src, symbol, day, begin, end, check):
    """Five-minute bars require five valid, distinct minutes in this archive."""
    note = dict(status="unknown", expected5=int((end - begin) // 300_000), missing5=None,
                complete_5m=None, independent_1m_check=False, intraday_authorized=False)
    try:
        row = _row(src, "us_intraday_checks", symbol, day, check)
    except _Reject as exc:
        note["status"] = str(exc)
        return note
    note["status"] = _session(row, begin, end, 5)
    note["complete_5m"] = note["status"] == "ok"
    if _number(row.n) and 0 <= row.n <= note["expected5"] and int(row.n) == row.n:
        note["missing5"] = note["expected5"] - int(row.n)
    return note


def _previous(day):
    try:
        if close_hour("XNYS", day.date()) is None:
            raise _Reject("not_a_session")
        prior = day - timedelta(days=1)
        while close_hour("XNYS", prior.date()) is None:
            prior -= timedelta(days=1)
    except ValueError:
        raise _Reject("calendar_unavailable") from None
    return prior


def _prices(src, symbol, day, prior, check):
    if not all(_positive(prior[k]) for k in ("close", "_quote", "volume")):
        raise _Reject("invalid_prior_session")
    factor = float(prior["close"]) / float(prior["_quote"])
    if not _positive(factor):
        raise _Reject("invalid_prior_factor")
    check["prior_ratio_valid"] = True
    reference = [symbol, check["prior_day"], *(float(prior[k]).hex() for k in ("close", "_quote"))]
    check["prior_sha256"] = sha256("|".join(reference).encode()).hexdigest()
    begin, end = (int(x[0]) for x in edges(pd.DatetimeIndex([day])))
    check["minute_audit"] = _minute_note(src, symbol, day, begin, end, check)
    action = _row(src, "us_actions", symbol, day, check)
    if action is not None and not (_number(action.dividend) and action.dividend == 0
                                   and _number(action.split) and action.split in (0., 1.)):
        raise _Reject("corporate_action_or_unknown")
    check["no_same_day_action"] = True
    qa = _row(src, "us_30m_checks", symbol, day, check)
    check["session_30m"] = _session(qa, begin, end, 30)
    if check["session_30m"] != "ok":
        raise _Reject("us_30m_checks_" + check["session_30m"])
    daily = _row(src, "us_sip_day", symbol, day, check)
    values = [daily[k] for k in _COLUMNS["us_sip_day"]]
    if not all(map(_positive, values)):
        raise _Reject("invalid_sip_values")
    raw, opening, high, low, close, volume = map(float, values)
    if low > min(opening, close) or high < max(opening, close):
        raise _Reject("invalid_sip_ohlc")
    check["sip_valid"] = True
    scale = raw / close
    if not _positive(scale) or abs(scale - 1) * 10_000 > LIMIT_BPS + 1e-10:
        raise _Reject("inconsistent_sip_basis")
    check["same_quote_basis"] = True
    # No current or later adjusted observation supplies the conversion.
    result = dict(close=raw * factor, high=high * scale * factor, low=low * scale * factor,
                  _quote=raw, volume=volume)
    if not all(map(_positive, result.values())):
        raise _Reject("invalid_conversion")
    return result


def apply_close(panel, src, requests):
    """Return a new settlement panel and one non-price audit per requested key.

    Even consecutive requests must use the untouched panel's immediately
    preceding exchange session. Never chain a reconstructed close.
    """
    if not panel.columns.is_unique or not {"symbol", "day", *FIELDS}.issubset(panel):
        raise ValueError("結算面板缺少必要欄位或欄名重複。")
    keys = [(symbol, iso(date)) for symbol, date in requests]
    if any(not symbol_ok(symbol) for symbol, _ in keys):
        raise ValueError("補查代號格式無效。")
    counts = Counter(keys)
    out, checks = panel.copy(deep=True), []
    dates = pd.to_datetime(panel.day)

    def lookup(symbol, day, name):
        indices = np.flatnonzero((dates.eq(day) & panel.symbol.eq(symbol)).fillna(False))
        if len(indices) != 1:
            raise _Reject(name + ("_duplicate" if len(indices) else "_missing"))
        return int(indices[0])

    for symbol, date in keys:
        day = pd.Timestamp(date)
        item = dict(symbol=symbol, day=date.isoformat(), applied=False, reason=None,
                    scope="close_only", changed_fields=[], snapshot=src.version, sources={},
                    prior_day=None, prior_ratio_valid=None, no_same_day_action=None,
                    session_30m=None, minute_audit=None, sip_valid=None, same_quote_basis=None,
                    limit_bps=LIMIT_BPS, independent_vendor=False, intraday_authorized=False)
        checks.append(item)
        try:
            if counts[symbol, date] != 1:
                raise _Reject("duplicate_request")
            pos = lookup(symbol, day, "panel")
            original = panel.iloc[pos]
            if _positive(original["close"]) and _positive(original["volume"]):
                raise _Reject("already_usable")
            before = _previous(day)
            item["prior_day"] = before.date().isoformat()
            prior = panel.iloc[lookup(symbol, before, "prior")]
            changes = _prices(src, symbol, day, prior, item)
        except _Reject as exc:
            item["reason"] = str(exc)
            continue
        for key, value in changes.items():
            if pd.api.types.is_integer_dtype(out[key]) and not value.is_integer():
                out[key] = out[key].astype(float)
            out.iat[pos, out.columns.get_loc(key)] = value
        item.update(applied=True, reason="verified_close_only", changed_fields=list(changes))
    return out, checks
