"""Evidence-bound daily portfolio analysis for research agents. No account or I/O.

spec = {"positions": [{"evidence_id": "E1", "weight_pct": 80}], "cash_pct": 20,
        "scenarios": [{"name": "drawdown", "shocks": [{"evidence_id": "E1", "return_pct": -8}]}]}
Yahoo MCP 0.13.1 get_history calls history(auto_adjust=True). The current snapshot
is retrospective and is not a historical vintage, even with an acquisition cutoff.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
import hashlib
from itertools import combinations
import json
import math
import re
from statistics import correlation, stdev
from zoneinfo import ZoneInfo


SCHEMA = (
    '{"positions":[{"evidence_id":"E1","weight_pct":60},{"evidence_id":"E2","weight_pct":30}],'
    '"cash_pct":10,"scenarios":[{"name":"下跌","shocks":[{"evidence_id":"E1","return_pct":-10},'
    '{"evidence_id":"E2","return_pct":-20}]}]} '
    '僅限 1–6 個不同美元美股或 ETF 的 get_history 日線證據，建議 1y。正權重和現金合計 100%。'
    'scenarios 可為 []，最多 4 個，每項須涵蓋所有證據各一次，假設回報 −100 至 +1000%。'
    '只用共同且相鄰的已收盤交易日。95% 與 99% 的歷史 VaR/ES 分別需至少 20 和 100 個日回報。'
)
_NY = ZoneInfo("America/New_York")
_DAY = timedelta(days=1)
# Frozen from Winter's exchange_calendars 4.13.4 XNYS, 3,519 sessions.
# Weekday closures and early closes (MMDD). Test pins all date/close pairs.
_CALENDAR = {
    2015: ("0101 0119 0216 0403 0525 0703 0907 1126 1225", "1127 1224"),
    2016: ("0101 0118 0215 0325 0530 0704 0905 1124 1226", "1125"),
    2017: ("0102 0116 0220 0414 0529 0704 0904 1123 1225", "0703 1124"),
    2018: ("0101 0115 0219 0330 0528 0704 0903 1122 1205 1225", "0703 1123 1224"),
    2019: ("0101 0121 0218 0419 0527 0704 0902 1128 1225", "0703 1129 1224"),
    2020: ("0101 0120 0217 0410 0525 0703 0907 1126 1225", "1127 1224"),
    2021: ("0101 0118 0215 0402 0531 0705 0906 1125 1224", "1126"),
    2022: ("0117 0221 0415 0530 0620 0704 0905 1124 1226", "1125"),
    2023: ("0102 0116 0220 0407 0529 0619 0704 0904 1123 1225", "0703 1124"),
    2024: ("0101 0115 0219 0329 0527 0619 0704 0902 1128 1225", "0703 1129 1224"),
    2025: ("0101 0109 0120 0217 0418 0526 0619 0704 0901 1127 1225", "0703 1128 1224"),
    2026: ("0101 0119 0216 0403 0525 0619 0703 0907 1126 1225", "1127 1224"),
    2027: ("0101 0118 0215 0326 0531 0618 0705 0906 1125 1224", "1126"),
    2028: ("0117 0221 0414 0529 0619 0704 0904 1123 1225", "0703 1124"),
}


def _require(condition, reason):
    if not condition:
        raise ValueError("portfolio_" + reason)


def _keys(row, *keys):
    _require(type(row) is dict and set(row) == set(keys), "unexpected_fields")


def _number(value, low, high):
    _require(type(value) in (int, float) and low <= value <= high, "invalid_numeric_value")
    return float(value)


def _id(value):
    _require(isinstance(value, str) and re.fullmatch(r"E[1-9][0-9]{0,8}", value), "invalid_evidence_id")
    return value


def _close_hour(day):
    _require(day.year in _CALENDAR, "outside_verified_XNYS_calendar")
    closed, early = _CALENDAR[day.year]
    key = day.strftime("%m%d")
    if day.weekday() > 4 or key in closed.split():
        return None
    return 13 if key in early.split() else 16


def _sessions(first, last):
    while first <= last:
        if _close_hour(first):
            yield first
        first += _DAY


def _history(eid, source, as_of):
    _require(type(source) is dict and source.get("id", eid) == eid and source.get("tool") == "get_history",
             "requires_get_history_evidence")
    args, data = source.get("arguments"), source.get("data")
    _require(type(args) is dict and type(data) is dict and data.get("interval") == "1d"
             and args.get("interval", "1d") == "1d", "requires_daily_history")
    symbol = data.get("symbol")
    _require(isinstance(symbol, str) and re.fullmatch(r"[A-Z]{1,6}(?:-[A-Z])?", symbol)
             and args.get("symbol") == symbol and data.get("currency", "USD") == "USD"
             and data.get("quoteType", "EQUITY") in ("EQUITY", "ETF")
             and data.get("auto_adjust", True) is True, "requires_matching_US_symbol_and_basis")
    provider = source.get("provider", "Yahoo Finance MCP")
    _require(provider in ("Yahoo Finance MCP", "Yahoo Finance via benethos MCP", "Yahoo Finance")
             and source.get("content_scope", "current_provider_snapshot") == "current_provider_snapshot",
             "unsupported_source")
    try:
        encoded = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        sha = hashlib.sha256(encoded.encode()).hexdigest()
        captured = datetime.fromisoformat(source["available_at"].replace("Z", "+00:00"))
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        raise ValueError("portfolio_invalid_history_receipt") from None
    _require(source.get("sha256", sha) == sha, "evidence_hash_mismatch")
    _require(captured.utcoffset() is not None and captured <= as_of, "outside_acquisition_cutoff")
    observed = captured.astimezone(_NY)
    rows = data.get("rows")
    _require(type(rows) is list and 0 < len(rows) <= 5000 and type(data.get("count", len(rows))) is int
             and data.get("count", len(rows)) == len(rows), "invalid_history_count")
    _require(type(data.get("truncated", False)) is bool, "invalid_truncated_flag")
    bounds = {}
    for key in ("start", "end"):
        label = data.get(key, args.get(key))
        if label is not None:
            _require(isinstance(label, str) and args.get(key, label) == label, "inconsistent_request_dates")
            bounds[key] = date.fromisoformat(label)
    levels, seen = {}, set()
    pending = 0
    for row in rows:
        _require(type(row) is dict and isinstance(row.get("date"), str), "invalid_history_row")
        # Exchange session labels, not UTC dates. Reject a non-US local midnight.
        stamp = datetime.fromisoformat(row["date"].replace("Z", "+00:00"))
        day = stamp.date()
        _require(stamp.time() == datetime.min.time() and (
            stamp.tzinfo is None or stamp.utcoffset() == stamp.replace(tzinfo=_NY).utcoffset()),
            "invalid_US_session_label")
        close_hour = _close_hour(day)
        _require(close_hour and day not in seen, "duplicate_or_non_session_date")
        _require(day <= observed.date(), "observation_after_capture")
        _require(bounds.get("start", date.min) <= day < bounds.get("end", date.max),
                 "outside_requested_history")
        seen.add(day)
        if day == observed.date() and (observed.hour, observed.minute) < (close_hour, 15):
            pending += 1
            continue
        if row.get("Close") is None or _number(row.get("Volume", 1), 0, 1e18) == 0:
            continue
        levels[day] = _number(row["Close"], 1e-12, 1e12)
    _require(levels, "no_completed_prices")
    meta = dict(evidence_id=eid, symbol=symbol, provider=provider, available_at=source["available_at"],
                url=source.get("url", f"https://finance.yahoo.com/quote/{symbol}/history/"),
                sha256=sha, first=min(levels).isoformat(), last=max(levels).isoformat(),
                completed=len(levels), excluded_unclosed=pending, missing_price=len(rows)-len(levels)-pending,
                truncated=data.get("truncated", False))
    _require(isinstance(meta["url"], str) and len(meta["url"]) < 512, "invalid_source_url")
    return levels, meta


def _scenarios(rows, weights):
    _require(type(rows) is list and len(rows) <= 4, "invalid_scenarios")
    result, names = [], set()
    for row in rows:
        _keys(row, "name", "shocks")
        name, shocks = row["name"], row["shocks"]
        _require(isinstance(name, str) and 1 <= len(name) <= 80 and name.strip() == name
                 and name.isprintable() and name.casefold() not in names, "invalid_scenario_name")
        names.add(name.casefold())
        _require(type(shocks) is list and len(shocks) == len(weights), "incomplete_shocks")
        changes = {}
        for shock in shocks:
            _keys(shock, "evidence_id", "return_pct")
            eid = _id(shock["evidence_id"])
            _require(eid in weights and eid not in changes, "invalid_shock_id")
            changes[eid] = _number(shock["return_pct"], -100, 1000)
        pnl = math.fsum(weights[eid]*r for eid, r in changes.items())
        result.append(dict(name=name, assumed_return_pct=changes, portfolio_return_pct=round(pnl, 8)))
    return result


def _tail(losses, confidence):
    """Empirical inverse CDF VaR and exact upper-tail mass ES, including fractional ties."""
    n = len(losses)
    full, remainder = divmod(n*(100-confidence), 100)
    if not full:
        return None
    var = losses[full]  # descending losses, ascending rank ceil(n * confidence / 100)
    es = (100*math.fsum(losses[:full]) + remainder*var) / (n*(100-confidence))
    return dict(var_pct=round(var, 8), es_pct=round(es, 8), tail_observations=full+remainder/100)


def calculate_portfolio(spec, sources, as_of):
    """Use only supplied E receipts and the fixed exchange calendar. All inputs are read-only."""
    _keys(spec, "positions", "cash_pct", "scenarios")
    _require(isinstance(as_of, datetime) and as_of.utcoffset() is not None, "timezone_required")
    _require(isinstance(sources, dict), "invalid_evidence")
    positions = spec["positions"]
    _require(type(positions) is list and 1 <= len(positions) <= 6, "requires_1_to_6_positions")
    cash = _number(spec["cash_pct"], 0, 100)
    prices, weights, provenance, symbols = {}, {}, [], set()
    for pos in positions:
        _keys(pos, "evidence_id", "weight_pct")
        eid = _id(pos["evidence_id"])
        _require(eid in sources and eid not in prices, "unknown_or_duplicate_evidence")
        weight = _number(pos["weight_pct"], 0, 100)
        _require(weight > 0, "positive_weights_required")
        levels, meta = _history(eid, sources[eid], as_of)
        _require(meta["symbol"] not in symbols, "duplicate_symbol")
        symbols.add(meta["symbol"])
        prices[eid], weights[eid] = levels, weight/100
        provenance.append(dict(**meta, weight_pct=weight))
    _require(math.isclose(math.fsum(weights.values())+cash/100, 1, rel_tol=0, abs_tol=1e-10),
             "weights_and_cash_must_total_100")
    stresses = _scenarios(spec["scenarios"], weights)
    common = set.intersection(*(set(s) for s in prices.values()))
    _require(common, "no_common_session")
    first, last = min(common), max(common)
    sessions = list(_sessions(first, last))
    # Intersect adjacent, verified exchange-session pairs. Even a gap shared by
    # all instruments invalidates both adjoining returns, not just one symbol.
    pairs = [(a,b) for a,b in zip(sessions, sessions[1:]) if a in common and b in common]
    n = len(pairs)
    warnings = []
    if any(m["truncated"] for m in provenance):
        warnings.append("provider_history_truncated")
    if any(m["missing_price"] for m in provenance) or len(sessions) > len(common):
        warnings.append("gaps_excluded_no_imputation")
    if len({m["last"] for m in provenance}) > 1:
        warnings.append("different_endpoints_common_window_only")
    lag = (as_of.astimezone(_NY).date()-last).days
    if lag > 7:
        warnings.append("window_end_older_than_seven_days")
    window = dict(start=first.isoformat(), end=last.isoformat(), end_lag_days=lag,
                  common_sessions=len(common), missing_sessions=len(sessions)-len(common),
                  returns=n, excluded_pairs=len(sessions)-1-n)
    risk, correlations = None, []
    if n < 20:
        warnings.append("insufficient_returns_minimum_20")
    else:
        series = {eid: [100*(p[b]/p[a]-1) for a,b in pairs] for eid,p in prices.items()}
        portfolio = [math.fsum(weights[e]*series[e][i] for e in weights) for i in range(n)]
        losses = sorted((-v for v in portfolio), reverse=True)
        worst = min(range(n), key=portfolio.__getitem__)
        risk = dict(volatility_daily_pct=round(stdev(portfolio), 8),
                    worst_return_pct=round(portfolio[worst], 8), worst_end=pairs[worst][1].isoformat(),
                    historical_95=_tail(losses, 95), historical_99=_tail(losses, 99))
        if n < 100:
            warnings.append("insufficient_returns_99_minimum_100")
        for left, right in combinations(prices, 2):
            x, y = series[left], series[right]
            value = None
            if max(x)-min(x) > 1e-12 and max(y)-min(y) > 1e-12:
                value = round(max(-1., min(1., correlation(x, y))), 8)
            else:
                warnings.append("undefined_constant_series_correlation")
            correlations.append(dict(ids=[left, right], pearson=value))
    result = dict(status="limited" if warnings else "ok", evidence_ids=list(prices), sources=provenance,
                  as_of=as_of.isoformat(), cash_pct=cash, window=window, risk=risk,
                  correlations=correlations, scenarios=stresses, limitations=list(dict.fromkeys(warnings)),
                  basis="Yahoo MCP auto-adjusted Close snapshot, not vintage. Assumes USD US stocks/ETFs. "
                        "XNYS close +15 min. Simple daily returns, constant weights, cash 0%, no fees/FX. "
                        "One-day loss = -return. Empirical inverse CDF VaR, exact tail-mass ES. "
                        "Small tails are unstable. Scenarios are assumptions.")
    json.dumps(result, allow_nan=False)
    return result
