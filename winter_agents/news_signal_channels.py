"""Observe the installed public source catalog for Winter's daily proposal workflow."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from io import BytesIO
import json
import re

import requests
from early_winter_news.feeds import Source, FeedFetchError, fetch_source, load_sources
from early_winter_news.news_store import NewsStore
from early_winter_news.source_health import record_collection, usable_text_count, safe_collection_error

from . import a1, vibe_news, vibe_news_versions as versions
from .investment_research import CIK_BY_SYMBOL

SEC = {"sec_" + symbol.lower(): (symbol, cik) for symbol, cik in CIK_BY_SYMBOL.items()}
BLS = {"bls_cpi": ("CUUR0000SA0", "美國城市消費者物價指數（未季調）", "1982–84 = 100"),
       "bls_employment": ("CES0000000001", "美國非農就業總人數（季調）", "千人")}
COSTCO_RSS = "https://investor.costco.com/rss/pressrelease.aspx"
ATTACHMENTS = "https://s201.q4cdn.com/287523651/files/doc_news/"
MONTHS = "January February March April May June July August September October November December".split()
SALES_TITLE = re.compile(r"Costco Wholesale Corporation Reports (" + "|".join(MONTHS) + r") Sales Results")
PUBLICATION_WINDOW = 30


def catalog():
    sources = load_sources(a1.ENGINE / "modules/news/config/news_sources.json")
    sources.append(Source("costco_ir", "Costco Investor Relations", COSTCO_RSS, "company", "us"))
    for key, (symbol, cik) in SEC.items():
        sources.append(Source(key, f"SEC EDGAR · {symbol}", f"https://data.sec.gov/submissions/CIK{cik:010}.json",
                              "official", "us", "sec_submissions"))
    return sources


def _bounded_get(session, url, limit):
    with session.get(url, timeout=(4, 8), stream=True, allow_redirects=False,
                     headers={"User-Agent": "Winter Local Research (public issuer news)"}) as response:
        if response.status_code != 200:
            raise FeedFetchError(f"HTTP {response.status_code}")
        chunks = bytearray()
        for block in response.iter_content(65536):
            chunks.extend(block)
            if len(chunks) > limit:
                raise FeedFetchError("Public source exceeded byte limit")
        return bytes(chunks)


def _sec_financials(rows, symbol, cik, session, now, notices):
    from early_winter import filing_financials as financials
    filings = financials._filings(rows, cik, now)
    fresh = [r for r in filings.values() if now - timedelta(hours=72) <= vibe_news._stamp(r["accepted_at"]) <= now]
    if not fresh:
        return

    def get(url):
        financials._pace_request()
        try:
            return json.loads(_bounded_get(session, url, 12 * 1024 * 1024))
        except FeedFetchError as exc:
            if "byte limit" in str(exc):
                raise ValueError("document_size_limit") from exc
            if str(exc) == "HTTP 404":
                raise ValueError("http_404") from exc
            raise

    by_accession = {item["external_id"]: item for item in notices}
    facts = financials._load_facts(get, cik, ["revenue"], max(fresh, key=lambda r:r["accepted_at"]), filings)
    for filing in fresh:
        docs, _ = financials._extract(facts, filings, symbol, ["revenue"], filing)
        for doc in docs:
            data = doc["data"]
            quarter = data["periods"].get("quarter")
            change = data["yoy"].get("quarter")
            prior = data["periods"].get("prior_year_quarter")
            if not quarter or not prior or not change or change.get("unit") != "%" or doc["url"] != filing["url"]:
                continue
            current_sources = [s for s in quarter["sources"] if s["accession"] == filing["accession"]
                               and s["end"] == filing["end"]]
            # An amendment can change an exhibit without providing new current-quarter figures.
            # A change of consolidated accounting concept cannot establish comparable revenue here.
            tags = {s["tag"] for s in quarter["sources"] + prior["sources"]}
            if len(current_sources) != 1 or len(tags) != 1 or min(quarter["value"], prior["value"]) <= 0:
                continue
            source = current_sources[0]
            entries = facts["facts"]["us-gaap"][source["tag"]]["units"]["USD"]
            periods = {(x.get("fy"), x.get("fp")) for x in entries if x.get("accn") == filing["accession"]
                       and x.get("form") == filing["form"] and x.get("filed") == filing["filed"]
                       and x.get("val") == source["value"] and x.get("end") == filing["end"]
                       and x.get("start") == source.get("start")}
            if len(periods) != 1:
                continue
            year, quarter_code = periods.pop()
            label = "Q4" if quarter_code == "FY" and filing["form"].startswith("10-K") else quarter_code
            if type(year) is not int or label not in ("Q1", "Q2", "Q3", "Q4"):
                continue
            ticket = by_accession[filing["accession"]]
            amount = format(Decimal(str(quarter["value"])) / Decimal(10**9), "f")
            old = format(Decimal(str(prior["value"])) / Decimal(10**9), "f")
            change_pct = 100 * (Decimal(amount) / Decimal(old) - 1)
            direction = "up" if change_pct >= 0 else "down"
            ticket.update(title=f"{symbol} FY{year} {label} results · SEC {filing['form']} · {filing['accession']}",
                          summary=f"Quarterly revenue was ${amount} billion, {direction} {abs(change_pct):.8f}% year over year, "
                                  f"versus ${old} billion a year earlier. The quarters ended {quarter['end']} and {prior['end']}.",
                          content_scope="sec_filing_financials")


def _sec(source, session, now):
    from early_winter.filing_financials import _pace_request
    symbol, cik = SEC[source.id]
    _pace_request()
    data = json.loads(_bounded_get(session, source.url, 4 * 1024 * 1024))
    if int(data["cik"]) != cik or symbol not in data["tickers"]:
        raise FeedFetchError("SEC issuer identity mismatch")
    rows = data["filings"]["recent"]
    fields = ("accessionNumber", "form", "acceptanceDateTime", "primaryDocument")
    if len({len(rows[k]) for k in fields}) != 1:
        raise FeedFetchError("SEC submission columns are incomplete")
    result = []
    for accession, form, stamp, doc in zip(*(rows[k] for k in fields)):
        if form not in {"8-K", "8-K/A", "10-Q", "10-Q/A", "10-K", "10-K/A"}:
            continue
        if (not re.fullmatch(r"[0-9]{10}-[0-9]{2}-[0-9]{6}", accession)
                or not re.fullmatch(r"[A-Za-z0-9_.-]+\.htm[l]?", doc, flags=re.I)):
            continue
        row_url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{doc}"
        result.append(dict(source_id=source.id, source_name=source.name, source_kind=source.kind, region="us",
                           title=f"{symbol} · SEC {form} · {accession}", url=row_url, published_at=stamp,
                           summary="", content="", content_scope="filing_notice", external_id=accession))
    details = {}
    try:
        _sec_financials(rows, symbol, cik, session, now, result)
    except (OSError, KeyError, TypeError, IndexError, ValueError, requests.RequestException, FeedFetchError) as exc:
        details["detail_error"] = safe_collection_error(exc) or type(exc).__name__
    return result, details


def _costco_detail(item, session, now):
    title = item["title"]
    match = SALES_TITLE.fullmatch(title)
    if not match:
        return
    pub = vibe_news._stamp(item["published_at"])
    if not now - timedelta(days=PUBLICATION_WINDOW) <= pub <= now:
        return
    slug = title.replace(" ", "-")
    path = f"/news/news-details/{pub.year}/{slug}/default.aspx"
    if item["url"] != "https://investor.costco.com" + path:
        return
    doc_url = ATTACHMENTS + f"{slug}-{pub.year}.pdf"
    from pypdf import PdfReader
    raw = _bounded_get(session, doc_url, 2 * 1024 * 1024)
    if not raw.startswith(b"%PDF-"):
        raise FeedFetchError("Costco public attachment was not a PDF")
    reader = PdfReader(BytesIO(raw))
    first_page = " ".join((reader.pages[0].extract_text() or "").split())
    lead = re.match(r"^NEWS RELEASE\s+" + re.escape(title) + r"\s+" +
                    re.escape(pub.date().isoformat()) + r"\b", first_page, re.I)
    if not lead:
        raise FeedFetchError("Costco public attachment title or date differs")
    sentence = re.search(r"\btoday reported net sales of \$[\d.]+ billion for the retail month of " +
                         re.escape(match[1]) + r",[^;]{0,170}?\blast year\b", first_page[lead.end():], re.I)
    if not sentence:
        raise FeedFetchError("Monthly sales statement missing from issuer attachment")
    item.update(summary="Costco " + sentence[0] + ".", content_scope="issuer_pdf_excerpt",
                supporting_url=doc_url, supporting_sha256=sha256(raw).hexdigest())


def _bls_reference(source, session, now):
    series_id, name, unit = BLS[source.id]
    url = "https://api.bls.gov/publicAPI/v1/timeseries/data/" + series_id
    body = json.loads(_bounded_get(session, url, 512 * 1024))
    series = body.get("Results", {}).get("series", [])
    if (body.get("status") != "REQUEST_SUCCEEDED" or len(series) != 1 or series[0].get("seriesID") != series_id):
        raise FeedFetchError("BLS series identity mismatch")
    periods = []
    for row in series[0].get("data", []):
        if not re.fullmatch(r"[0-9]{4}", row.get("year", "")) or not re.fullmatch(r"M(0[1-9]|1[0-2])", row.get("period", "")):
            continue
        period = row["year"] + "-" + row["period"][1:]
        if period <= now.strftime("%Y-%m"):
            periods.append((period, row.get("value")))
    if not periods:
        raise FeedFetchError("No dated BLS observations")
    period, value = max(periods, key=lambda p:p[0])
    try:
        num = Decimal(value)
        if not num.is_finite() or num <= 0:
            raise ValueError()
    except (ValueError, TypeError, InvalidOperation) as exc:
        raise FeedFetchError("Invalid BLS series observation") from exc
    return dict(series_id=series_id, title=name, period=period, value=str(num), unit=unit, url=url, release_at=None)


def _save_reference(store, reference, observed):
    # These are dated statistical periods. BLS does not supply a release timestamp
    # in the series response, so reference rows never enter the tradeable news store.
    with store.connection:
        store.connection.execute("""CREATE TABLE IF NOT EXISTS winter_auto_macro_observations (
            series_id TEXT NOT NULL, period TEXT NOT NULL, value TEXT NOT NULL, url TEXT NOT NULL,
            first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, PRIMARY KEY(series_id,period,value))""")
        identity = tuple(reference[k] for k in ("series_id","period","value"))
        if store.connection.execute("""SELECT 1 FROM sqlite_master WHERE type='table'
                                   AND name='daily_news_expired_macro'""").fetchone():
            if store.connection.execute("SELECT 1 FROM daily_news_expired_macro WHERE identity_hash=?",
                                        (vibe_news._digest(list(identity)),)).fetchone():
                return dict(status="expired_observation",observed_at=observed,release_at=None)
        store.connection.execute("""INSERT INTO winter_auto_macro_observations VALUES(?,?,?,?,?,?)
            ON CONFLICT(series_id,period,value) DO UPDATE SET last_seen=max(last_seen,excluded.last_seen)""",
            (*identity, reference["url"], observed, observed))
        first = store.connection.execute("""SELECT first_seen FROM winter_auto_macro_observations
            WHERE series_id=? AND period=? AND value=?""", identity).fetchone()[0]
    return dict(reference, observed_at=observed, first_observed_at=first)


def _fetch(source, now, timeout):
    with requests.Session() as session:
        session.trust_env = False
        if source.id in SEC:
            return _sec(source, session, now)
        # FINRA's published RSS uses HTTP; the accepted article references must still be
        # HTTPS links on finra.org. These regulatory headlines cannot trigger issuer rules.
        try:
            batch = fetch_source(source, timeout=timeout, session=session)
        except FeedFetchError as exc:
            if source.id not in BLS:
                raise
            return [], {"release_error": str(exc)[:160], "reference": _bls_reference(source, session, now)}
        details = dict(getattr(batch, "diagnostics", {}))
        rows = [x.to_dict() if hasattr(x, "to_dict") else dict(x) for x in batch]
        if source.id == "costco_ir":
            for row in rows:
                try:
                    _costco_detail(row, session, now)
                except Exception as exc:
                    details["detail_error"] = safe_collection_error(exc) or type(exc).__name__
        return rows, details


def _prepare(rows, source, now, days, limit):
    valid, undated, outside, untrusted = {}, 0, 0, 0
    for raw in rows:
        try:
            stamp = vibe_news._stamp(raw.get("published_at"), end=True)
        except (ValueError, TypeError):
            undated += 1
            continue
        if not now - timedelta(days=days) <= stamp <= now:
            outside += 1
            continue
        try:
            if raw.get("source_id") != source.id:
                raise ValueError()
            projection = versions._project(raw)
            if not projection:
                raise ValueError()
            url = projection["url"]
        except (ValueError, TypeError):
            untrusted += 1
            continue
        if url not in valid or valid[url][0] < stamp:
            valid[url] = (stamp, raw)
    latest = sorted(valid.values(), key=lambda pair: (pair[0], pair[1]["url"]), reverse=True)
    return [raw for _, raw in latest[:limit]], dict(undated=undated, outside_window=outside,
        unattributed=untrusted, limited=max(0, len(latest)-limit), matched=len(latest))


def _settings(store):
    tables = {r[0] for r in store.connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    schedules = {}
    if "collection_schedules" in tables:
        schedules = {r["source_id"]: dict(r) for r in store.connection.execute(
            "SELECT source_id,enabled,options_json,interval_minutes,last_run_at FROM collection_schedules")}
    last_ok = {}
    if "collection_runs" in tables:
        last_ok = dict(store.connection.execute("""SELECT source_id,max(run_at) FROM collection_runs
               WHERE status IN ('ok','partial') AND selected>0 GROUP BY source_id"""))
    return schedules, last_ok


def refresh(*, path=None, fetch=None, sources=None, now=None):
    """Collect public observations; POST/delivery integrations stay in their existing services."""
    started = now or datetime.now(timezone.utc)
    path = path or a1.ENGINE / "modules/news/data/news.sqlite3"
    sources = catalog() if sources is None else sources
    result = dict(checked_at=started.isoformat(), sources=[], added=0, updated=0, duplicates=0,
                  window_days=PUBLICATION_WINDOW,
                  separate_channels=["Investat", "Telegram", "SEC configured-universe service"])
    urls = set()
    with NewsStore(path) as store, ThreadPoolExecutor(max_workers=6) as pool:
        schedules, last_ok = _settings(store)
        jobs = []
        for source in sources:
            scheduled = schedules.get(source.id, {})
            options = json.loads(scheduled.get("options_json", "{}"))
            row = dict(id=source.id, name=source.name, kind=source.kind, url=source.url, returned=0,
                       eligible=0, added=0, updated=0, duplicates=0, last_success=last_ok.get(source.id))
            if source.id in {"finra_news", "finra_notices"}:
                row["transport_note"] = "HTTP RSS；僅收錄 FINRA 官方 HTTPS 原文連結，供監管動態觀察。"
            result["sources"].append(row)
            if not scheduled.get("enabled", source.enabled):
                row.update(status="disabled", reason="disabled_in_source_settings")
                continue
            # Respect time already collected by the owner's independent source worker.
            # An auto rerun on the same day can still retry any source which failed.
            last = scheduled.get("last_run_at")
            if last and vibe_news._stamp(last) + timedelta(minutes=scheduled["interval_minutes"]) > started:
                row.update(status="scheduled_separately", reason="existing_collection_interval")
                continue
            if source.id not in versions.HOSTS:
                row.update(status="unavailable", reason="source_has_no_verified_public_origin")
                continue
            limit = int(options.get("limit_per_source", 15 if source.kind=="company" else 6))
            days = int(options.get("max_age_days", PUBLICATION_WINDOW)) or 3650
            timeout = min(float(options.get("timeout", 6)), 12)
            jobs.append((source, row, limit, days, pool.submit(fetch or _fetch, source, started, timeout)))
        for source, row, limit, days, job in jobs:
            try:
                batch, details = job.result()
                selected, inspected = _prepare(batch, source, started, days, limit)
                if selected:
                    with store.connection:
                        observed = now or datetime.now(timezone.utc)
                        versions.capture(store.connection, selected, observed)
                        counts = store.ingest(selected, queue_notifications=False)
                    urls.update(x["url"] for x in selected)
                else:
                    counts = {"added": 0, "updated": 0, "duplicates": 0}
                row.update(**inspected, returned=len(batch), eligible=len(selected), **counts)
                status = "ok" if selected else "empty"
                if selected and (details.get("detail_error") or details.get("upstream_limited")):
                    status = "partial"
                row["status"] = status
                row["usable_text"] = usable_text_count(selected)
                if details.get("upstream_limited"):
                    row["upstream_limited"] = details["upstream_limited"]
                    row["reason"] = "upstream_results_capped"
                if details.get("detail_error"):
                    row["reason"] = "issuer_attachment_unavailable: " + details["detail_error"]
                elif not selected:
                    if not batch:
                        row["reason"] = "empty_source_response"
                    elif inspected["outside_window"] == len(batch):
                        row["reason"] = "no_entries_in_window"
                    elif inspected["undated"] == len(batch):
                        row["reason"] = "no_verified_publication_dates"
                    else:
                        row["reason"] = "no_eligible_dated_public_entries"
                if selected:
                    row["last_success"] = started.isoformat()
                if details.get("reference"):
                    observed = (now or datetime.now(timezone.utc)).isoformat()
                    row.update(status="reference_only", release_error=details["release_error"],
                               reason="release_feed_unavailable", last_success=observed,
                               reference=_save_reference(store, details["reference"], observed))
                for key in counts:
                    result[key] += counts[key]
            except Exception as exc:
                reason = str(exc) if isinstance(exc, FeedFetchError) else type(exc).__name__
                row.update(status="unavailable", reason=reason[:160])
            status = row["status"]
            record_collection(store, dict(row, fetched=row["returned"], selected=row["eligible"],
                older_skipped=row.get("outside_window",0), error=row.get("reason") if status in {"unavailable","partial"} else None,
                status={"unavailable":"error","reference_only":"partial"}.get(status,status)), run_at=started)
    result.update(unique_urls=len(urls), completed_at=(now or datetime.now(timezone.utc)).isoformat())
    return result
