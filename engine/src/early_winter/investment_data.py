"""Explicit, dated data adapters for investment research; no import-time I/O.

The catalogue describes eligible research vehicles, not recommendations or current
holdings weights. Live snapshots are never backdated for historical replay.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
import re
from urllib.parse import quote as urlquote, urlsplit


ROOT = Path(__file__).resolve().parents[2]
CATALOG_PATH = ROOT / "config" / "investment_instruments.json"
SYMBOL = re.compile(r"(?:[A-Z][A-Z0-9.-]{0,11}|\^[A-Z][A-Z0-9]{0,11}|[A-Z0-9]{1,8}=F)\Z")
ASSET_TYPES = {"stock", "etf", "future", "index"}
SECTORS = {"information_technology", "financials", "health_care", "industrials",
           "energy", "materials", "consumer_staples", "consumer_discretionary",
           "utilities", "real_estate", "communication_services"}


def _time(value):
    result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("timezone_required")
    return result.astimezone(timezone.utc)


def _now():
    return datetime.now(timezone.utc)


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        allow_nan=False, separators=(",", ":")).encode()).hexdigest()


def _url(value, *, optional=False):
    if not value and optional:
        return ""
    parsed = urlsplit(str(value))
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username or parsed.password:
        raise ValueError("invalid_source_url")
    return str(value)


def _write_new(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


def eligible_instruments(as_of, catalog=None):
    """Return dated catalogue entries visible at as_of, without changing dates.

    A supplied historical catalogue must itself be an archived or explicitly
    reconstructed universe. The current bundled catalogue is not retroactive.
    """
    cutoff = _time(as_of)
    if catalog is None:
        catalog = CATALOG_PATH
    if isinstance(catalog, (str, Path)):
        catalog = json.loads(Path(catalog).read_text(encoding="utf-8"))
    rows = catalog.get("instruments", []) if isinstance(catalog, dict) else catalog
    if not isinstance(rows, list) or len(rows) > 200:
        raise ValueError("invalid_instrument_catalogue")
    result, seen = [], set()
    for raw in rows:
        row = deepcopy(raw)
        if not isinstance(row, dict) or not SYMBOL.fullmatch(str(row.get("symbol", ""))):
            raise ValueError("invalid_instrument_symbol")
        if row["symbol"] in seen:
            raise ValueError("duplicate_instrument_symbol")
        seen.add(row["symbol"])
        row.setdefault("asset_type", "etf")
        if row["asset_type"] not in ASSET_TYPES:
            raise ValueError("invalid_instrument_asset_type")
        if row.get("sector") not in SECTORS | {"multi_asset"} or row.get("scope") not in {"sector", "theme", "company", "index", "future"}:
            raise ValueError("invalid_instrument_scope")
        expected_scope = {"stock": "company", "index": "index", "future": "future"}.get(row["asset_type"])
        if expected_scope and row["scope"] != expected_scope:
            raise ValueError("asset_scope_mismatch")
        row.setdefault("quote_unit", "points" if row["asset_type"] == "index" else "USD")
        row.setdefault("execution_kind", "directional_reference" if row["asset_type"] == "index" else
                       "continuous_reference" if row["asset_type"] == "future" and row["symbol"].endswith("=F") else "listed_security")
        for key in ("name", "theme", "exposure_description"):
            if not isinstance(row.get(key), str) or not row[key].strip():
                raise ValueError("invalid_instrument_description")
        row["source_url"] = _url(row.get("source_url"))
        available, verified = _time(row.get("available_at")), _time(row.get("verified_at"))
        if available < verified:
            raise ValueError("catalogue_cannot_predate_verification")
        if available > cutoff:
            continue
        row["available_at"], row["verified_at"] = available.isoformat(), verified.isoformat()
        row.setdefault("currency", "USD")
        if row["currency"] != "USD":
            raise ValueError("unsupported_instrument_currency")
        row.pop("catalogue_sha256", None)
        row["catalogue_sha256"] = _hash(row)
        result.append(row)
    return result


def instrument_price_context(series, as_of, catalog=None):
    """Build symbol-keyed price packets, using only visible positive closes.

    Packet fields mirror legacy price_context. The additional instrument/sector
    fields allow v2 to distinguish a narrow theme from a broad sector ETF.
    """
    from .sector_pricing import normalise_prices
    cutoff = _time(as_of)
    normalized = normalise_prices(series)
    result = {}
    for instrument in eligible_instruments(as_of, catalog):
        symbol = instrument["symbol"]
        rows = [r for r in normalized.get(symbol, []) if _time(r["available_at"]) <= cutoff]
        if not rows:
            continue
        last = rows[-1]
        changes = {}
        for days in (30, 90, 180):
            target = (datetime.fromisoformat(last["date"]).date() - timedelta(days=days)).isoformat()
            prior = next((r for r in reversed(rows) if r["date"] <= target), None)
            changes[str(days)] = round((last["close"] / prior["close"] - 1) * 100, 4) if prior else None
        pid = "P-" + symbol + "-" + last["date"]
        asset_type = instrument["asset_type"]
        content = {"symbol": symbol, "last_session": last["date"], "close": last["close"],
            "currency": instrument["currency"], "quote_unit": instrument["quote_unit"],
            "asset_type": asset_type, "execution_kind": instrument["execution_kind"],
            "prior_calendar_day_price_returns_pct": changes,
            "basis": ("provider continuous futures reference; roll effects are included, not a contract total return" if asset_type == "future" else
                      "provider index level, not directly executable" if asset_type == "index" else
                      "provider split-adjusted close; not a verified executable quote"),
            "valuation": "Price and past returns do not establish fair value or consensus."}
        if instrument.get("quote_snapshot_identity") == 2:
            # Distinct acquisition/corporate-adjustment snapshots must not
            # collide with a prior source carrying the same trading date.
            pid += "-" + _hash({"content": content, "captured_at": last.get("captured_at"),
                                "available_at": last["available_at"]})[:16]
        measured_at = last["date"] + "T00:00:00+00:00" if asset_type in {"future", "index"} else last["available_at"]
        result[symbol] = {"id": pid, "source_id": pid, "as_of": last["available_at"], "measured_at": measured_at,
            "proxy": symbol, "sector": instrument["sector"], "scope": instrument["scope"],
            "theme": instrument["theme"], "instrument": instrument,
            "price_context": content, "text": json.dumps(content, ensure_ascii=False),
            "source_ids": [pid], "price_status": "known", "valuation_status": "unknown",
            "url": "https://finance.yahoo.com/quote/" + urlquote(symbol, safe="") + "/history/",
            "provenance_status": "market_data", "reconstruction": True,
            "retrieved_at": last.get("captured_at"),
            "provenance": {"kind": "historical_price_reconstruction",
                "provider": last.get("provider", "supplied_price_series"),
                "provider_source_url": last.get("source_url"),
                "visible_data_sha256": _hash(content)}}
    return result


def pricing_source_rows(pricing, as_of):
    """Convert v2 packets to ordinary source rows, validating visible dates."""
    cutoff, rows = _time(as_of), []
    for symbol, packet in pricing.items():
        if not SYMBOL.fullmatch(symbol) or packet.get("proxy") != symbol:
            raise ValueError("instrument_pricing_proxy_mismatch")
        moment = _time(packet.get("as_of"))
        if moment > cutoff or packet.get("sector") not in SECTORS | {"multi_asset"}:
            raise ValueError("future_or_invalid_instrument_pricing")
        rows.append({**deepcopy(packet), "kind": "pricing", "entities": [symbol],
            "published_at": moment.isoformat(), "available_at": moment.isoformat(),
            "text": packet.get("text") or json.dumps(packet["price_context"], ensure_ascii=False)})
    return rows


def price_observations(series, as_of, catalog=None):
    """Only actual supplied closes become condition observations; no estimates."""
    return [{"metric": "close", "subject": symbol, "value": packet["price_context"]["close"],
             "unit": packet["price_context"].get("quote_unit", "USD"), "as_of": packet.get("measured_at", packet["as_of"]), "available_at": packet["as_of"],
             "source_id": packet["id"]}
            for symbol, packet in instrument_price_context(series, as_of, catalog).items()]


def fetch_investment_prices(cache_dir, *, as_of=None, catalog=None):
    """Explicit public refresh; fixed Yahoo host, bounded symbols and response size.

    Historical queries may fetch reconstructed price history, but never create
    historical catalogue or consensus evidence. Returns (series, errors).
    """
    from urllib.request import Request, urlopen
    cutoff = _time(as_of) if as_of else _now()
    if cutoff > _now() + timedelta(seconds=5):
        raise ValueError("future_refresh_cutoff")
    folder = Path(cache_dir)
    folder.mkdir(parents=True, exist_ok=True)
    instruments = eligible_instruments(cutoff.isoformat(), catalog)
    symbols = sorted({r["symbol"] for r in instruments} | {"SPY"})
    errors, series = {}, {}
    for symbol in symbols:
        path = folder / (symbol + ".json")
        try:
            if not path.exists() or _now().timestamp() - path.stat().st_mtime >= 3600:
                url = ("https://query1.finance.yahoo.com/v8/finance/chart/" + urlquote(symbol, safe="") +
                       "?interval=1d&period1=" + str(int((cutoff - timedelta(days=400)).timestamp())) +
                       "&period2=" + str(int(cutoff.timestamp())) + "&events=div%2Csplits")
                with urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0 EarlywinterResearch/2.0"}), timeout=20) as response:
                    raw = response.read(5_000_001)
                if len(raw) > 5_000_000:
                    raise ValueError("price_response_too_large")
                data = json.loads(raw)
                block = data["chart"]["result"][0]
                if block["meta"]["symbol"].upper() != symbol:
                    raise ValueError("price_response_symbol_mismatch")
                data["earlywinter_capture"] = {"captured_at": _now().isoformat(), "url": url,
                    "reconstruction": True, "requested_cutoff": cutoff.isoformat()}
                temp = path.with_suffix(".json.tmp")
                temp.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False), encoding="utf-8")
                temp.replace(path)
            # Keep individual cache failures isolated; normalize with the legacy adapter.
            data = json.loads(path.read_text(encoding="utf-8"))
            block = data["chart"]["result"][0]
            if block["meta"]["symbol"].upper() != symbol:
                raise ValueError("cached_symbol_mismatch")
            from zoneinfo import ZoneInfo
            quote = block["indicators"]["quote"][0]["close"]
            adj = block["indicators"].get("adjclose", [{"adjclose": quote}])[0]["adjclose"]
            rows = []
            for ts, close, adjusted in zip(block.get("timestamp", []), quote, adj):
                if close is None or adjusted is None:
                    continue
                # Non-equity session boundaries vary by exchange. Until a
                # settlement timestamp is supplied, make them visible only at
                # real capture time instead of assigning a US equity close.
                instrument = next((i for i in instruments if i["symbol"] == symbol), {})
                extra = ({"available_at": data.get("earlywinter_capture", {}).get("captured_at", _now().isoformat())}
                         if instrument.get("asset_type") in {"future", "index"} else {})
                rows.append({**extra, "date": datetime.fromtimestamp(ts, timezone.utc).astimezone(ZoneInfo("America/New_York")).date().isoformat(),
                    "close": close, "adjclose": adjusted, "provider": "Yahoo Finance",
                    "captured_at": data.get("earlywinter_capture", {}).get("captured_at"),
                    "source_url": data.get("earlywinter_capture", {}).get("url"),
                    "source_file_sha256": _hash(data)})
            from .sector_pricing import normalise_prices
            series.update(normalise_prices({symbol: rows}))
        except Exception as exc:
            errors[symbol] = type(exc).__name__
    return series, errors


def fetch_estimate_snapshot(symbol, *, cache_dir=None):
    """Fetch CURRENT yfinance estimate tables explicitly; never accepts as_of.

    A missing optional dependency/provider is a returned gap. Installation is a
    separate environment operation. No trading or paid API is invoked here.
    """
    if not SYMBOL.fullmatch(str(symbol)):
        raise ValueError("invalid_estimate_symbol")
    if importlib.util.find_spec("yfinance") is None:
        return {"status": "provider_unavailable", "symbol": symbol, "provider": "yfinance",
                "reason": "Optional yfinance dependency is not installed; no estimates fabricated."}
    try:
        import yfinance as yf
        ticker = yf.Ticker(symbol)
        tables = {}
        for name in ("earnings_estimate", "revenue_estimate", "eps_trend", "eps_revisions"):
            table = getattr(ticker, name)
            if table is not None and not table.empty:
                # Pandas JSON maps NaN/inf to null and dates to serializable values.
                tables[name] = json.loads(table.to_json(orient="index", date_format="iso"))
        captured = _now().isoformat()
        snapshot = {"status": "available" if tables else "empty", "symbol": symbol,
            "provider": "Yahoo Finance via yfinance", "as_of": captured,
            "available_at": captured, "captured_at": captured, "tables": tables,
            "historical_snapshot": False,
            "notice": "Current vendor snapshot; internal 7/30/60/90-day trend columns are not archived point-in-time consensus."}
        snapshot["snapshot_sha256"] = _hash(snapshot)
        if cache_dir:
            _write_new(Path(cache_dir) / (symbol + "-" + snapshot["snapshot_sha256"][:20] + ".json"), snapshot)
        return snapshot
    except Exception as exc:
        return {"status": "provider_error", "symbol": symbol, "provider": "yfinance", "error_type": type(exc).__name__}


def estimate_snapshot_source(snapshot, as_of, *, sector=None):
    """Expose a captured estimate snapshot only after its actual availability."""
    if snapshot.get("status") != "available":
        return None
    if not SYMBOL.fullmatch(str(snapshot.get("symbol", ""))):
        raise ValueError("invalid_estimate_symbol")
    if "snapshot_sha256" in snapshot:
        if _hash({k: v for k, v in snapshot.items() if k != "snapshot_sha256"}) != snapshot["snapshot_sha256"]:
            raise ValueError("estimate_snapshot_tampered")
    available = _time(snapshot["available_at"])
    captured = _time(snapshot["captured_at"])
    if available < captured:
        raise ValueError("estimate_snapshot_backdated")
    if max(available, captured) > _time(as_of):
        return None
    content = {"symbol": snapshot["symbol"], "tables": snapshot["tables"], "notice": snapshot["notice"]}
    return {"id": "E-" + snapshot["symbol"] + "-" + _hash(snapshot)[:16],
        "title": snapshot["symbol"] + " analyst estimate snapshot", "kind": "estimates",
        "text": json.dumps(content, ensure_ascii=False, allow_nan=False),
        "published_at": available.isoformat(), "available_at": available.isoformat(),
        "retrieved_at": captured.isoformat(), "scope": "company", "entities": [snapshot["symbol"]],
        "sectors": [sector] if sector in SECTORS else [],
        "url": "https://finance.yahoo.com/quote/" + snapshot["symbol"] + "/analysis/",
        "provenance_status": "market_data", "provenance": {"kind": "market_data",
            "snapshot_sha256": _hash(snapshot), "current_vendor_snapshot": True}}


def import_research_report(path, archive_dir, *, published_at, source_url="", title=None,
                           sectors=(), entities=()):
    """Import an explicitly selected TXT/MD/PDF as exact page-located excerpts.

    import time is actual availability; an older publication date never makes a
    newly acquired report available to a historical replay. PDF is text extraction
    only, without OCR or verification of the report's financial claims.
    """
    source = Path(path).resolve()
    if source.suffix.lower() not in {".txt", ".md", ".pdf"}:
        raise ValueError("unsupported_report_format")
    if source.stat().st_size > 50_000_000:
        raise ValueError("report_too_large")
    published = _time(published_at)
    captured = _now()
    if published > captured or captured > _now() + timedelta(seconds=5):
        raise ValueError("invalid_report_dates")
    url = _url(source_url, optional=True)
    if set(sectors) - SECTORS:
        raise ValueError("unknown_report_sector")
    raw = source.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    import_id = _hash([sha, captured.isoformat(), published.isoformat(), url])[:16]
    pages = []
    if source.suffix.lower() == ".pdf":
        from pypdf import PdfReader
        reader = PdfReader(str(source))
        if reader.is_encrypted:
            raise ValueError("encrypted_pdf_requires_decryption")
        if len(reader.pages) > 1000:
            raise ValueError("too_many_report_pages")
        pages = [(i + 1, page.extract_text() or "") for i, page in enumerate(reader.pages)]
    else:
        pages = [(1, raw.decode("utf-8-sig"))]
    records, empty_pages = [], []
    for page, text in pages:
        if not text.strip():
            empty_pages.append(page)
            continue
        for offset in range(0, len(text), 12000):
            excerpt = text[offset:offset + 12000]
            if not excerpt.strip():
                continue
            ident = f"R-{import_id}-p{page}-{offset}"
            records.append({"id": ident, "title": (title or source.stem) + f" · page {page}",
                "text": excerpt, "url": url, "published_at": published.isoformat(),
                "available_at": captured.isoformat(), "retrieved_at": captured.isoformat(),
                "kind": "report", "scope": "company" if entities else "unknown",
                "sectors": list(sectors), "entities": list(entities),
                "origin_id": url or "local-report:" + sha,
                "provenance_status": "attributed_summary",
                "provenance": {"kind": "user_supplied_report_excerpt", "document_sha256": sha,
                    "page": page, "character_offset": offset, "excerpt_chars": len(excerpt),
                    "extraction": "pypdf_text_no_ocr" if source.suffix.lower() == ".pdf" else "utf8_text",
                    "exact_extracted_text": True, "financial_claims_verified": False}})
    receipt = {"version": 1, "document_sha256": sha, "source_filename": source.name,
        "published_at": published.isoformat(), "imported_at": captured.isoformat(),
        "pages": len(pages), "empty_pages": empty_pages, "sources": records,
        "status": "imported" if records else "no_extractable_text",
        "notice": "Exact extracted excerpts, not independent corroboration; image-only pages need OCR."}
    receipt["receipt_sha256"] = _hash(receipt)
    destination = Path(archive_dir) / (sha[:20] + "-" + receipt["receipt_sha256"][:12] + ".json")
    if destination.exists():
        prior = json.loads(destination.read_text(encoding="utf-8"))
        if prior != receipt:
            raise ValueError("report_archive_collision")
    else:
        _write_new(destination, receipt)
    return {**receipt, "archive_path": str(destination.resolve())}


def load_research_archive(path, as_of):
    """Read explicit local archive files; do not upgrade acquisition timestamps."""
    cutoff, rows, seen = _time(as_of), [], {}
    path = Path(path)
    if not path.exists():
        return []
    files = [path] if path.is_file() else sorted(path.glob("*.json"))
    if len(files) > 1000:
        raise ValueError("research_archive_too_large")
    for file in files:
        payload = json.loads(file.read_text(encoding="utf-8"))
        if isinstance(payload, dict) and "receipt_sha256" in payload:
            expected = payload["receipt_sha256"]
            if _hash({k: v for k, v in payload.items() if k != "receipt_sha256"}) != expected:
                raise ValueError("research_archive_tampered")
        if isinstance(payload, dict) and "tables" in payload and "symbol" in payload:
            snapshot_source = estimate_snapshot_source(payload, as_of, sector=payload.get("sector"))
            sources = [snapshot_source] if snapshot_source else []
        else:
            sources = payload.get("sources", []) if isinstance(payload, dict) else payload
        if not isinstance(sources, list):
            raise ValueError("invalid_research_archive")
        for source in sources:
            available = _time(source["available_at"])
            published = _time(source["published_at"])
            captured = _time(source.get("retrieved_at", source["available_at"]))
            if available < published or available < captured:
                raise ValueError("research_archive_backdated")
            if max(available, published, captured) > cutoff:
                continue
            if source["id"] in seen:
                if seen[source["id"]] != source:
                    raise ValueError("conflicting_research_source")
                continue
            if not isinstance(source.get("text"), str) or not source["text"].strip():
                raise ValueError("empty_research_source")
            _url(source.get("url", ""), optional=True)
            seen[source["id"]] = source
            rows.append(deepcopy(source))
    return rows
