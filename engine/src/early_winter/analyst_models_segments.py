"""Conservative, offline enrichment of an SEC 10-K already retrieved by Winter.

Only a single annual USD revenue concept on one business-segment axis qualifies.
The same consolidated fact must equal the complete split. Unsupported documents
stay available to the normal disclosure reader, without a numerical enrichment.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from io import BytesIO
import re
from xml.etree import ElementTree as ET

_X = "{http://www.xbrl.org/2003/instance}"
_IX = "{http://www.xbrl.org/2013/inlineXBRL}"
_MEMBER = "{http://xbrl.org/2006/xbrldi}explicitMember"
_AXIS = "us-gaap:StatementBusinessSegmentsAxis"
_TAG = "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax"
_URL = re.compile(r"https://www\.sec\.gov/Archives/edgar/data/([0-9]{1,10})/([0-9]{18})/[\w.-]+\.html?")
_ID = re.compile(r"[a-zA-Z_][\w.-]{0,179}", re.ASCII)


def _parse(body):
    if (not isinstance(body, bytes) or not 1 <= len(body) <= 12_000_000 or b"\x00" in body
            or body.count(b"<") > 400_000 or re.search(rb"<!\s*(?:DOCTYPE|ENTITY)\b", body, re.I)):
        raise ValueError("Unsupported XML")
    namespaces = {}
    parser = ET.iterparse(BytesIO(body), events=("start-ns", "start", "end"))
    depth = 0
    for event, item in parser:
        if event == "start-ns":
            key, url = item
            if namespaces.setdefault(key, url) != url:
                raise ValueError("Ambiguous namespace")
        elif event == "start":
            depth += 1
            if depth > 120:
                raise ValueError("Unexpected nesting")
        else:
            depth -= 1
    if (not re.fullmatch(r"https?://fasb\.org/us-gaap/20\d\d(?:-\d\d-\d\d)?", namespaces.get("us-gaap", ""))
            or not re.fullmatch(r"https?://xbrl\.sec\.gov/dei/20\d\d(?:-\d\d-\d\d)?", namespaces.get("dei", ""))
            or namespaces.get("iso4217") != "http://www.xbrl.org/2003/iso4217"
            or not re.fullmatch(r"http://www\.xbrl\.org/inlineXBRL/transformation/\d{4}-\d\d-\d\d",
                                namespaces.get("ixt", ""))):
        raise ValueError("Unknown taxonomy")
    return parser.root, namespaces


def _index(root, tag):
    index = {}
    for el in root.iter(_X + tag):
        uid = el.get("id", "")
        if not _ID.fullmatch(uid) or uid in index:
            raise ValueError("Missing or repeated XBRL ID")
        index[uid] = el
    return index


def _entity(ctx):
    identifier = ctx.find(f"{_X}entity/{_X}identifier")
    if identifier is None or identifier.get("scheme") != "http://www.sec.gov/CIK":
        raise ValueError("Require SEC CIK")
    return int(identifier.text)


def _identity(root, contexts, cik, symbol, period):
    expected = {"dei:DocumentType": "10-K", "dei:DocumentFiscalPeriodFocus": "FY",
                "dei:EntityCentralIndexKey": f"{cik:010d}"}
    seen, tickers, starts = set(), set(), set()
    for el in root.iter(_IX + "nonNumeric"):
        key = el.get("name")
        if key not in expected and key != "dei:TradingSymbol":
            continue
        ctx = contexts[el.get("contextRef")]
        if _entity(ctx) != cik:
            raise ValueError("Issuer mismatch")
        text = "".join(el.itertext()).strip()
        if key == "dei:TradingSymbol":
            tickers.add(text.replace(".", "-"))
            continue
        if (text != expected[key] or ctx.findtext(f"{_X}period/{_X}endDate") != period
                or ctx.find(f"{_X}entity/{_X}segment") is not None or ctx.find(_X + "scenario") is not None):
            raise ValueError("Unexpected document type or reporting period")
        starts.add(ctx.findtext(f"{_X}period/{_X}startDate"))
        seen.add(key)
    if seen != set(expected) or symbol.replace(".", "-") not in tickers or len(starts) != 1:
        raise ValueError("Incomplete filing identity")
    start = starts.pop()
    if not 350 <= (date.fromisoformat(period) - date.fromisoformat(start)).days <= 380:
        raise ValueError("Require a whole fiscal year")
    return start


def _usd_value(el, units):
    unit = units[el.get("unitRef")]
    scale = el.get("scale", "0")
    if (len(unit) != 1 or unit.findtext(_X + "measure") != "iso4217:USD"
            or scale not in {"0", "3", "6", "9"} or el.get("format") not in (None, "ixt:num-dot-decimal", "ixt:numdotdecimal")
            or el.get("sign") is not None or el.get("continuedAt") is not None
            or el.get("{http://www.w3.org/2001/XMLSchema-instance}nil") is not None
            or el.find(".//" + _IX + "exclude") is not None):
        raise ValueError("Unknown revenue units or representation")
    text = "".join(el.itertext()).strip()
    if len(text) > 30 or not re.fullmatch(r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]{1,9})?", text):
        raise ValueError("Unsupported number")
    amount = Decimal(text.replace(",", "")) * 10**int(scale)
    if amount <= 0 or amount != int(amount) or amount >= 10**16:
        raise ValueError("Unsupported revenue")
    return int(amount)


def _extract(body, symbol, period, url):
    path = _URL.fullmatch(url)
    if path is None:
        return {}
    cik = int(path[1])
    root, namespaces = _parse(body)
    contexts, units = _index(root, "context"), _index(root, "unit")
    start = _identity(root, contexts, cik, symbol, period)
    facts = {}
    for el in root.iter(_IX + "nonFraction"):
        if el.get("name") != _TAG:
            continue
        ref = el.get("contextRef")
        ctx = contexts[ref]
        if (ctx.findtext(f"{_X}period/{_X}startDate") != start or
                ctx.findtext(f"{_X}period/{_X}endDate") != period):
            continue
        if _entity(ctx) != cik or ctx.find(_X + "scenario") is not None:
            raise ValueError("Unexpected entity or scenario")
        dimension = ctx.find(f"{_X}entity/{_X}segment")
        member = ""
        if dimension is not None:
            # Exclude product, geography, intersegment and cross-classified details.
            if (len(dimension) != 1 or dimension[0].tag != _MEMBER
                    or dimension[0].get("dimension") != _AXIS):
                continue
            member = dimension[0].text.strip()
            if (not re.fullmatch(r"[A-Za-z][\w.-]{0,20}:[A-Za-z]\w{0,90}Member", member, re.ASCII)
                    or member.split(":")[0] not in namespaces or re.search("eliminat|intersegment", member, re.I)):
                raise ValueError("Unsupported segment member")
        value = _usd_value(el, units)
        if member in facts and facts[member]["revenue"] != value:
            raise ValueError("Conflicting values for the same segment")
        facts.setdefault(member, dict(context=ref, revenue=value))
    total = facts.pop("", None)
    if not total or not 2 <= len(facts) <= 12 or sum(f["revenue"] for f in facts.values()) != total["revenue"]:
        return {}
    segments = [dict(name=m.split(":")[1].removesuffix("Member"), member=m, **fact)
                for m, fact in sorted(facts.items())]
    if len({s["name"].casefold() for s in segments}) != len(segments):
        return {}
    return dict(period=period, currency="USD", freq="annual", segments=segments,
                segment_reconciliation=dict(tag=_TAG, axis=_AXIS, start=start, period=period, cik=cik,
                                            accession_digits=path[2], **total))


def segment_fields(body, symbol, period, url):
    """Return optional verified fields only. A parsing gap must never delete the base disclosure."""
    try:
        return _extract(body, symbol, period, url)
    except (ValueError, TypeError, AttributeError, ArithmeticError, LookupError, ET.ParseError, RecursionError):
        return {}


def validate_receipt(data, url, period):
    """Check identity, units, scope and evidence pointers again when reusing a receipt."""
    url_match = _URL.fullmatch(url) if isinstance(url, str) else None
    reconciliation = data.get("segment_reconciliation")
    if (not url_match or data.get("form") != "10-K" or data.get("report_date") != period
            or data.get("currency") != "USD" or data.get("freq") != "annual"
            or not isinstance(data.get("document_sha256"), str)
            or not re.fullmatch("[0-9a-f]{64}", data["document_sha256"])
            or not isinstance(reconciliation, dict) or reconciliation.get("period") != period
            or reconciliation.get("tag") != _TAG or reconciliation.get("axis") != _AXIS
            or reconciliation.get("cik") != int(url_match[1])
            or reconciliation.get("accession_digits") != url_match[2]
            or str(data.get("accession", "")).replace("-", "") != url_match[2]
            or not isinstance(reconciliation.get("start"), str)
            or not 350 <= (date.fromisoformat(period) - date.fromisoformat(reconciliation["start"])).days <= 380):
        raise ValueError("Require reconciled annual SEC segment disclosures")
    refs = set()
    for row in [reconciliation, *data["segments"]]:
        ref = row.get("context") if isinstance(row, dict) else None
        if not isinstance(ref, str) or not _ID.fullmatch(ref) or ref in refs:
            raise ValueError("Require distinct segment contexts")
        refs.add(ref)
        if row is not reconciliation:
            member = row.get("member")
            if (not isinstance(member, str) or not re.fullmatch(
                    r"[A-Za-z][\w.-]{0,20}:[A-Za-z]\w{0,90}Member", member, re.ASCII)
                    or member.split(":")[1].removesuffix("Member") != row.get("name")):
                raise ValueError("Missing XBRL segment identity")
