"""Acquire daily market levels and compare only dates observed for each cited series."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta, timezone
from http.client import HTTPException
from itertools import combinations
import math
from urllib.parse import quote
from xml.etree.ElementTree import ParseError

from . import weekly_market_data as market
from .yahoo_mcp import validate_request


_INSTRUMENTS = {instrument.symbol: instrument for instrument in market.INSTRUMENTS}
_ALIASES = {"SPX": "^GSPC", "S&P500": "^GSPC", "S&P 500": "^GSPC", "SP500": "^GSPC",
            "NDX": "^NDX", "VIX": "^VIX", "WTI": "CL=F", "DXY": "DX-Y.NYB",
            "USDJPY": "JPY=X", "EURUSD": "EURUSD=X", "HYOAS": "BAMLH0A0HYM2",
            "US2Y": "DGS2", "US10Y": "DGS10"}
_YAHOO_YIELDS = {"^IRX", "^FVX", "^TNX", "^TYX"}
_VOLATILITY = {"^VIX", "^VIX9D", "^VIX3M", "^VIX6M", "^VVIX"}
_WEEK = 7  # A freshness warning for daily series, never a bar to using older observations.


def _now():
    return datetime.now(timezone.utc)


def _timestamp(value):
    if len(str(value)) == 10:
        return datetime.combine(date.fromisoformat(value), time.max, timezone.utc)
    stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("market_history_timestamp_requires_timezone")
    return stamp.astimezone(timezone.utc)


def _symbol(value):
    if not isinstance(value, str):
        raise ValueError("market_history_symbol_required")
    symbol = value.strip().upper()
    return validate_request("get_history", {"symbol": _ALIASES.get(symbol, symbol)})["symbol"]


def normalize_market_symbols(symbols):
    if not isinstance(symbols, (list, tuple)) or not 2 <= len(symbols) <= 6:
        raise ValueError("market_history_requires_2_to_6_symbols")
    canonical = [_symbol(value) for value in symbols]
    if len(set(canonical)) != len(canonical):
        raise ValueError("market_history_requires_distinct_symbols")
    return canonical


def _rows(raw, start, end):
    levels = {}
    for day, value in raw:
        if type(value) not in (int, float) or not math.isfinite(value):
            continue
        # Daily bars use the exchange's session label. Converting midnight to UTC
        # would move Tokyo sessions into the preceding calendar day.
        day = datetime.fromisoformat(str(day).replace("Z", "+00:00")).date()
        if start <= day <= end:
            if day in levels and levels[day] != value:
                raise ValueError("conflicting_daily_levels")
            levels[day] = value
    return [{"date": day.isoformat(), "level": levels[day]} for day in sorted(levels)]


def _history(symbol, start, end, cutoff, yahoo):
    instrument = _INSTRUMENTS.get(symbol)
    if instrument and instrument.is_percent_level:
        levels = market._fetch(instrument, end, 8)
        captured = _now()
        provider = "US Treasury" if instrument.metric == "yield" else "ICE Data Indices via FRED"
        url, title = instrument.url, instrument.label
        measure, unit = instrument.metric, "%"
        rows = _rows(levels.items(), start, end)
    else:
        request = {"symbol": symbol, "interval": "1d", "start": start.isoformat(),
                   "end": (end + timedelta(days=1)).isoformat()}
        response = yahoo.call("get_history", request)
        if response.get("status") != "ok":
            return None, "history_unavailable"
        data = response["data"]
        if data.get("symbol") != symbol or data.get("interval") != "1d":
            return None, "unexpected_series"
        captured = _timestamp(response["captured_at"])
        provider = response.get("provider") or "Yahoo Finance"
        url = response.get("source_url") or f"https://finance.yahoo.com/quote/{quote(symbol, safe='')}/history/"
        title = instrument.label if instrument else symbol
        measure, unit = "adjusted_close", instrument.unit if instrument else "quote units"
        if symbol in _YAHOO_YIELDS:
            measure, unit = "yield", "%"
        elif symbol in _VOLATILITY:
            measure, unit = "volatility_index", "index points"
        elif symbol.startswith("^") or symbol == "DX-Y.NYB":
            measure, unit = "index", "index points"
        rows = _rows(((row["date"], row.get("Close")) for row in data["rows"]), start, end)
    if captured > _now() or (cutoff is not None and captured > cutoff):
        return None, "outside_acquisition_cutoff"
    if not rows:
        return None, "no_observations_in_window"
    # Rows cannot have been observed after a provider's acquisition date.
    if rows[-1]["date"] > captured.date().isoformat():
        return None, "observation_after_acquisition"
    return {"title": f"{provider} · {title} · daily {measure}", "url": url, "provider": provider,
            "available_at": captured.isoformat(), "content_scope": "current_provider_snapshot",
            "data": {"symbol": symbol, "measure": measure, "unit": unit, "rows": rows,
                     "requested_from": start.isoformat(), "requested_through": end.isoformat()}}, None


def market_history_inputs(symbols, lookback_days=30, *, yahoo, as_of=None, cached_documents=()):
    """Fetch current evidence through yesterday UTC. Historical research needs archived acquisitions."""
    symbols = normalize_market_symbols(symbols)
    if type(lookback_days) is not int or not 3 <= lookback_days <= 70:
        raise ValueError("market_history_lookback_must_be_3_to_70_days")
    now = _now()
    cutoff = _timestamp(as_of) if as_of is not None else None
    if cutoff is not None and cutoff < now:
        return {"documents": [], "diagnostics": [{"symbol": s, "reason": "historical_cutoff_requires_archived_evidence"}
                                                  for s in symbols]}
    end = now.date() - timedelta(days=1)
    start = end - timedelta(days=lookback_days - 1)
    cached = {}
    for doc in cached_documents:
        data = doc["data"]
        if (data["symbol"] in symbols and data.get("requested_from") == start.isoformat()
                and data.get("requested_through") == end.isoformat() and _timestamp(doc["available_at"]) <= now):
            cached[data["symbol"]] = doc

    def collect(symbol):
        if symbol in cached:
            return cached[symbol], None
        try:
            return _history(symbol, start, end, cutoff, yahoo)
        except (OSError, HTTPException, ParseError, KeyError, TypeError, ValueError, OverflowError):
            return None, "history_unavailable_or_invalid"

    documents, diagnostics = [], []
    with ThreadPoolExecutor(max_workers=min(len(symbols), 4)) as pool:
        for symbol, (document, problem) in zip(symbols, pool.map(collect, symbols)):
            if document:
                documents.append(document)
                last = date.fromisoformat(document["data"]["rows"][-1]["date"])
                if (end - last).days > _WEEK:
                    diagnostics.append({"symbol": symbol, "reason": "latest_observation_older_than_week",
                                        "last_observation": last.isoformat(), "requested_through": end.isoformat(),
                                        "lag_days": (end - last).days})
            if problem:
                diagnostics.append({"symbol": symbol, "reason": problem})
    return {"documents": documents, "diagnostics": diagnostics}


def compare_market_levels(sources):
    """Compare endpoints on the same session dates, conserving usable subsets when calendars differ."""
    if not 0 <= len(sources) <= 6:
        raise ValueError("market_history_max_6_sources")
    diagnostics, series, symbols = [], [], set()
    for source in sources:
        data = source["data"]
        levels = {row["date"]: row["level"] for row in data["rows"]}
        if data["symbol"] in symbols:
            raise ValueError("market_history_requires_distinct_symbols")
        symbols.add(data["symbol"])
        if len(levels) < 2:
            diagnostics.append({"evidence_id": source["id"], "symbol": data["symbol"], "reason": "fewer_than_two_observations"})
        else:
            series.append((source, levels))
    through = max((source["data"].get("requested_through", "") for source in sources), default="")
    target_day = date.fromisoformat(through) if through else None
    result = {"start_date": None, "end_date": None, "requested_through": through or None,
              "end_lag_days": None, "common_observations": 0, "changes": [], "diagnostics": diagnostics}
    # A stale third series must not displace a recent comparison of two markets.
    # If all groupings are old, preserve their dated evidence with a warning.
    selected, common, best = (), [], ()
    for count in range(len(series), 1, -1):
        for subset in combinations(series, count):
            days = sorted(set.intersection(*(set(levels) for _, levels in subset)))
            if len(days) < 2:
                continue
            recent = target_day is None or (target_day - date.fromisoformat(days[-1])).days <= _WEEK
            score = (recent, count, days[-1], len(days))
            if score > best:
                selected, common, best = subset, days, score
    matched = {source["id"] for source, _ in selected}
    for source, levels in series:
        if source["id"] not in matched:
            shared = set(common).intersection(levels)
            reason = "only_shared_stale_window" if len(shared) >= 2 else "no_shared_comparison_window"
            diagnostics.append({"evidence_id": source["id"], "symbol": source["data"]["symbol"],
                                "reason": reason, "last_observation": max(levels)})
    if not common:
        return result
    result.update(start_date=common[0], end_date=common[-1], common_observations=len(common))
    if target_day is not None:
        result["end_lag_days"] = (target_day - date.fromisoformat(common[-1])).days
        if result["end_lag_days"] > _WEEK:
            diagnostics.append({"reason": "common_endpoint_older_than_week", "end_date": common[-1],
                                "requested_through": through, "lag_days": result["end_lag_days"]})
    for source, levels in selected:
        data = source["data"]
        first, last = levels[common[0]], levels[common[-1]]
        if data["measure"] in {"yield", "spread"}:
            change, unit = (last - first) * 100, "bp"
        elif data["measure"] == "volatility_index":
            change, unit = last - first, "index points"
        elif first > 0 and last >= 0:
            change, unit = (last / first - 1) * 100, "%"
        else:
            # Futures may have negative settlements. Report an absolute move.
            change, unit = last - first, data["unit"]
        result["changes"].append({"evidence_id": source["id"], "symbol": data["symbol"], "measure": data["measure"],
                                  "unit": data["unit"], "start_level": first, "end_level": last, "change": round(change, 8),
                                  "change_unit": unit, "last_observation": max(levels)})
    return result
