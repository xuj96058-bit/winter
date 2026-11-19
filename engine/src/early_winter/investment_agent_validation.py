"""Check evidence prerequisites for an actionable investment entry.

These checks establish data presence and instrument identity, not investment
merit. Field names follow the installed Yahoo MCP 0.13.1 adapter. A vendor quote
has acquisition time, not an exchange timestamp; it may be delayed.
"""
from __future__ import annotations

from datetime import datetime, timezone, timedelta
import math


MAX_QUOTE_AGE = timedelta(days=7)
_ESTIMATES = ("earnings_estimate", "revenue_estimate", "eps_trend", "eps_revisions", "growth_estimates")


def _number(value, *, positive=False):
    return type(value) in (int, float) and math.isfinite(value) and (not positive or value > 0)


def _contains_number(value):
    if _number(value):
        return True
    if isinstance(value, dict):
        return any(_contains_number(v) for v in value.values())
    if isinstance(value, list):
        return any(_contains_number(v) for v in value)
    return False


def _symbol(value):
    return value.strip().upper() if isinstance(value, str) else ""


def _timestamp(value):
    try:
        result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return result.astimezone(timezone.utc) if result.tzinfo is not None else None
    except (ValueError, TypeError, OverflowError):
        return None


def _quote(source, symbol, at):
    args, data = source.get("arguments", {}), source.get("data")
    captured = _timestamp(source.get("available_at"))
    if captured is None or not timedelta(0) <= at - captured <= MAX_QUOTE_AGE:
        return False
    if source.get("tool") == "get_quote":
        rows = [data] if _symbol(args.get("symbol")) == symbol else []
    elif source.get("tool") == "get_quotes" and symbol in [_symbol(s) for s in args.get("symbols", [])]:
        rows = data.get("quotes", []) if isinstance(data, dict) else []
    else:
        # A historical Close is not a current quote, including in an old range
        # downloaded today. The agent can request get_quote to complete entry.
        return False
    for row in rows:
        if (isinstance(row, dict) and _symbol(row.get("symbol")) == symbol
                and _number(row.get("lastPrice"), positive=True)
                and isinstance(row.get("currency"), str) and row["currency"].strip()
                and str(row.get("quoteType", "")).upper() != "INDEX"):
            return True
    return False


def _economic_basis(source, symbol):
    args, data = source.get("arguments", {}), source.get("data")
    if not isinstance(data, dict) or _symbol(args.get("symbol")) != symbol or _symbol(data.get("symbol")) != symbol:
        return False
    kind = source.get("tool")
    if kind == "get_company_info":
        return bool(str(data.get("longBusinessSummary") or "").strip()) or any(
            _number(data.get(field)) for field in ("marketCap", "trailingPE", "forwardPE", "priceToBook", "dividendYield"))
    if kind == "get_financials":
        return isinstance(data.get("rows"), list) and _contains_number(data["rows"])
    if kind == "get_estimates":
        return any(_contains_number(data.get(field)) for field in _ESTIMATES)
    if kind == "get_fund_data":
        return (bool(str(data.get("description") or "").strip())
                or any(_contains_number(data.get(field)) for field in
                       ("asset_classes", "sector_weightings", "top_holdings", "key_figures")))
    # News queried for a symbol does not prove that the article concerns it,
    # and news summaries alone do not establish economic or valuation basis.
    return False


def validate_entry(recommendation, evidence, *, as_of=None):
    """Raise a fixed ValueError when a proposed entry lacks matching inputs."""
    if recommendation.get("action") != "enter":
        return
    symbol = _symbol(recommendation.get("instrument"))
    if not symbol or symbol.startswith("^") or symbol.endswith("=F"):
        raise ValueError("entry_requires_executable_instrument")
    at = _timestamp(as_of) if as_of is not None else datetime.now(timezone.utc)
    if at is None:
        raise ValueError("entry_requires_valid_as_of")
    try:
        sources = [evidence[identifier] for identifier in recommendation.get("key_evidence", [])]
    except (KeyError, TypeError):
        raise ValueError("entry_requires_known_evidence") from None
    if not any(_quote(source, symbol, at) for source in sources):
        raise ValueError("entry_requires_current_numeric_instrument_quote")
    if not any(_economic_basis(source, symbol) for source in sources):
        raise ValueError("entry_requires_matching_economic_evidence")
