"""Dated consolidated US GAAP financials from SEC EDGAR for Winter research.

Adapts the concept selection, comparable quarter and margin calculations of
Jakeschincariol/day-trader-skill, trader-analyst/facts.py at
3d0f4ef6986f4984b7c6bd46f7ff4f87744c3abd. See trader_analyst_LICENSE.txt.
Winter adds accession/acceptance validation, source-level arithmetic, exact fiscal
boundaries, cash flows and balance-sheet facts. Results never select an investment.
"""
from __future__ import annotations

from bisect import bisect_left
from datetime import date, datetime, timedelta, timezone
import json
import math
import re
from threading import Lock
import time

from .investment_primary_sources import (
    FILENAME, SEC_ERRORS, SEC_HOSTS, SEC_TICKERS_URL, _Reader, _reason,
    _timestamp, normalize_symbol, sec_user_agent,
)


CONCEPTS = {
    "revenue": ("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues",
                "RevenuesNetOfInterestExpense", "SalesRevenueNet",
                "RevenueFromContractWithCustomerIncludingAssessedTax"),
    "cost_of_revenue": ("CostOfGoodsAndServicesSold", "CostOfRevenue"),
    "gross_profit": ("GrossProfit",),
    "operating_income": ("OperatingIncomeLoss",),
    "net_income": ("NetIncomeLoss", "ProfitLoss"),
    "diluted_eps": ("EarningsPerShareDiluted", "EarningsPerShareBasicAndDiluted"),
    "operating_cash_flow": ("NetCashProvidedByUsedInOperatingActivities",),
    "receivables": ("AccountsReceivableNetCurrent",),
    "inventory": ("InventoryNet",),
}
MARGINS = {"gross_margin": "gross_profit", "operating_margin": "operating_income",
           "net_margin": "net_income"}
INSTANTS = {"inventory", "receivables"}
DEFAULT_METRICS = ("revenue", "operating_income", "operating_margin", "operating_cash_flow")
FILING_METRICS = tuple(k for k in CONCEPTS if k != "cost_of_revenue") + tuple(MARGINS)
SOURCE = "SEC EDGAR · companyfacts"
ONE_DAY = timedelta(days=1)
_SEC_GATE = Lock()
_next_sec_request = 0.0


def _pace_request():
    # Concurrent A1 runs in this process share EDGAR's request budget.
    global _next_sec_request
    with _SEC_GATE:
        now = time.monotonic()
        slot = max(now, _next_sec_request)
        _next_sec_request = slot + 0.22
    if slot > now:
        time.sleep(slot - now)


def _filings(columns, cik, cutoff):
    """Only a known accession with an exact eligible acceptance timestamp can supply values."""
    result = {}
    fields = ("accessionNumber", "form", "filingDate", "acceptanceDateTime", "reportDate", "primaryDocument")
    for accession, form, filed, accepted, end, document in zip(*(columns.get(key, []) for key in fields)):
        if form not in {"10-Q", "10-K", "10-Q/A", "10-K/A"}:
            continue
        if not re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession) or not FILENAME.fullmatch(document):
            continue
        try:
            stamp = _timestamp(accepted)
            if "T" not in accepted or stamp > cutoff or date.fromisoformat(end) > date.fromisoformat(filed):
                continue
        except (ValueError, TypeError):
            continue
        url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{document}"
        result[accession] = dict(accession=accession, form=form, filed=filed, accepted_at=stamp.isoformat(),
                                 end=end, url=url)
    return result


def _later_earnings_notice(columns, cik, cutoff, anchor):
    """Do not silently present stale quarterly facts after an eligible earnings 8-K."""
    fields = ("form", "items", "acceptanceDateTime", "accessionNumber", "primaryDocument")
    candidates = []
    for form, items, accepted, accession, file in zip(*(columns.get(k, []) for k in fields)):
        if (form != "8-K" or "2.02" not in re.split(r"[,;\s]+", str(items))
                or not re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession) or not FILENAME.fullmatch(file)):
            continue
        try:
            stamp = _timestamp(accepted)
        except (ValueError, TypeError):
            continue
        if "T" in accepted and _timestamp(anchor["accepted_at"]) < stamp <= cutoff:
            url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{file}"
            candidates.append((stamp, url))
    if candidates:
        stamp, url = max(candidates)
        return f"A later earnings 8-K (Item 2.02) was accepted {stamp.isoformat()}. Read the original release: {url}"
    return None


def _boundaries(filings, anchor):
    """Use adjacent issuer report dates, including 52/53-week calendars."""
    report_ends = sorted({row["end"] for row in filings.values()})
    annual_ends = sorted({row["end"] for row in filings.values() if row["form"].startswith("10-K")})
    end = date.fromisoformat(anchor)
    def previous_start(ends, max_days):
        index = bisect_left(ends, anchor)
        if index:
            prior = date.fromisoformat(ends[index - 1])
            if 70 <= (end - prior).days <= max_days:
                return (prior + ONE_DAY).isoformat()
        return None
    return previous_start(report_ends, 110), previous_start(annual_ends, 380)


def _source_index(companyfacts, filings, needed):
    """A conflict within one filing is ambiguous, not a choice between values."""
    gaap = companyfacts.get("facts", {}).get("us-gaap", {})
    by_tag = {}
    for metric in needed:
        unit = "USD/shares" if metric == "diluted_eps" else "USD"
        for tag in CONCEPTS[metric]:
            periods = {}
            for item in gaap.get(tag, {}).get("units", {}).get(unit, []):
                filing = filings.get(item.get("accn"))
                value = item.get("val")
                if (filing is None or item.get("form") != filing["form"] or item.get("filed") != filing["filed"]
                        or type(value) not in (int, float) or not math.isfinite(value)):
                    continue
                end = item.get("end")
                start = item.get("start")
                if not isinstance(end, str) or end > filing["end"] or (start is not None and not isinstance(start, str)):
                    continue
                key = (start, end)
                stamp = filing["accepted_at"]
                if key in periods and periods[key][0] > stamp:
                    continue
                if key in periods and periods[key][0] == stamp:
                    prior = periods[key][1]
                    if prior is None or prior["value"] != value:
                        periods[key] = (stamp, None)
                    continue
                source = {k: filing[k] for k in ("accession", "accepted_at", "url", "form")}
                source.update(tag=tag, end=end, value=value, unit=unit, filed_on=filing["filed"])
                if start is not None:
                    source["start"] = start
                periods[key] = (stamp, source)
            by_tag[tag] = {period: pair[1] for period, pair in periods.items()}
    return by_tag


def _observation(start, end, value, sources, formula=None):
    result = dict(end=end, value=value, basis="derived" if formula else "filed", sources=sources)
    if start:
        result["start"] = start
    if formula:
        result["formula"] = formula
    return result


def _fact(index, metric, start, end, year_start=None):
    for tag in CONCEPTS[metric]:
        periods = index.get(tag, {})
        if (start, end) in periods:
            raw = periods[start, end]
            if raw is None:
                return None
            return _observation(start, end, raw["value"], [raw])
    if metric == "diluted_eps" or not start or not year_start or start <= year_start:
        return None
    # Only additive flows are subtractable. Every input must have identical
    # units, XBRL concept and fiscal start; the periods must adjoin exactly.
    previous_end = (date.fromisoformat(start) - ONE_DAY).isoformat()
    for tag in CONCEPTS[metric]:
        periods = index.get(tag, {})
        current, previous = periods.get((year_start, end)), periods.get((year_start, previous_end))
        if current and previous:
            a, b = current["value"], previous["value"]
            return _observation(start, end, a - b, [current, previous], f"{a} - {b}")
    return None


def _calculate(index, metric, start, end, year_start=None):
    if metric in MARGINS:
        profit = _calculate(index, MARGINS[metric], start, end, year_start)
        sales = _fact(index, "revenue", start, end, year_start)
        if profit and sales and sales["value"] != 0:
            a, b = profit["value"], sales["value"]
            return _observation(start, end, round(100 * a / b, 4), profit["sources"] + sales["sources"],
                                f"100 * ({profit.get('formula', a)}) / ({sales.get('formula', b)})")
        return None
    value = _fact(index, metric, start, end, year_start)
    if value or metric != "gross_profit":
        return value
    sales = _fact(index, "revenue", start, end, year_start)
    cost = _fact(index, "cost_of_revenue", start, end, year_start)
    if sales and cost:
        a, b = sales["value"], cost["value"]
        return _observation(start, end, a - b, sales["sources"] + cost["sources"],
                            f"({sales.get('formula', a)}) - ({cost.get('formula', b)})")
    return None


def _comparison(now, prior, is_margin):
    if (now["end"] == prior["end"] or
            abs((date.fromisoformat(now["end"]) - date.fromisoformat(prior["end"])).days - 365) > 10):
        return None
    if "start" in now and "start" in prior:
        if abs((date.fromisoformat(now["start"]) - date.fromisoformat(prior["start"])).days - 365) > 10:
            return None
    a, b = now["value"], prior["value"]
    if is_margin:
        return {"value": round(a - b, 3), "unit": "pp"}
    if b > 0:
        return {"value": round(100 * (a - b) / b, 2), "unit": "%"}
    return None


def _summary(periods, unit, yoy):
    lines = []
    for label, row in periods.items():
        period = f"{row['start']} to {row['end']}" if row.get("start") else row["end"]
        formula = f" = {row['formula']}" if row.get("formula") else ""
        change = f"; YoY {yoy[label]['value']:+g}{yoy[label]['unit']}" if label in yoy else ""
        lines.append(f"{label} ({period}): {row['value']} {unit}{formula}{change}")
    return "\n".join(lines)


def _metric_document(metric, index, filing, symbol, boundaries):
    unit = "%" if metric in MARGINS else "USD/shares" if metric == "diluted_eps" else "USD"
    periods, yoy, gaps = {}, {}, []
    for prefix, end, quarter_start, year_start in boundaries:
        if metric in INSTANTS:
            names = [("prior_year_end" if prefix else "period_end", None)]
        else:
            names = [(prefix + "quarter", quarter_start), (prefix + ("ytd" if prefix else "fiscal_ytd"), year_start)]
        for label, start in names:
            value = None
            if end and (start or metric in INSTANTS):
                value = _calculate(index, metric, start, end, year_start)
            if value is not None:
                periods[label] = value
            else:
                gaps.append(f"{metric}.{label}: comparable SEC fact unavailable")
    current_keys = ("period_end",) if metric in INSTANTS else ("quarter", "fiscal_ytd")
    if not any(key in periods for key in current_keys):
        return None, gaps
    prior_keys = {"period_end": "prior_year_end", "quarter": "prior_year_quarter", "fiscal_ytd": "prior_year_ytd"}
    for key in current_keys:
        if key in periods and prior_keys[key] in periods:
            change = _comparison(periods[key], periods[prior_keys[key]], metric in MARGINS)
            if change:
                yoy[key] = change
    data = dict(symbol=symbol, metric=metric, unit=unit, report_end=filing["end"],
                summary=_summary(periods, unit, yoy), periods=periods, yoy=yoy)
    # A late 10-Q/A can merely update an exhibit. Link the current-period
    # financial statement which actually supplied the number.
    current_sources = [s for key in current_keys if key in periods for s in periods[key]["sources"]
                       if s["end"] == filing["end"]]
    primary = max(current_sources, key=lambda s: s["accepted_at"])
    return dict(title=f"{symbol} · {metric} · SEC {primary['form']} · {filing['end']}",
                url=primary["url"], available_at=filing["accepted_at"], provider=SOURCE,
                content_scope="official_filing_financials", data=data), gaps


def _needed_metrics(requested):
    needed = set(requested)
    if needed.intersection(MARGINS):
        needed.add("revenue")
        needed.update(MARGINS[key] for key in requested if key in MARGINS)
    if "gross_profit" in needed:
        needed.update(("cost_of_revenue", "revenue"))
    return [metric for metric in CONCEPTS if metric in needed]


def _load_facts(get, cik, requested, anchor, filings):
    try:
        facts = get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json")
    except ValueError as exc:
        if str(exc) not in {"document_size_limit", "document_size_or_time_limit"}:
            raise
    else:
        if int(facts["cik"]) != cik:
            raise ValueError("financial_facts_cik_mismatch")
        return facts
    # Some long filing histories exceed the disclosure reader's 12 MiB cap.
    # Request only the chosen consolidated concepts using the same bounded
    # reader and issuer. Try aliases only when the first tag lacks this period.
    concepts = {}
    remaining = _needed_metrics(requested)
    for priority in range(max(len(CONCEPTS[key]) for key in remaining)):
        for metric in tuple(remaining):
            if priority >= len(CONCEPTS[metric]):
                continue
            tag = CONCEPTS[metric][priority]
            url = f"https://data.sec.gov/api/xbrl/companyconcept/CIK{cik:010d}/us-gaap/{tag}.json"
            try:
                record = get(url)
            except ValueError as exc:
                if str(exc) == "http_404":
                    continue
                if str(exc) == "url_or_fetch_limit" and concepts:
                    return {"cik": cik, "facts": {"us-gaap": concepts}}
                raise
            if int(record["cik"]) != cik or record["taxonomy"] != "us-gaap" or record["tag"] != tag:
                raise ValueError("financial_facts_concept_mismatch")
            concepts[tag] = record
            unit = "USD/shares" if metric == "diluted_eps" else "USD"
            if any(item.get("end") == anchor["end"] and item.get("accn") in filings and
                   filings[item["accn"]]["accepted_at"] <= anchor["accepted_at"]
                   for item in record.get("units", {}).get(unit, [])):
                remaining.remove(metric)
    return {"cik": cik, "facts": {"us-gaap": concepts}}


def _extract(companyfacts, filings, symbol, requested, anchor):
    filings = {k: f for k, f in filings.items() if f["accepted_at"] <= anchor["accepted_at"]}
    end = anchor["end"]
    current = _boundaries(filings, end)
    # Match the same quarter in the issuer's calendar; fiscal year-end changes
    # and transition periods are not safe comparisons.
    prior = None
    for candidate in sorted({r["end"] for r in filings.values()}, reverse=True):
        if abs((date.fromisoformat(end) - date.fromisoformat(candidate)).days - 365) <= 10:
            prior = candidate
            break
    boundaries = [("", end, *current), ("prior_year_", prior, *(_boundaries(filings, prior) if prior else (None, None)))]
    index = _source_index(companyfacts, filings, _needed_metrics(requested))
    docs, diagnostics = [], []
    for metric in requested:
        doc, gaps = _metric_document(metric, index, anchor, symbol, boundaries)
        diagnostics.extend(gaps)
        if doc:
            docs.append(doc)
    return docs, diagnostics


def fetch_filing_financials(symbol, as_of=None, *, metrics=None, period_end=None, fetch=None):
    """Fetch one fiscal period and its prior-year comparison through the A1 disclosure reader.

    An injected fetch(url) -> (bytes, MIME) reads captured responses without credentials.
    Direct EDGAR requests use a configured contact. Otherwise a hosted public-data
    MCP can supply missing figures using only a company, dates and metric names.
    An injected fixture disables every external request.
    """
    docs, issues = [], []
    requested = ()
    cutoff = None
    anchor = None
    try:
        sec_symbol = normalize_symbol(symbol)
        symbol = symbol.strip().upper()
        if metrics is not None and not isinstance(metrics, (tuple, list)):
            raise ValueError("invalid_financial_metrics")
        if any(not isinstance(key, str) or key not in FILING_METRICS for key in metrics or ()):
            raise ValueError("unknown_financial_metric")
        requested = tuple(dict.fromkeys(metrics or DEFAULT_METRICS))
        if period_end:
            period_end = date.fromisoformat(period_end).isoformat()
        now = datetime.now(timezone.utc)
        cutoff = min(_timestamp(as_of), now) if as_of else now
        reader = _Reader(fetch)
        if fetch is None:
            try:
                identity = sec_user_agent()
            except ValueError:
                raise ValueError("sec_contact_not_configured") from None
        else:
            identity = "offline fixture"
        def get(url):
            if fetch is None:
                _pace_request()
            return json.loads(reader.get(url, SEC_HOSTS, identity)[0])
        tickers = get(SEC_TICKERS_URL)
        ciks = {int(r["cik_str"]) for r in tickers.values() if r.get("ticker") == sec_symbol}
        if len(ciks) != 1:
            raise ValueError("symbol_not_in_sec_ticker_map")
        cik = ciks.pop()
        submissions = get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json")
        if int(submissions["cik"]) != cik or sec_symbol not in submissions.get("tickers", ()):
            raise ValueError("issuer_ticker_mismatch")
        recent = submissions["filings"]["recent"]
        filings = _filings(recent, cik, cutoff)
        # Issuers with a high submission frequency archive older fiscal boundaries.
        # Retrieve only index chunks intersecting the comparison's two-year context.
        reference = date.fromisoformat(period_end) if period_end else cutoff.date()
        history_start = reference - timedelta(days=820)
        for archive in sorted(submissions["filings"].get("files", ()), key=lambda r: r["filingTo"], reverse=True):
            if archive["filingTo"] < history_start.isoformat() or archive["filingFrom"] > cutoff.date().isoformat():
                continue
            name = archive["name"]
            if re.fullmatch(rf"CIK{cik:010d}-submissions-\d{{3}}\.json", name):
                filings.update(_filings(get("https://data.sec.gov/submissions/" + name), cik, cutoff))
        candidates = [f for f in filings.values() if not period_end or f["end"] == period_end]
        if not candidates:
            raise ValueError("no_eligible_fiscal_period")
        anchor = max(candidates, key=lambda f: (f["end"], f["accepted_at"]))
        facts = _load_facts(get, cik, requested, anchor, filings)
        docs, issues = _extract(facts, filings, symbol, requested, anchor)
        if not period_end:
            notice = _later_earnings_notice(recent, cik, cutoff, anchor)
            if notice:
                issues.append(notice)
            if not docs:
                issues.append(f"Quarterly XBRL facts unavailable; read SEC {anchor['form']} at {anchor['url']}")
    except SEC_ERRORS as exc:
        issues.append(_reason(exc))
    if cutoff and fetch is None:
        target = period_end or (anchor["end"] if anchor else None)
        docs, issues = _supplement_from_mcp(symbol, cutoff, requested, target, docs, issues)
    present = {d["data"]["metric"] for d in docs if (
        "period_end" if d["data"]["metric"] in INSTANTS else "quarter") in d["data"]["periods"]}
    return {"status": ("partial" if issues else "ok") if docs else "unavailable",
            "documents": docs, "diagnostics": issues,
            "missing_metrics": [metric for metric in requested if metric not in present],
            "check_newer_release": not period_end and any(
                isinstance(issue, str) and issue.startswith(("mcp_newer_8k_check_issuer_earnings",
                                                            "A later earnings 8-K (Item 2.02)"))
                for issue in issues)}


def _supplement_from_mcp(symbol, cutoff, requested, period_end, docs, issues):
    coverage = {metric: set() for metric in requested}
    for doc in docs:
        data = doc["data"]
        coverage[data["metric"]].update(data["periods"])
    needed = [m for m in requested if len(coverage[m]) < (2 if m in INSTANTS else 4)]
    if not needed:
        return docs, issues
    try:
        from .filing_mcp import fetch_mcp_financials
        extra = fetch_mcp_financials(symbol, cutoff.isoformat(), metrics=needed, period_end=period_end)
    except (OSError, ValueError, ImportError):
        return docs, [*issues, "hosted_filing_source_unavailable"]
    new_docs = []
    for doc in extra.get("documents", []):
        data = doc["data"]
        metric = data["metric"]
        if (metric not in needed or data["symbol"] != symbol or _timestamp(doc["available_at"]) > cutoff
                or (period_end and data["report_end"] != period_end)):
            continue
        if not period_end:
            period_end = data["report_end"]
        fresh = {k: row for k, row in data["periods"].items() if k not in coverage[metric]}
        if not fresh:
            continue
        if len(fresh) < len(data["periods"]):
            # Separate receipts keep provenance and precedence explicit. A
            # comparison is shown only when both operands remain in that receipt.
            matching = {"quarter": "prior_year_quarter", "fiscal_ytd": "prior_year_ytd",
                        "period_end": "prior_year_end"}
            yoy = {k: v for k, v in data.get("yoy", {}).items() if k in fresh and matching.get(k) in fresh}
            data = {**data, "periods": fresh, "yoy": yoy, "summary": _summary(fresh, data["unit"], yoy)}
            doc = {**doc, "data": data}
        coverage[metric].update(fresh)
        new_docs.append(doc)
    if new_docs:
        # A configured, working alternate source fulfils the query without a direct SEC contact.
        # Specific coverage/earnings warnings remain visible until their actual fields are filled.
        covered = {f"{m}.{period}: comparable SEC fact unavailable" for m in needed for period in coverage[m]}
        covered.add("sec_contact_not_configured")
        issues = [issue for issue in issues if issue not in covered]
    issues = list(dict.fromkeys([*issues, *extra.get("diagnostics", [])]))
    if new_docs and not issues:
        for metric in needed:
            expected = ({"period_end", "prior_year_end"} if metric in INSTANTS else
                        {"quarter", "prior_year_quarter", "fiscal_ytd", "prior_year_ytd"})
            missing = sorted(expected - coverage[metric])
            if missing:
                issues.append(f"{metric}: missing periods: {', '.join(missing)}")
    return docs + new_docs, issues
