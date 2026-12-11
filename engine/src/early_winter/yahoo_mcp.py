"""Read-only Yahoo Finance MCP adapter; third-party dependencies stay in a sidecar.

Current Yahoo observations are acquired now, even when their reporting period is
historical. They are not point-in-time backtest inputs. News contains attributed
headlines/summaries, never an assertion that the underlying article was read.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import threading
import time
from urllib.parse import quote, urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parents[2]
SERVER_VERSION = "0.13.1"
AUDITED_COMMIT = "8119ddad359efe1c7e8312f8e682c885bcb129cc"
PROVIDER = "Yahoo Finance via benethos MCP"
ENVIRONMENT = ROOT / ".venv-yahoo-mcp"
SIDECAR_PYTHON = ENVIRONMENT / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
BRIDGE = ROOT / "scripts/yahoo_mcp_bridge.py"
DEFAULT_CACHE = ROOT / "memory_training/private/yahoo_mcp_cache"
MAX_REQUEST_BYTES = 16_384
MAX_OUTPUT_BYTES = 2_097_152

# Fixed capabilities of the pinned 0.13.1 server. Industry keys are discovered
# from get_sector rather than guessed or frozen into a second industry catalog.
MARKET_KEYS = ("US", "GB", "ASIA", "EUROPE", "RATES", "COMMODITIES", "CURRENCIES", "CRYPTOCURRENCIES")
SECTOR_KEYS = ("basic-materials", "communication-services", "consumer-cyclical", "consumer-defensive",
               "energy", "financial-services", "healthcare", "industrials", "real-estate", "technology", "utilities")
DISCOVERY_TOOLS = frozenset({"get_market", "get_sector", "get_industry", "screen"})

_TOOL_KEYS = {
    "server_status": set(),
    "search": {"query", "limit"},
    "get_quote": {"symbol"},
    "get_quotes": {"symbols"},
    "get_history": {"symbol", "period", "interval", "start", "end"},
    "get_company_info": {"symbol"},
    "get_sec_filings": {"symbol", "limit"},
    "get_financials": {"symbol", "statement", "freq"},
    "get_news": {"symbol", "limit"},
    "get_recommendations": {"symbol"},
    "get_earnings": {"symbol", "limit", "methodology"},
    "get_estimates": {"symbol", "methodology"},
    "get_upgrades_downgrades": {"symbol", "limit"},
    "get_calendar": {"symbol"},
    "get_fund_data": {"symbol", "limit"},
    "get_market": {"key"},
    "get_sector": {"key", "limit"},
    "get_industry": {"key", "limit"},
    "screen": {"filters", "sort_by", "sort_desc", "limit", "offset"},
}
ALLOWED_TOOLS = frozenset(_TOOL_KEYS)


def _now():
    return datetime.now(timezone.utc).isoformat()


def _timestamp(value):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return result.astimezone(timezone.utc) if result.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def _symbol(value):
    if not isinstance(value, str):
        raise ValueError("symbol_required")
    value = value.strip().upper()
    if not re.fullmatch(r"[A-Z0-9^][A-Z0-9.^=\-]{0,31}", value):
        raise ValueError("invalid_symbol")
    return value


def _screen_value(value):
    if type(value) in (int, float):
        try:
            return math.isfinite(value)
        except OverflowError:
            return False
    return (isinstance(value, str) and 1 <= len(value) <= 64
            and value == value.strip() and not any(ord(c) < 32 for c in value))


def _screen_arguments(args):
    filters = args.get("filters")
    if not isinstance(filters, list) or not 1 <= len(filters) <= 10:
        raise ValueError("screen_requires_1_to_10_filters")
    checked = []
    for condition in filters:
        if not isinstance(condition, dict) or set(condition) != {"field", "op", "value"}:
            raise ValueError("invalid_screen_filter")
        field, op, value = (condition[k] for k in ("field", "op", "value"))
        if not isinstance(field, str) or not re.fullmatch(r"[a-z][a-z0-9_.]{0,63}", field):
            raise ValueError("invalid_screen_field")
        if not isinstance(op, str) or op not in {"eq", "gt", "gte", "lt", "lte", "btwn", "is-in"}:
            raise ValueError("invalid_screen_operator")
        if field in {"region", "exchange", "sector", "industry"} and op not in {"eq", "is-in"}:
            raise ValueError("screen_category_requires_eq_or_is_in")
        if op in {"btwn", "is-in"}:
            if not isinstance(value, list) or not 1 <= len(value) <= 50 or not all(_screen_value(v) for v in value):
                raise ValueError("invalid_screen_list_value")
            if op == "btwn" and (len(value) != 2 or any(type(v) not in (int, float) for v in value) or value[0] > value[1]):
                raise ValueError("screen_between_requires_ordered_number_pair")
            value = list(value)
        elif not _screen_value(value):
            raise ValueError("invalid_screen_scalar_value")
        if op in {"gt", "gte", "lt", "lte"} and type(value) not in (int, float):
            raise ValueError("screen_comparison_requires_number")
        checked.append({"field": field, "op": op, "value": value})
    args["filters"] = checked
    if "sort_by" in args:
        value = args["sort_by"]
        if (not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9_.]{0,63}", value)
                or value in {"region", "exchange", "sector", "industry"}):
            raise ValueError("invalid_screen_sort_field")
    if "sort_desc" in args and type(args["sort_desc"]) is not bool:
        raise ValueError("invalid_screen_sort_direction")
    if "offset" in args and (type(args["offset"]) is not int or not 0 <= args["offset"] <= 9900):
        raise ValueError("invalid_screen_offset")


def validate_request(tool, arguments):
    """Only fixed public-data tools and bounded, typed arguments can cross IPC."""
    if not isinstance(tool, str) or tool not in ALLOWED_TOOLS:
        raise ValueError("tool_not_allowed")
    if not isinstance(arguments, dict) or set(arguments) - _TOOL_KEYS[tool]:
        raise ValueError("invalid_arguments")
    args = dict(arguments)
    if tool == "get_market":
        value = args.get("key", "US")
        if not isinstance(value, str) or value.strip().upper() not in MARKET_KEYS:
            raise ValueError("invalid_market_key")
        args["key"] = value.strip().upper()
    if tool in {"get_sector", "get_industry"}:
        value = args.get("key")
        if not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,95}", value.strip().lower()):
            raise ValueError("invalid_discovery_key")
        args["key"] = value.strip().lower()
        if tool == "get_sector" and args["key"] not in SECTOR_KEYS:
            raise ValueError("invalid_sector_key")
    if tool == "screen":
        _screen_arguments(args)
    if "symbol" in _TOOL_KEYS[tool]:
        args["symbol"] = _symbol(args.get("symbol"))
    if tool == "get_quotes":
        values = args.get("symbols")
        if not isinstance(values, list) or not 1 <= len(values) <= 12:
            raise ValueError("symbols_must_contain_1_to_12_entries")
        args["symbols"] = list(dict.fromkeys(_symbol(x) for x in values))
    if tool == "search":
        value = args.get("query")
        if not isinstance(value, str) or not 1 <= len(value.strip()) <= 200:
            raise ValueError("query_required_max_200_characters")
        args["query"] = value.strip()
    if "limit" in args:
        maximum = {"search": 25, "get_sec_filings": 100}.get(tool, 50)
        if type(args["limit"]) is not int or not 1 <= args["limit"] <= maximum:
            raise ValueError("invalid_limit")
    enums = {
        "methodology": {None, "gaap", "normalized"},
        "statement": {"income", "balance", "cashflow"},
        "freq": {"annual", "quarterly", "ttm"},
        "interval": {"1m", "2m", "5m", "15m", "30m", "60m", "90m", "1h", "1d", "5d", "1wk", "1mo", "3mo"},
        "period": {"1d", "5d", "1mo", "3mo", "6mo", "1y", "2y", "5y", "10y", "ytd", "max"},
    }
    for key, values in enums.items():
        if key in args and (not isinstance(args[key], (str, type(None))) or args[key] not in values):
            raise ValueError("invalid_" + key)
    if args.get("statement") == "balance" and args.get("freq") == "ttm":
        raise ValueError("balance_sheet_has_no_ttm")
    for key in ("start", "end"):
        if key in args and args[key] is not None:
            if not isinstance(args[key], str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", args[key]):
                raise ValueError("invalid_" + key)
            date.fromisoformat(args[key])
    if args.get("end") and not args.get("start"):
        raise ValueError("end_requires_start")
    if args.get("end") and args["end"] <= args["start"]:
        raise ValueError("end_must_follow_start")
    return args


def filing_directory(data, symbol, captured_at=None):
    """Normalize Yahoo directory entries. A date identifies a filing day, not an acceptance instant."""
    if not isinstance(data, dict) or data.get("symbol") != symbol or not isinstance(data.get("filings"), list):
        return []
    captured = _timestamp(captured_at) if captured_at is not None else datetime.now(timezone.utc)
    if captured is None:
        return []
    rows = []
    for record in data["filings"][:100]:
        if not isinstance(record, dict):
            continue
        form, day = record.get("type"), record.get("date")
        if not isinstance(form, str) or not re.fullmatch(r"[A-Z0-9][A-Z0-9 /-]{0,44}", form):
            continue
        if not isinstance(day, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
            continue
        try:
            if date.fromisoformat(day) > captured.date():
                continue
        except ValueError:
            continue
        listing = record.get("url")
        pattern = rf"https://finance\.yahoo\.com/sec-filing/{re.escape(symbol)}/(\d{{10}}-\d{{2}}-\d{{6}})_(\d{{1,10}})/?"
        match = re.fullmatch(pattern, listing) if isinstance(listing, str) else None
        if not match or not int(match[2]):
            continue
        accession, cik = match[1], str(int(match[2]))
        path = f"{int(cik):010d}/{accession.replace('-', '')}"
        documents = {}
        for label, url in (record["exhibits"].items() if isinstance(record.get("exhibits"), dict) else ()):
            if not isinstance(label, str) or not re.fullmatch(r"[A-Z0-9][A-Z0-9._ /-]{0,39}", label):
                continue
            m = re.fullmatch(rf"https://cdn\.yahoofinance\.com/prod/sec-filings/{path}/([A-Za-z0-9_-][A-Za-z0-9_.-]*\.html?)",
                             url, flags=re.I) if isinstance(url, str) and len(url) < 2048 else None
            if m:
                documents[label] = {"url": url, "sec_url": f"https://www.sec.gov/Archives/edgar/data/{cik}/"
                                                           f"{accession.replace('-', '')}/{m[1]}"}
        rows.append({"form": form, "filed_on": day, "accession": accession, "cik": cik, "listing_url": listing,
                     "documents": documents})
    return sorted(rows, key=lambda row: (row["filed_on"], row["accession"]), reverse=True)


def periodic_filing_leads(directory, period_end="", as_of=None):
    """Pick original-periodic-document links to read. A filename/date is a discovery hint only."""
    end = date.fromisoformat(period_end) if period_end else None
    cutoff = _timestamp(as_of) if as_of else None
    candidates = []
    for row in directory:
        form, filed = row["form"], date.fromisoformat(row["filed_on"])
        primary = row["documents"].get(form)
        if form not in {"10-Q", "10-K", "10-Q/A", "10-K/A", "20-F"} or not primary:
            continue
        if cutoff and filed >= cutoff.date():
            # Yahoo gives only a calendar day. Never assume intraday availability.
            continue
        if end and not 0 <= (filed - end).days <= 135:
            continue
        filename = primary["url"].rsplit("/", 1)[-1]
        match_hint = bool(end and re.search(r"(?<!\d)" + end.strftime("%Y%m%d") + r"(?!\d)", filename))
        lead = {k: row[k] for k in ("form", "filed_on", "accession", "cik", "listing_url")}
        lead.update(primary_document_url=primary["url"], sec_reference_url=primary["sec_url"],
                    filename_matches_period_end=match_hint)
        candidates.append((match_hint, lead))
    if end:
        if any(item[0] for item in candidates):
            candidates = [item for item in candidates if item[0]]
        candidates.sort(key=lambda item: (not item[0], item[1]["filed_on"]))
    return [row for _, row in candidates[:3]]


def safe_child_environment(source=None):
    """An allowlist deliberately excludes model, search, cloud and proxy secrets."""
    source = os.environ if source is None else source
    allowed = {"SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "PATH", "TEMP", "TMP",
               "LOCALAPPDATA", "APPDATA", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "HOME",
               "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "NUMBER_OF_PROCESSORS",
               "PROCESSOR_ARCHITECTURE", "LANG", "LC_ALL", "SSL_CERT_FILE", "SSL_CERT_DIR"}
    result = {k: v for k, v in source.items() if k.upper() in allowed and isinstance(v, str)}
    result.update(PYTHONUTF8="1", PYTHONIOENCODING="utf-8", PYTHONNOUSERSITE="1",
                  PYTHONDONTWRITEBYTECODE="1", YF_MCP_CACHE="0", YF_MCP_TRANSPORT="stdio")
    return result


def get_yahoo_mcp_status():
    """Configuration only; this check makes no connection and creates no files."""
    manifest = ENVIRONMENT / "earlywinter_mcp_install.json"
    try:
        metadata = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        metadata = {}
    if not isinstance(metadata, dict):
        metadata = {}
    valid = metadata.get("server_version") == SERVER_VERSION and metadata.get("audited_source_commit") == AUDITED_COMMIT
    configured = bool(valid and SIDECAR_PYTHON.is_file() and BRIDGE.is_file())
    reason = "" if configured else "pinned_sidecar_not_installed"
    cert_path = ("Lib/site-packages/certifi/cacert.pem" if os.name == "nt"
                 else "lib/python*/site-packages/certifi/cacert.pem")
    if configured and not any(path.is_file() for path in ENVIRONMENT.glob(cert_path)):
        reason = "missing_yahoo_tls_ca_bundle"
    available = not reason
    return {"available": available, "configured": available, "provider": PROVIDER,
            "server_version": SERVER_VERSION, "transport": "stdio", "isolated_environment": True,
            "status": "configured" if available else "unavailable", "live_connectivity_checked": False,
            "setup_command": "python scripts/setup_yahoo_mcp.py",
            "reason": reason}


class _ProcessFailure(RuntimeError):
    pass


def _kill_process_tree(process):
    if process.poll() is not None:
        return
    if os.name == "nt":
        taskkill = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32/taskkill.exe"
        try:
            result = subprocess.run([str(taskkill), "/PID", str(process.pid), "/T", "/F"],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5,
                                    env=safe_child_environment(), creationflags=subprocess.CREATE_NO_WINDOW)
            if result.returncode != 0 and process.poll() is None:
                process.kill()
        except (OSError, subprocess.TimeoutExpired):
            process.kill()
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def _bounded_process(command, payload, *, timeout_seconds, max_output_bytes=MAX_OUTPUT_BYTES):
    """Bound actual pipe reads, time and process lifetime; discard all child logs."""
    if len(payload) > MAX_REQUEST_BYTES:
        raise _ProcessFailure("request_too_large")
    options = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True}
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, cwd=ROOT, env=safe_child_environment(),
                               shell=False, **options)
    output = bytearray()
    overflow = threading.Event()

    def read_output():
        while chunk := process.stdout.read(8192):
            if len(output) + len(chunk) > max_output_bytes:
                overflow.set()
                return
            output.extend(chunk)

    reader = threading.Thread(target=read_output, daemon=True)
    reader.start()
    def write_input():
        try:
            process.stdin.write(payload)
            process.stdin.close()
        except (OSError, ValueError):
            pass
    writer = threading.Thread(target=write_input, daemon=True)
    writer.start()
    try:
        deadline = time.monotonic() + timeout_seconds
        while process.poll() is None:
            if overflow.is_set():
                raise _ProcessFailure("output_limit_exceeded")
            if time.monotonic() >= deadline:
                raise _ProcessFailure("timeout")
            time.sleep(0.03)
        reader.join(timeout=2)
        if reader.is_alive():
            raise _ProcessFailure("pipe_did_not_close")
        if overflow.is_set():
            raise _ProcessFailure("output_limit_exceeded")
        if process.returncode != 0:
            raise _ProcessFailure("bridge_process_failed")
        return bytes(output)
    finally:
        _kill_process_tree(process)
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
        reader.join(timeout=2)
        writer.join(timeout=2)
        if not reader.is_alive():
            process.stdout.close()
        if not process.stdin.closed:
            process.stdin.close()


def _source_url(tool, arguments):
    if tool == "get_sector":
        return "https://finance.yahoo.com/sectors/" + quote(arguments["key"], safe="") + "/"
    if tool == "get_industry":
        return "https://finance.yahoo.com/sectors/"
    if tool == "get_market":
        return "https://finance.yahoo.com/markets/"
    if tool == "screen":
        return "https://finance.yahoo.com/research-hub/screener/"
    if arguments.get("symbol"):
        base = "https://finance.yahoo.com/quote/" + quote(arguments["symbol"], safe="") + "/"
        suffix = {"get_news": "news/", "get_estimates": "analysis/", "get_financials": "financials/", "get_sec_filings": "sec-filings/",
                  "get_fund_data": "holdings/", "get_history": "history/"}.get(tool, "")
        return base + suffix
    return "https://finance.yahoo.com/"


class YahooFinanceMCP:
    def __init__(self, cache_dir=None, *, timeout_seconds=60):
        self.cache_dir = Path(cache_dir) if cache_dir is not None else DEFAULT_CACHE
        self.timeout_seconds = min(120.0, max(5.0, float(timeout_seconds)))

    @property
    def available(self):
        return get_yahoo_mcp_status()["available"]

    def call(self, tool, arguments):
        base = {"status": "error", "data": None, "tool": tool, "arguments": {},
                "captured_at": _now(), "provider": PROVIDER, "server_version": SERVER_VERSION,
                "transport": "stdio", "source_url": "https://finance.yahoo.com/", "diagnostics": {},
                "point_in_time_history": False, "observation_type": "current_provider_snapshot"}
        try:
            args = validate_request(tool, arguments)
        except (ValueError, TypeError) as exc:
            base["diagnostics"] = {"code": "invalid_request", "reason": str(exc)}
            return base
        base.update(arguments=args, source_url=_source_url(tool, args))
        configuration = get_yahoo_mcp_status()
        if not configuration["available"]:
            return {**base, "status": "unavailable", "diagnostics": {"code": configuration["reason"]}}
        try:
            payload = json.dumps({"tool": tool, "arguments": args, "timeout_seconds": max(3, self.timeout_seconds - 3)}).encode("utf-8")
            raw = _bounded_process([str(SIDECAR_PYTHON), "-I", str(BRIDGE)], payload,
                                   timeout_seconds=self.timeout_seconds)
            result = json.loads(raw)
            if not isinstance(result, dict) or result.get("status") not in {"ok", "error"}:
                raise _ProcessFailure("invalid_bridge_response")
            if result.get("server_version") != SERVER_VERSION:
                raise _ProcessFailure("server_version_mismatch")
            if result.get("status") == "ok" and result.get("mcp_handshake_verified") is not True:
                raise _ProcessFailure("mcp_handshake_unverified")
            captured = _timestamp(result.get("captured_at"))
            if captured is None or captured > datetime.now(timezone.utc):
                raise _ProcessFailure("invalid_capture_timestamp")
            base.update({k: result[k] for k in ("status", "data", "captured_at", "diagnostics") if k in result})
            if tool == "get_sec_filings" and base["status"] == "ok":
                rows = filing_directory(base["data"], args["symbol"], base["captured_at"])
                base["data"] = {"symbol": args["symbol"], "count": len(rows), "filings": rows}
                base["observation_type"] = "provider_filing_directory"
                if not rows:
                    base.update(status="unavailable", data=None, diagnostics={"code": "no_dated_filing_entries"})
            base["diagnostics"]["protocol_version"] = result.get("protocol_version")
            base["diagnostics"]["mcp_handshake_verified"] = bool(result.get("mcp_handshake_verified"))
            # Persist observations with their acquisition date; never re-label them as historical availability.
            try:
                encoded = json.dumps(base, ensure_ascii=False, sort_keys=True, allow_nan=False)
                folder = self.cache_dir / "receipts"
                folder.mkdir(parents=True, exist_ok=True)
                identity = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
                (folder / (identity + ".json")).write_text(encoded, encoding="utf-8")
            except (OSError, ValueError):
                base["diagnostics"]["receipt_persisted"] = False
            else:
                base["diagnostics"]["receipt_persisted"] = True
            return base
        except (OSError, ValueError, _ProcessFailure) as exc:
            code = str(exc) if isinstance(exc, _ProcessFailure) else "bridge_unavailable"
            return {**base, "captured_at": _now(), "diagnostics": {"code": code}}


def _retain_first_acquisition(source, cache_dir):
    """Unchanged content keeps its first snapshot, avoiding false new-evidence triggers."""
    if cache_dir is None:
        return source
    folder = Path(cache_dir) / "news"
    path = folder / (source["id"] + ".json")
    try:
        existing = json.loads(path.read_text(encoding="utf-8"))
        moment = _timestamp(existing.get("captured_at"))
        if (existing.get("id") == source["id"] and existing.get("text") == source["text"]
                and existing.get("url") == source["url"] and moment is not None
                and moment <= _timestamp(source["captured_at"])):
            return existing
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    try:
        folder.mkdir(parents=True, exist_ok=True)
        # An exclusive create makes concurrent acquisitions converge on the first writer.
        with path.open("x", encoding="utf-8") as handle:
            json.dump(source, handle, ensure_ascii=False, sort_keys=True)
    except FileExistsError:
        # Another caller may have won after our first read. Return its immutable
        # snapshot when complete, so simultaneous refreshes use the same capture.
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
            moment = _timestamp(existing.get("captured_at"))
            if (existing.get("id") == source["id"] and existing.get("text") == source["text"]
                    and existing.get("url") == source["url"] and moment is not None
                    and moment <= _timestamp(source["captured_at"])):
                return existing
        except (OSError, ValueError, TypeError, AttributeError):
            pass
    except OSError:
        pass
    return source


def fetch_yahoo_news(symbol, *, limit=5, client=None):
    client = client if client is not None else YahooFinanceMCP()
    result = client.call("get_news", {"symbol": symbol, "limit": limit})
    if result.get("status") != "ok":
        return {"status": result.get("status", "error"), "sources": [], "diagnostics": result.get("diagnostics", {})}
    captured = _timestamp(result.get("captured_at"))
    data = result.get("data")
    if captured is None or not isinstance(data, dict) or not isinstance(data.get("articles"), list):
        return {"status": "error", "sources": [], "diagnostics": {"code": "malformed_news_result"}}
    sources, excluded, seen = [], 0, set()
    for article in data["articles"][:limit]:
        if not isinstance(article, dict):
            excluded += 1
            continue
        title = str(article.get("title") or "").strip()[:1000]
        try:
            parsed = urlsplit(str(article.get("url") or ""))
        except ValueError:
            excluded += 1
            continue
        if not title or parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username or parsed.password:
            excluded += 1
            continue
        url = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, parsed.query, ""))
        published = _timestamp(article.get("published"))
        if published is not None and published > captured:
            excluded += 1
            continue
        summary = str(article.get("summary") or "").strip()[:8000]
        text = title + ("\n" + summary if summary else "")
        original_published = published.isoformat() if published else None
        identity = hashlib.sha256(json.dumps([url, original_published, text], ensure_ascii=False).encode("utf-8")).hexdigest()
        if identity in seen:
            continue
        seen.add(identity)
        acquired = captured.isoformat()
        source = {"id": "YF_" + identity, "title": title, "url": url, "text": text,
                  "publisher": str(article.get("publisher") or "Yahoo Finance")[:300],
                  "published_at": original_published or acquired, "original_published_at": original_published,
                  "publication_status": "known" if published else "unknown",
                  "available_at": acquired, "captured_at": acquired, "retrieved_at": acquired,
                  "kind": "news" if published else "news_summary", "scope": "unknown", "sectors": [],
                  "entities": [_symbol(symbol)], "origin_id": url, "provenance_status": "attributed_summary",
                  "provenance": {"kind": "attributed_summary", "provider": PROVIDER, "tool": "get_news",
                                 "server_version": SERVER_VERSION, "transport": "stdio", "full_text_retrieved": False,
                                 "entities_basis": "queried_symbol_not_verified_article_mentions",
                                 "upstream_news_source": data.get("source", "unknown")},
                  "reconstruction": False}
        sources.append(_retain_first_acquisition(source, getattr(client, "cache_dir", None)))
    return {"status": "ok" if sources else "empty", "sources": sources,
            "diagnostics": {**result.get("diagnostics", {}), "provider": PROVIDER, "returned": len(sources),
                            "excluded": excluded, "captured_at": captured.isoformat(),
                            "content_type": "attributed_summary", "point_in_time_history": False}}
