"""Completed regular-session USD stock bars and corporate actions for local paper fills."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta, timezone
from math import isfinite
import re

import requests

from .ndxbots_market import _ALT, _HEADERS, _QUOTE
from . import vibe_paper_quotes as calendar


def _symbols(symbols):
    result = sorted(set(symbols))
    if any(not isinstance(s, str) or not re.fullmatch(r"US\.[A-Z]+(?:[.-][A-Z]+)*", s) for s in result):
        raise ValueError("Expected US stock symbols for the NDXBots account")
    return result


def _chart(ticker, start, stop, interval, *, allow_etfs=False):
    params = dict(period1=int(start.timestamp()), period2=int(stop.timestamp()),
                  interval=interval, includePrePost="false", events="div,splits,capitalGains")
    reason = None
    for host in (_QUOTE, _ALT):
        try:
            response = requests.get(host + ticker, params=params, headers=_HEADERS, timeout=(4, 12))
            response.raise_for_status()
            chart = response.json()["chart"]
            if chart.get("error") or len(chart["result"]) != 1:
                raise ValueError("Missing market series")
            series = chart["result"][0]
            meta = series["meta"]
            permitted = ("EQUITY", "ETF") if allow_etfs else ("EQUITY",)
            if (meta["instrumentType"] not in permitted or
                    (meta["symbol"], meta["currency"], meta["exchangeTimezoneName"], meta["dataGranularity"])
                    != (ticker, "USD", "America/New_York", interval)):
                raise ValueError("Market identity or bar interval mismatch")
            return series
        except (requests.RequestException, ValueError, KeyError, TypeError, IndexError) as exc:
            reason = exc
    raise ValueError(f"{ticker} {interval} quotes unavailable: {reason}") from reason


def _local(stamp):
    if type(stamp) is not int:
        raise ValueError("Invalid quote timestamp")
    return datetime.fromtimestamp(stamp, timezone.utc).astimezone(calendar.NY)


def _number(value):
    if type(value) not in (int, float) or not isfinite(value):
        raise ValueError("Invalid numeric market data")
    return value


def _daily_reference(ticker, first, last, *, chart=None):
    start = datetime.combine(first, time(), calendar.NY)
    stop = datetime.combine(last + timedelta(days=1), time(), calendar.NY)
    series = (chart or _chart)(ticker, start, stop, "1d")
    quote = series["indicators"]["quote"][0]
    closes, actions = {}, {}
    for stamp, close in zip(series["timestamp"], quote["close"], strict=True):
        day = _local(stamp).date()
        if first <= day <= last:
            if day in closes or _number(close) <= 0:
                raise ValueError(f"{ticker} invalid daily close for {day}")
            closes[day] = close
    d = first
    while d <= last:
        if calendar.session(d) != (d in closes):
            raise ValueError(f"{ticker} daily series has a missing or unexpected session on {d}")
        d += timedelta(days=1)
    for kind, events in series.get("events", {}).items():
        for event in events.values():
            day = _local(event["date"]).date()
            if not first <= day <= last:
                continue
            if day not in closes:
                raise ValueError(f"{ticker} corporate action without a trading session on {day}")
            entry = actions.setdefault(day.isoformat(), {"dividend": 0., "split_ratio": 1.})
            if kind == "dividends" and _number(event["amount"]) >= 0:
                entry["dividend"] += event["amount"]
            elif kind == "splits" and min(_number(event["numerator"]), _number(event["denominator"])) > 0:
                entry["split_ratio"] *= event["numerator"] / event["denominator"]
            else:
                raise ValueError(f"{ticker} unsupported corporate action on {day}: {kind}")
    return closes, actions


def _fetch_all(symbols, callback):
    names = _symbols(symbols)
    if not names:
        return {}
    with ThreadPoolExecutor(max_workers=min(6, len(names))) as pool:
        return dict(zip(names, pool.map(lambda s: callback(s[3:].replace(".", "-")), names), strict=True))


def fetch_actions(symbols, first_day, last_day):
    """Per-share cash dividends and verified split ratios by ex-date, endpoints inclusive."""
    first, last = date.fromisoformat(first_day), date.fromisoformat(last_day)
    if first > last:
        raise ValueError("Invalid corporate-action period")
    return _fetch_all(symbols, lambda ticker: _daily_reference(ticker, first, last)[1])


def _minute_rows(series, opening, closing, cutoff):
    columns = ("open", "high", "low", "close", "volume")
    fields = series["indicators"]["quote"][0]
    rows = []
    for stamp, *values in zip(series.get("timestamp", []), *(fields[k] for k in columns), strict=True):
        at = _local(stamp)
        # Yahoo can append a live quote or a closing-auction print to the timed bars.
        if at.second or not opening <= at < closing or at + timedelta(minutes=1) > cutoff:
            continue
        if all(v is None for v in values[:4]):
            continue
        o, h, lo, c, volume = map(_number, values)
        if (min(o, h, lo, c) <= 0 or lo > min(o, c) or h < max(o, c)
                or volume < 0 or int(volume) != volume):
            raise ValueError(f"Invalid minute prices or volume at {at}")
        if rows and rows[-1]["at"] >= at.isoformat():
            raise ValueError(f"Duplicate or out-of-order minute at {at}")
        rows.append(dict(at=at.isoformat(), open=o, high=h, low=lo, close=c, volume=volume))
    return rows


def fetch_bars(symbols, execution_date, *, now):
    """Return completed raw one-minute bars. A zero-volume open can anchor a signal, never a fill."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("An absolute quote cutoff is required")
    opening = calendar.opens(execution_date)
    closing = opening.replace(hour=13 if execution_date in calendar.EARLY else 16, minute=0)
    boundary = min(closing, now.astimezone(calendar.NY))
    if boundary < opening + timedelta(minutes=1):
        return {symbol: [] for symbol in _symbols(symbols)}
    previous = calendar._next(opening.date(), -1)

    def read(ticker):
        series = _chart(ticker, opening, closing, "1m")
        rows = _minute_rows(series, opening, closing, boundary)
        if not rows:
            raise ValueError(f"{ticker} has no completed regular-session minutes for {execution_date}")
        # The live daily close is never used as a fill or reference. The prior day's
        # unadjusted close is returned on the provider's current split basis.
        closes, actions = _daily_reference(ticker, previous, opening.date())
        event = actions.get(execution_date, {"dividend": 0., "split_ratio": 1.})
        for row in rows:
            row.update(prev_close=closes[previous], **event)
        return rows

    return _fetch_all(symbols, read)
