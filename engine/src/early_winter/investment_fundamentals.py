"""Current, explicitly dated Yahoo fundamentals for funds and individual assets."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
from copy import deepcopy
from urllib.parse import quote

from .yahoo_mcp import YahooFinanceMCP, SIDECAR_PYTHON, _bounded_process, _symbol, _timestamp

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CACHE = ROOT / "memory_training/private/investment_fundamentals"
DEFAULT_SYMBOLS = ("XLU", "SMH", "SOXX")
SUPPLEMENT = ROOT / "scripts/yahoo_fundamental_fields.py"
VERSION = 1
CACHE_SECONDS = 21600

_YAHOO_SECTORS = {"technology": "information_technology", "financial services": "financials",
    "healthcare": "health_care", "health care": "health_care", "industrials": "industrials",
    "energy": "energy", "basic materials": "materials", "consumer defensive": "consumer_staples",
    "consumer cyclical": "consumer_discretionary", "utilities": "utilities", "real estate": "real_estate",
    "communication services": "communication_services"}

_ETF_METRICS = (
    ("fundamental_snapshot_available", "status", "event", "available only when reported holdings, usable next-fiscal-year EPS revisions and forward valuation are all present; evidence arrival, not a market price crossing"),
    ("holdings_weight_coverage_pct", "percent", "threshold", "Sum of the reported ETF weights actually analyzed, not full-fund coverage"),
    ("eps_revision_30d_fy1_pct", "percent", "threshold", "Covered-weight-normalized change in each holding's next-fiscal-year EPS consensus versus its vendor current-snapshot 30daysAgo column; fiscal years differ"),
    ("eps_revision_coverage_pct", "percent", "threshold", "ETF portfolio weight with usable next-fiscal-year EPS revision inputs"),
    ("forward_earnings_yield_pct", "percent", "threshold", "100 times covered-weight-normalized sum of weight/positive forward PE; covered holdings only"),
    ("forward_pe_covered_holdings", "multiple", "threshold", "Harmonic forward PE over covered positive-PE holdings; not an official whole-fund PE"),
    ("forward_valuation_coverage_pct", "percent", "threshold", "ETF portfolio weight with usable positive forward PE"),
)
_COMPANY_METRICS = (
    ("fundamental_snapshot_available", "status", "event", "available only when next-fiscal-year EPS revision, forward PE and forward EPS are all present"),
    ("forward_pe", "multiple", "threshold", "Yahoo's current company forward PE; its forecast basis may differ from normalized EPS tables"),
    ("forward_eps", "currency_per_share", "threshold", "Yahoo company forward EPS; per-field currency is not explicit in info. Same-company tracking only; never add or compare nominal EPS across companies"),
    ("eps_revision_30d_fy1_pct", "percent", "threshold", "Current vendor next-fiscal-year EPS trend versus the same row's 30daysAgo value; no historical availability implied"),
)
_QUOTE_METRICS = (("quote_snapshot_available", "status", "event",
    "A current Yahoo quote metadata snapshot was acquired; no company earnings, ETF holdings or futures curve is implied"),)


def _asset_type(symbol, catalog=None):
    symbol = _symbol(symbol)
    if symbol.startswith("^"):
        return "index"
    if symbol.endswith("=F"):
        return "future"
    if catalog is None:
        try:
            catalog = json.loads((ROOT / "config/investment_instruments.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            catalog = []
    rows = catalog.get("instruments", []) if isinstance(catalog, dict) else catalog
    for row in rows or []:
        if row.get("symbol") == symbol:
            value = row.get("asset_type")
            if value in {"stock", "equity", "company"}:
                return "stock"
            if value in {"etf", "fund"}:
                return "etf"
            if row.get("scope") in {"sector", "theme"}:
                return "etf"
    return "etf" if symbol in DEFAULT_SYMBOLS else "stock"


def fundamental_metric_catalog(symbols=DEFAULT_SYMBOLS, *, catalog=None):
    """Static supported definitions only: no values, timestamps or invented signals."""
    if not isinstance(symbols, (tuple, list)) or not 1 <= len(symbols) <= 20:
        raise ValueError("fundamental_symbols_must_be_1_to_20")
    groups = {}
    for symbol in dict.fromkeys(_symbol(value) for value in symbols):
        kind = _asset_type(symbol, catalog)
        definitions = _ETF_METRICS if kind == "etf" else _COMPANY_METRICS if kind == "stock" else _QUOTE_METRICS
        for metric, unit, condition_kind, description in definitions:
            key = (metric, unit, condition_kind, description, kind)
            groups.setdefault(key, []).append(symbol)
    return [{"metric": metric, "unit": unit, "kind": kind, "subjects": subjects,
        "asset_type": asset_type, "description": description, "max_age_days": 7,
        "recommended_for_conditions": True, "historical_point_in_time": False}
        for (metric, unit, kind, description, asset_type), subjects in groups.items()]


def _now():
    return datetime.now(timezone.utc).isoformat()


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                                    separators=(",", ":")).encode("utf-8")).hexdigest()


def _number(value, *, positive=False):
    if type(value) not in (int, float):
        return None
    try:
        result = float(value)
    except (OverflowError, ValueError):
        return None
    return result if math.isfinite(result) and (not positive or result > 0) else None


def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
    with path.open("w", encoding="utf-8") as stream:
        stream.write(encoded)


def _write_immutable(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
    except FileExistsError:
        if json.loads(path.read_text(encoding="utf-8")) != value:
            raise ValueError("fundamental_artifact_collision")


def _request(tool, symbol, *, client, cache, refresh, arguments=None, field_reader=None):
    arguments = arguments or {"symbol": symbol}
    key = _hash({"tool": tool, "arguments": arguments})
    path = cache / "requests" / (key + ".json")
    if not refresh:
        try:
            previous = json.loads(path.read_text(encoding="utf-8"))
            age = (datetime.now(timezone.utc) - _timestamp(previous["captured_at"])).total_seconds()
            if previous.get("status") == "ok" and 0 <= age <= CACHE_SECONDS:
                return previous
        except (OSError, ValueError, TypeError, KeyError):
            pass
    if tool == "fundamental_fields":
        if field_reader is not None:
            result = field_reader(symbol)
        else:
            try:
                raw = _bounded_process([str(SIDECAR_PYTHON), "-I", str(SUPPLEMENT)],
                    json.dumps({"symbol": symbol}).encode("utf-8"), timeout_seconds=60)
                result = json.loads(raw)
            except (OSError, ValueError, RuntimeError) as exc:
                result = {"status": "error", "data": None, "captured_at": _now(),
                    "diagnostics": {"error_type": type(exc).__name__}}
    else:
        result = client.call(tool, arguments)
    if not isinstance(result, dict) or result.get("status") != "ok" or not isinstance(result.get("data"), dict):
        return {"status": "error", "tool": tool, "symbol": symbol, "captured_at": _now(),
                "diagnostics": result.get("diagnostics", {}) if isinstance(result, dict) else {"code": "invalid_result"}}
    captured = _timestamp(result.get("captured_at"))
    if captured is None or captured > datetime.now(timezone.utc):
        return {"status": "error", "tool": tool, "symbol": symbol, "captured_at": _now(),
                "diagnostics": {"code": "invalid_provider_capture"}}
    result = {**result, "tool": tool, "symbol": symbol, "data_sha256": _hash(result["data"])}
    _write(path, result)
    return result


def _holdings(data, limit):
    selected, issues = {}, []
    for raw in data.get("top_holdings", []) if isinstance(data.get("top_holdings"), list) else []:
        if not isinstance(raw, dict):
            continue
        try:
            symbol = _symbol(raw.get("symbol") or raw.get("Symbol"))
        except ValueError:
            continue
        weight = _number(raw.get("Holding Percent", raw.get("holdingPercent", raw.get("weight"))), positive=True)
        if weight is None or weight > 1:
            issues.append("invalid_or_missing_weight:" + symbol)
            continue
        if symbol in selected:
            issues.append("duplicate_holding:" + symbol)
            continue
        selected[symbol] = {"symbol": symbol, "name": str(raw.get("Name") or raw.get("name") or symbol)[:160], "weight": weight}
    rows = sorted(selected.values(), key=lambda row: (-row["weight"], row["symbol"]))[:limit]
    if sum(row["weight"] for row in rows) > 1.00001:
        return [], [*issues, "reported_weights_exceed_one"]
    return rows, issues


def _revision(estimates):
    for row in estimates.get("eps_trend", []):
        if not isinstance(row, dict) or row.get("period") != "+1y":
            continue
        now, prior = _number(row.get("current")), _number(row.get("30daysAgo"), positive=True)
        # Request one explicit methodology. Mixed GAAP/normalized comparisons do
        # not silently enter the same covered-holdings aggregate.
        method = str(row.get("methodology") or "unknown").casefold()
        if now is not None and prior is not None and method == "normalized":
            return {"value": (now / prior - 1) * 100, "current": now, "days_ago_30": prior,
                    "period": "+1y", "methodology": method, "currency": row.get("currency")}
    return None


def _source(symbol, asset_type, content, metrics, inputs, cache, *, context=None):
    context = context or {}
    component_artifact = {"symbol": symbol, "inputs": inputs, "historical_point_in_time": False}
    component_hash = _hash(component_artifact)
    _write_immutable(cache / "components" / (symbol + "-" + component_hash[:24] + ".json"), component_artifact)
    semantic_hash = _hash({"symbol": symbol, "asset_type": asset_type, "content": content,
        "metrics": metrics, "scope": context.get("scope"), "theme": context.get("theme"), "sector": context.get("sector")})
    acquisitions = sorted({row["captured_at"] for row in inputs if row.get("status") == "ok"})
    # Cached provider responses keep their snapshot; an actual refresh gets a
    # new acquisition-bound snapshot even if values did not change. Semantic
    # identity stays separate so workers can distinguish refreshed data from a
    # changed investment signal. Underlying report dates remain unknown.
    identity = "FND-" + _hash({"semantic_data_sha256": semantic_hash, "provider_acquisitions": acquisitions})[:32]
    path = cache / "sources" / (identity + ".json")
    if path.exists():
        existing = json.loads(path.read_text(encoding="utf-8"))
        if existing.get("source_sha256") != _hash({k: v for k, v in existing.items() if k != "source_sha256"}):
            raise ValueError("fundamental_snapshot_tampered")
        return existing
    captured = _now()
    observations = [{"metric": name, "subject": symbol, "value": value, "unit": unit,
        "as_of": captured, "available_at": captured, "source_id": identity} for name, value, unit in metrics]
    source = {"id": identity, "title": symbol + " current fundamentals and valuation snapshot",
        "kind": "estimates" if asset_type in {"etf", "stock"} else "market_quote",
        "scope": context.get("scope", "company" if asset_type == "stock" else asset_type),
        "asset_type": asset_type, "entities": [symbol],
        "sectors": [context["sector"]] if context.get("sector") in {
            "information_technology", "financials", "health_care", "industrials", "energy", "materials",
            "consumer_staples", "consumer_discretionary", "utilities", "real_estate", "communication_services"} else [],
        "theme": context.get("theme", ""), "text": json.dumps(content, ensure_ascii=False, separators=(",", ":"))[:2400],
        "url": "https://finance.yahoo.com/quote/" + symbol + ("/holdings/" if asset_type == "etf" else "/analysis/" if asset_type == "stock" else "/"),
        "published_at": captured, "available_at": captured, "retrieved_at": captured,
        "captured_at": captured, "publication_basis": "current_snapshot_acquisition",
        "publication_status": "original_underlying_dates_not_supplied", "original_published_at": None,
        "provenance_status": "market_data", "valuation_status": "partial" if any("pe" in name or "yield" in name for name, _, _ in metrics) else "unknown",
        "price_status": "unknown", "observations": observations,
        "origin_id": "yahoo-finance:" + symbol,
        "provenance": {"kind": "market_data", "provider": "Yahoo Finance via MCP and isolated yfinance",
            "current_vendor_snapshot": True, "historical_point_in_time": False,
            "semantic_data_sha256": semantic_hash, "provider_acquisition_times": acquisitions,
            "component_artifact_sha256": component_hash,
            "component_snapshot_hashes": sorted({row["data_sha256"] for row in inputs if row.get("status") == "ok"}),
            "holdings_report_date": None, "content_sha256": _hash(content),
            "notice": "Acquisition time is known; underlying holdings/forecast publication dates may be absent. Current vendor trend columns are not archived consensus."}}
    source["source_sha256"] = _hash(source)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as stream:
            json.dump(source, stream, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
    except FileExistsError:
        return json.loads(path.read_text(encoding="utf-8"))
    return source


def fetch_fundamental_evidence(symbols=DEFAULT_SYMBOLS, *, cache_dir=None, archive_dir=None,
        max_holdings=10, refresh=False, client=None, field_reader=None, catalog=None):
    """Explicit current acquisition; max 10 holdings per fund, no historical as_of.

    One compact source per requested asset. Component details and raw snapshots
    remain in private artifacts. No company EPS values are summed into ETF EPS.
    """
    definitions = fundamental_metric_catalog(symbols, catalog=catalog)
    symbols = tuple(dict.fromkeys(_symbol(symbol) for symbol in symbols))
    if len(symbols) > 12 or type(max_holdings) is not int or not 1 <= max_holdings <= 10 or type(refresh) is not bool:
        raise ValueError("invalid_fundamental_request_bounds")
    cache = Path(cache_dir) if cache_dir is not None else DEFAULT_CACHE
    client = client if client is not None else YahooFinanceMCP(cache_dir=cache / "mcp")
    if catalog is None:
        catalog = json.loads((ROOT / "config/investment_instruments.json").read_text(encoding="utf-8"))
    contexts = {row["symbol"]: row for row in (catalog.get("instruments", []) if isinstance(catalog, dict) else catalog)}
    funds, kinds, components, issues = {}, {}, {}, []
    calls = 0
    for symbol in symbols:
        kind = kinds[symbol] = _asset_type(symbol, catalog)
        if kind == "etf":
            result = _request("get_fund_data", symbol, client=client, cache=cache, refresh=refresh,
                              arguments={"symbol": symbol, "limit": max_holdings})
            calls += 1
            holdings, errors = _holdings(result.get("data") or {}, max_holdings)
            funds[symbol] = {"input": result, "holdings": holdings}
            issues.extend({"symbol": symbol, "code": error} for error in errors)
            for holding in holdings:
                components.setdefault(holding["symbol"], {})
        elif kind == "stock":
            components.setdefault(symbol, {})
    if len(components) > 50:
        raise ValueError("fundamental_component_limit_exceeded")
    for symbol in components:
        estimates = _request("get_estimates", symbol, client=client, cache=cache, refresh=refresh,
            arguments={"symbol": symbol, "methodology": "normalized"})
        fields = _request("fundamental_fields", symbol, client=client, cache=cache, refresh=refresh, field_reader=field_reader)
        calls += 2
        components[symbol] = {"estimates": estimates, "fields": fields,
            "revision": _revision(estimates.get("data") or {})}
    sources, coverage, applicability = [], {}, {}
    for symbol in symbols:
        kind, metrics = kinds[symbol], []
        inputs = []
        if kind == "etf":
            fund = funds[symbol]
            inputs.append(fund["input"])
            holdings = fund["holdings"]
            total = sum(row["weight"] for row in holdings)
            revisions, valuations = [], []
            detail = []
            for holding in holdings:
                component = components[holding["symbol"]]
                fields = component["fields"].get("data") or {}
                revision = component["revision"]
                pe = _number(fields.get("forwardPE"), positive=True)
                if revision is not None:
                    revisions.append((holding["weight"], revision["value"]))
                if pe is not None:
                    valuations.append((holding["weight"], pe))
                detail.append({**holding, "forwardPE": pe, "forwardEps": fields.get("forwardEps"),
                    "currency": fields.get("currency"), "revision": revision})
                inputs.extend([component["estimates"], component["fields"]])
            rev_weight, pe_weight = sum(w for w, _ in revisions), sum(w for w, _ in valuations)
            if total:
                metrics.extend([("holdings_weight_coverage_pct", total * 100, "percent"),
                    ("eps_revision_coverage_pct", rev_weight * 100, "percent"),
                    ("forward_valuation_coverage_pct", pe_weight * 100, "percent")])
            if rev_weight:
                metrics.append(("eps_revision_30d_fy1_pct", sum(w * change for w, change in revisions) / rev_weight, "percent"))
            if pe_weight:
                earnings_yield = sum(w / pe for w, pe in valuations) / pe_weight
                metrics.extend([("forward_earnings_yield_pct", earnings_yield * 100, "percent"),
                                ("forward_pe_covered_holdings", 1 / earnings_yield, "multiple")])
            complete = bool(total and rev_weight and pe_weight)
            if complete:
                metrics.insert(0, ("fundamental_snapshot_available", "available", "status"))
            coverage[symbol] = {"analyzed_holdings": len(holdings), "holdings_weight_pct": total * 100,
                "eps_revision_weight_pct": rev_weight * 100, "valuation_weight_pct": pe_weight * 100,
                "holdings_report_date": None, "full_fund_coverage_claimed": False}
            content = {"symbol": symbol, "asset_type": kind, "metrics": {name: {"value": round(value, 8) if isinstance(value, float) else value, "unit": unit} for name, value, unit in metrics},
                "coverage": coverage[symbol], "formulas": "revision=sum(w*100*(EPS_now/EPS_30daysAgo-1))/covered_w; earnings_yield=sum(w/forwardPE)/covered_w; PE=1/yield",
                "scope": "Covered holdings only; current weights and each holding's next fiscal year. No summed ETF EPS, no official fund PE. Underlying holdings report date unknown; snapshot acquired now.",
                "holdings": [{"symbol": row["symbol"], "weight": row["weight"]} for row in holdings]}
            applicability[symbol] = {"asset_type": kind, "fundamentals": "available" if complete else "partial" if metrics else "missing"}
        elif kind == "stock":
            component = components[symbol]
            fields = component["fields"].get("data") or {}
            pe, eps = _number(fields.get("forwardPE"), positive=True), _number(fields.get("forwardEps"))
            revision = component["revision"]
            if pe is not None:
                metrics.append(("forward_pe", pe, "multiple"))
            if eps is not None:
                metrics.append(("forward_eps", eps, "currency_per_share"))
            if revision is not None:
                metrics.append(("eps_revision_30d_fy1_pct", revision["value"], "percent"))
            if pe is not None and eps is not None and revision is not None:
                metrics.insert(0, ("fundamental_snapshot_available", "available", "status"))
            inputs = [component["estimates"], component["fields"]]
            content = {"symbol": symbol, "asset_type": kind, "metrics": {name: {"value": value, "unit": unit} for name, value, unit in metrics},
                "quote_currency": fields.get("currency"), "financial_reporting_currency": fields.get("financialCurrency"),
                "forward_eps_currency": None, "forward_eps_currency_status": "info endpoint provides no explicit per-field currency; do not equate quote and reporting currencies",
                "revision_inputs": revision, "profile": {key: fields.get(key) for key in ("shortName", "sector", "industry", "quoteType")},
                "notice": "Company-only. Vendor native forward PE/forward EPS may differ from normalized EPS forecast basis. Current 30daysAgo vendor column is not an archived historical forecast."}
            applicability[symbol] = {"asset_type": kind, "fundamentals": "available" if len(metrics) == 4 else "partial" if metrics else "missing"}
        else:
            fields_result = _request("fundamental_fields", symbol, client=client, cache=cache, refresh=refresh, field_reader=field_reader)
            calls += 1
            inputs = [fields_result]
            fields = fields_result.get("data") or {}
            if _number(fields.get("regularMarketPrice"), positive=True) is not None:
                metrics.append(("quote_snapshot_available", "available", "status"))
            content = {"symbol": symbol, "asset_type": kind, "quote_metadata": fields,
                "earnings_and_holdings": "not_applicable", "notice": "Index/future quote metadata only; no company EPS, ETF holdings or forward PE aggregation. Futures expiry/multiplier/roll and curve evidence must be separately verified."}
            applicability[symbol] = {"asset_type": kind, "fundamentals": "not_applicable", "quote": "available" if metrics else "missing",
                "gaps": ["No company earnings/ETF holdings inference", "No curve or contract multiplier supplied"] if kind == "future" else ["No index aggregate earnings supplied"]}
        if metrics:
            source = _source(symbol, kind, content, metrics, inputs, cache, context=contexts.get(symbol))
            sources.append(source)
        else:
            issues.append({"symbol": symbol, "code": "no_usable_fundamental_metrics"})
        for provider_result in inputs:
            if provider_result.get("status") != "ok":
                issues.append({"symbol": provider_result.get("symbol", symbol), "code": "provider_data_missing",
                    "tool": provider_result.get("tool"), "diagnostics": provider_result.get("diagnostics", {})})
    observations = [deepcopy_observation for source in sources for deepcopy_observation in source["observations"]]
    partial = any(row.get("fundamentals") in {"partial", "missing"} or row.get("quote") == "missing" for row in applicability.values())
    result = {"status": "ok" if len(sources) == len(symbols) and not issues and not partial else "partial" if sources else "unavailable",
        "sources": sources, "observations": observations, "metric_catalog": definitions, "coverage": coverage,
        "applicability": applicability, "effective_as_of": _now(), "diagnostics": {"issues": issues, "requested_assets": len(symbols),
            "unique_company_components": len(components), "bounded_request_operations": calls,
            "point_in_time_history": False, "paid_model_calls": 0, "max_holdings_per_fund": max_holdings}}
    result["receipt_sha256"] = _hash(result)
    destination = (Path(archive_dir) if archive_dir is not None else cache / "archive") / ("fundamentals-" + result["receipt_sha256"][:24] + ".json")
    _write_immutable(destination, result)
    result["snapshot_path"] = str(destination.resolve())
    return result


def resolve_public_instruments(symbols, *, cache_dir=None, catalog=None, refresh=False, field_reader=None):
    """Verify explicitly selected Yahoo symbols and return dated catalogue rows.

    Known requested entries are returned unchanged. Unknown entries require an
    actual provider identity, type, name and currency; a ticker's spelling does
    not establish that it is a stock or ETF. Only the requested symbols are
    returned, ready to merge into the caller's existing catalogue by symbol.
    """
    from .investment_data import SYMBOL
    if not isinstance(symbols, (tuple, list)) or not 1 <= len(symbols) <= 12 or type(refresh) is not bool:
        raise ValueError("instrument_resolution_requires_1_to_12_symbols")
    selected = []
    for value in symbols:
        symbol = _symbol(value)
        if not SYMBOL.fullmatch(symbol):
            raise ValueError("invalid_resolver_symbol")
        if symbol not in selected:
            selected.append(symbol)
    if catalog is None:
        catalog = json.loads((ROOT / "config/investment_instruments.json").read_text(encoding="utf-8"))
    if isinstance(catalog, (str, Path)):
        catalog = json.loads(Path(catalog).read_text(encoding="utf-8"))
    rows = catalog.get("instruments", []) if isinstance(catalog, dict) else catalog
    if not isinstance(rows, list):
        raise ValueError("invalid_resolver_catalog")
    existing = {row["symbol"]: row for row in rows if isinstance(row, dict) and row.get("symbol")}
    folder = Path(cache_dir) if cache_dir is not None else DEFAULT_CACHE / "instrument_resolution"
    resolved, gaps, new_count = [], [], 0
    for symbol in selected:
        if symbol in existing:
            resolved.append(deepcopy(existing[symbol]))
            continue
        response = _request("fundamental_fields", symbol, client=None, cache=folder, refresh=refresh, field_reader=field_reader)
        if response.get("status") != "ok":
            gaps.append({"symbol": symbol, "code": "public_instrument_metadata_unavailable",
                         "diagnostics": response.get("diagnostics", {})})
            continue
        info = response["data"]
        actual = str(info.get("symbol") or "").strip().upper()
        provider_type = str(info.get("quoteType") or "").strip().upper()
        name = info.get("longName") or info.get("shortName")
        currency = info.get("currency")
        if actual != symbol:
            gaps.append({"symbol": symbol, "code": "provider_symbol_mismatch", "provider_symbol": actual or None})
            continue
        asset_type = {"EQUITY": "stock", "ETF": "etf", "INDEX": "index", "FUTURE": "future"}.get(provider_type)
        if asset_type is None:
            gaps.append({"symbol": symbol, "code": "unsupported_provider_asset_type", "provider_quote_type": provider_type or None})
            continue
        if not isinstance(name, str) or not name.strip() or not isinstance(currency, str) or not currency.strip():
            gaps.append({"symbol": symbol, "code": "provider_identity_fields_missing"})
            continue
        # Match the current application's explicit currency support. Never
        # convert GBp to GBP, assign USD, or silently invent FX conversions.
        if currency != "USD":
            gaps.append({"symbol": symbol, "code": "unsupported_instrument_currency", "currency": currency})
            continue
        stamp = response["captured_at"]
        sector = _YAHOO_SECTORS.get(str(info.get("sector") or "").strip().casefold(), "multi_asset")
        scope = {"stock": "company", "etf": "theme", "index": "index", "future": "future"}[asset_type]
        theme = str(info.get("industry") or name).strip()[:120]
        quote_unit = "points" if asset_type == "index" else "quote_points" if asset_type == "future" else currency
        execution = "directional_reference" if asset_type == "index" else "continuous_reference" if asset_type == "future" else "listed_security"
        description = ("Yahoo verifies an individual listed company; company exposure only." if asset_type == "stock" else
            "Yahoo verifies this ETF identity. Holdings and sector/theme concentration require separate current evidence; the fund name alone does not establish exposure." if asset_type == "etf" else
            "Yahoo index-level reference for directional research; not directly executable." if asset_type == "index" else
            "Yahoo futures price reference for directional research. Quote denomination, dated contract, expiry, multiplier, margin and roll exposure remain unverified; no specific contract execution is implied.")
        entry = {"symbol": symbol, "name": name.strip()[:240], "asset_type": asset_type,
            "sector": sector, "scope": scope, "theme": theme, "currency": currency,
            "quote_unit": quote_unit, "execution_kind": execution,
            "source_url": "https://finance.yahoo.com/quote/" + quote(symbol, safe="") + "/",
            "verified_at": stamp, "available_at": stamp, "exposure_description": description,
            "metadata_basis": "actual_yahoo_quote_identity", "provider_quote_type": provider_type,
            "metadata_data_sha256": response["data_sha256"], "quote_snapshot_identity": 2,
            "contract_details_verified": False if asset_type == "future" else None,
            "quote_unit_verified": asset_type != "future"}
        blob = {"instrument": entry, "provider_response": response, "historical_point_in_time": False}
        _write_immutable(folder / "verified" / (_hash(blob) + ".json"), blob)
        resolved.append(entry)
        new_count += 1
    return {"status": "ok" if len(resolved) == len(selected) else "partial" if resolved else "unavailable",
        "instruments": resolved, "gaps": gaps, "effective_as_of": _now(),
        "diagnostics": {"requested": len(selected), "newly_verified": new_count,
            "known_reused": sum(symbol in existing for symbol in selected), "paid_model_calls": 0,
            "no_inferred_asset_type": True, "no_invented_contract_specs": True}}
